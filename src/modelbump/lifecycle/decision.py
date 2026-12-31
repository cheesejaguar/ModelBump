"""Compare paired cases, keeping independent cases separate from repeated measurements."""

from __future__ import annotations

import math
import random
from statistics import fmean
from typing import Literal

from pydantic import ConfigDict, Field

from .migration import Inventory
from .runner import Budget, Trial
from .suite import Case, Policy, Strict, Suite, Target, fingerprint


class Metrics(Strict):
    quality: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    requests_per_second: float
    output_tokens_per_second: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    billed_usd: float
    estimated_calls: int
    monthly_usd: float


class Pair(Strict):
    case: int
    incumbent: float
    candidate: float
    critical: bool
    new_failures: list[int]
    regression: bool


class Result(Strict):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    version: Literal["modelbump.evaluation.v1"] = "modelbump.evaluation.v1"
    workload_id: str
    run_id: str
    mode: Literal["fixture", "live"]
    date: str
    incumbent: Target
    candidate: Target
    policy: Policy
    provisional: bool
    trials: int
    cases: int
    monthly_requests: float
    volume_source: Literal["observed", "configured"]
    attempts: int
    cache_hits: int
    reserved_usd: float
    error: str | None
    records: list[Trial]
    inventory: Inventory
    metrics: dict[str, Metrics] = Field(default_factory=dict)
    pairs: list[Pair] = Field(default_factory=list)
    quality_delta: float | None = None
    ci95: list[float] | None = None
    savings_usd: float | None = None
    net_value_usd: float | None = None
    recommendation: Literal["upgrade", "defer", "reject", "investigate"] = "investigate"
    reasons: list[str] = Field(default_factory=list)
    changes: int = 0


def metrics(items: list[Trial], monthly: float) -> Metrics:
    ms = sorted(r.latency_ms for r in items)
    seconds = sum(ms) / 1000
    cost = sum(r.cost_usd for r in items)
    out = sum(r.output_tokens for r in items)

    def percentile(p: int):
        return ms[math.ceil(p * len(ms) / 100) - 1]

    return Metrics(
        quality=fmean(r.quality for r in items),
        p50_ms=percentile(50),
        p95_ms=percentile(95),
        p99_ms=percentile(99),
        requests_per_second=len(items) / seconds,
        output_tokens_per_second=out / seconds,
        input_tokens=sum(r.input_tokens for r in items),
        output_tokens=out,
        cost_usd=cost,
        billed_usd=sum(r.cost_usd for r in items if r.billed),
        estimated_calls=sum(not r.billed for r in items),
        monthly_usd=monthly * cost / len(items),
    )


def interval(deltas: list[float]) -> list[float]:
    # Cluster bootstrap. Resample whole cases with all their paired trials.
    rng = random.Random(42)
    estimates = sorted(fmean(rng.choices(deltas, k=len(deltas))) for _ in range(1000))
    return [estimates[24], estimates[974]]


def compare(
    s: Suite,
    cases: list[Case],
    key: str,
    budget: Budget,
    records: list[Trial],
    inventory: Inventory,
    date: str,
    live: bool,
) -> Result:
    p = s.policy
    result = Result(
        workload_id=key,
        run_id=fingerprint(
            [key, date, inventory.model_dump(), [r.model_dump() for r in records]]
        ),
        date=date,
        mode="live" if live else "fixture",
        incumbent=s.incumbent,
        candidate=s.candidate,
        policy=p,
        provisional=s.provisional,
        trials=s.trials,
        cases=len(cases),
        monthly_requests=s.monthly,
        volume_source="configured" if s.monthly_requests else "observed",
        attempts=budget.calls,
        cache_hits=budget.hits,
        reserved_usd=float(budget.reserved),
        error=budget.error,
        records=records,
        inventory=inventory,
    )
    if budget.error or len(records) != len(cases) * 2 * s.trials:
        result.reasons.append(
            "Incomplete workload. Resolve the provider or budget error before comparison."
        )
        return result
    by_case = {(r.side, r.case, r.trial): r for r in records}
    for i, c in enumerate(cases):
        old = [by_case["incumbent", i, t] for t in range(s.trials)]
        new = [by_case["candidate", i, t] for t in range(s.trials)]
        failures = sorted(
            set().union(*(set(b.failed) - set(a.failed) for a, b in zip(old, new)))
        )
        before, after = fmean(r.quality for r in old), fmean(r.quality for r in new)
        result.pairs.append(
            Pair(
                case=i,
                incumbent=before,
                candidate=after,
                critical=c.critical,
                new_failures=failures,
                regression=bool(failures) or after < before,
            )
        )
    result.metrics = {
        side: metrics([r for r in records if r.side == side], s.monthly)
        for side in ["incumbent", "candidate"]
    }
    a, b = result.metrics["incumbent"], result.metrics["candidate"]
    delta = result.quality_delta = b.quality - a.quality
    low, high = result.ci95 = interval(
        [pair.candidate - pair.incumbent for pair in result.pairs]
    )
    savings = result.savings_usd = a.monthly_usd - b.monthly_usd
    value = result.net_value_usd = savings + delta * 100 * p.dollars_per_point
    regressions = [pair for pair in result.pairs if pair.regression]
    reject = []
    if b.quality < p.min_quality:
        reject.append("Quality is below the configured minimum.")
    if high < -p.max_loss:
        reject.append("Even the upper confidence bound exceeds the allowed loss.")
    if len(regressions) > p.max_regressions:
        reject.append("Too many cases regressed.")
    if any(
        cases[r.case].critical and r.side == "candidate" and r.failed for r in records
    ):
        reject.append("A critical assertion failed.")
    if p.max_p95_ms and b.p95_ms > p.max_p95_ms:
        reject.append("Candidate exceeds the p95 latency ceiling.")
    if s.candidate.context < max(
        p.min_context, max(r.input_tokens + r.output_tokens for r in records)
    ):
        reject.append("Candidate context cannot accommodate the workload.")
    if inventory.candidate.status in ("deprecated", "retired"):
        reject.append("Candidate is not a durable migration target.")
    if reject:
        result.recommendation = "reject"
        result.reasons = reject
    elif s.provisional:
        result.reasons.append("Replace provisional cases with reviewed workload data.")
    elif inventory.blockers:
        result.reasons.extend(inventory.blockers)
    elif p.require_billed and (a.estimated_calls or b.estimated_calls):
        result.reasons.append("Provider charges are missing.")
    elif len(cases) < p.min_cases or low < -p.max_loss:
        result.reasons.append(
            "Collect more independent cases to establish non-inferiority."
        )
    elif savings < p.min_savings or value < 0 or (value == 0 and delta <= 0):
        result.recommendation = "defer"
        result.reasons.append(
            "Measured gains do not clear the savings and quality tradeoff."
        )
    else:
        result.recommendation = "upgrade"
        result.reasons.append(
            "Quality, regression, latency and context gates passed with positive measured benefit."
        )
        result.changes = inventory.editable
    return result
