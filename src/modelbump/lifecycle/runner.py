"""Paired scheduling and durable, redacted per-trial replay."""

from __future__ import annotations

import os
import tempfile
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field

from .providers import Adapter, Fixture, Transient, workload
from .scoring import score
from .suite import Case, Money, Strict, Suite, Unit, fingerprint


class Trial(Strict):
    case: int
    trial: int
    side: Literal["incumbent", "candidate"]
    quality: Unit
    failed: list[int]
    latency_ms: float = Field(gt=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cost_usd: Money
    billed: bool


@dataclass
class Budget:
    max_calls: int
    max_usd: Decimal
    per_call: Decimal
    retries: int = 0
    calls: int = 0
    reserved: Decimal = Decimal(0)
    hits: int = 0
    error: str | None = None

    def __post_init__(self):
        if not (
            0 <= self.retries <= 5
            and 0 <= self.max_calls <= 100000
            and self.per_call.is_finite()
            and self.max_usd.is_finite()
            and 0 <= self.per_call <= 10**9
            and 0 <= self.max_usd <= 10**9
        ):
            raise ValueError("invalid budget")

    def reserve(self, live: bool) -> bool:
        amount = self.per_call if live else Decimal(0)
        if (
            self.calls >= self.max_calls
            or live
            and (not amount or self.reserved + amount > self.max_usd)
        ):
            self.error = "budget_exhausted"
            return False
        self.calls += 1
        self.reserved += amount
        return True


def atomic(path: Path, data: str) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", dir=path.parent, delete=False
    ) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def private_directory(root: Path, path: Path) -> Path:
    path = path.absolute()
    if path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError("store history outside checkout")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and (
        path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid()
    ):
        raise ValueError("private directory required")
    return path.resolve()


def workload_id(suite: Suite, cases: list[Case], adapter: Adapter) -> str:
    live = not isinstance(adapter, Fixture)
    return fingerprint(
        [
            "runner-v1",
            live,
            adapter.identity if live else "fixture",
            suite.model_dump(),
            [c.model_dump() for c in cases],
        ]
    )


def run(
    suite: Suite,
    cases: list[Case],
    adapter: Adapter,
    budget: Budget,
    cache: Path | None = None,
) -> tuple[str, list[Trial]]:
    live = not isinstance(adapter, Fixture)
    key = workload_id(suite, cases, adapter)
    cache_key = fingerprint([key, adapter.identity])
    records: list[Trial] = []
    for t in range(suite.trials):
        for i, case in enumerate(cases):
            work = workload(suite, case, i, t)
            # Alternate which side goes first to reduce order effects.
            sides: tuple[Literal["incumbent", "candidate"], ...] = (
                "incumbent",
                "candidate",
            )
            for side in sides[::-1] if (i + t) % 2 else sides:
                target = getattr(suite, side)
                path = cache / f"{cache_key}-{i}-{t}-{side}.json" if cache else None
                if path and path.is_file() and not path.is_symlink():
                    item = Trial.model_validate_json(path.read_bytes())
                    if (item.case, item.trial, item.side) != (i, t, side):
                        raise ValueError("bad cache")
                    budget.hits += 1
                    records.append(item)
                    continue
                for attempt in range(budget.retries + 1):
                    if not budget.reserve(live):
                        return key, records
                    try:
                        reply = adapter.complete(target.model, work)
                        break
                    except Transient:
                        if attempt == budget.retries:
                            budget.error = "retries_exhausted"
                            return key, records
                        time.sleep(0.25 * 2**attempt)
                    except Exception:  # noqa: BLE001 - opaque provider boundary
                        # A provider exception may contain the prompt or an authorization header.
                        budget.error = "provider_error"
                        return key, records
                billed = reply.billed_usd is not None
                cost = (
                    reply.billed_usd
                    if billed
                    else (
                        reply.input_tokens * target.input_per_million
                        + reply.output_tokens * target.output_per_million
                    )
                    / 1e6
                )
                assert cost is not None
                quality, failed = score(case, reply)
                item = Trial(
                    case=i,
                    trial=t,
                    side=side,
                    quality=quality,
                    failed=failed,
                    latency_ms=reply.latency_ms,
                    input_tokens=reply.input_tokens,
                    output_tokens=reply.output_tokens,
                    cost_usd=cost,
                    billed=billed,
                )
                records.append(item)
                if live and Decimal(str(cost)) > budget.per_call:
                    budget.error = "reservation_exceeded"
                    return key, records
                if path:
                    atomic(path, item.model_dump_json())
    return key, records
