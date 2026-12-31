"""Inventory related references and plan only the exact evaluated transition."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Literal

from ..catalog import Catalog, Model, load_bundled_seed, load_openrouter
from ..config import Config, find_config, load_config
from ..planner import Change, Plan
from ..scanner import Occurrence, read_text, repository_file, scan
from ..sources import bundled_openrouter
from .suite import Case, Strict, Suite, Target


class Life(Strict):
    status: Literal["active", "deprecated", "retired", "unknown"]
    deprecated: str | None
    retires: str | None


class Inventory(Strict):
    incumbent: Life
    candidate: Life
    catalog_date: str
    counts: dict[str, int]
    editable: int
    requirements: list[str]
    blockers: list[str]
    rollback: str = "Revert the migration commit, restore the previous routing and pricing configuration and rerun the paired suite. If retired, route to a tested active fallback instead."


def life(target: Target, model: Model | None, today: dt.date) -> Life:
    retirements = [
        d
        for d in [
            target.retires,
            model.retires.isoformat() if model and model.retires else None,
        ]
        if d
    ]
    end = min(retirements, default=None)
    status = model.lifecycle(today) if model else "unknown"
    if end and end <= today.isoformat():
        status = "retired"
    elif status != "retired" and (
        end or target.deprecated and target.deprecated <= today.isoformat()
    ):
        status = "deprecated"
    return Life.model_validate(
        {"status": status, "deprecated": target.deprecated, "retires": end}
    )


def category(o: Occurrence) -> str:
    if o.context != "code":
        return "documentation"
    if o.is_mapping_key or re.search(
        r"price|pricing|rates?|cost|budget", Path(o.path).stem, re.IGNORECASE
    ):
        return "pricing_or_registry"
    if o.is_comparison:
        return "comparison"
    if re.search(
        r"fallback|failover|backup|secondary", o.line_text[: o.column], re.IGNORECASE
    ):
        return "fallback"
    if o.path.endswith((".json", ".yaml", ".yml", ".toml", ".ini")) or Path(
        o.path
    ).name.startswith(".env"):
        return "configuration"
    return "code"


def inspect(
    root: Path, suite: Suite, cases: list[Case], name: str, today: dt.date
) -> tuple[Inventory, Plan, Config, Catalog]:
    path = find_config(root)
    if path and not repository_file(root, path.relative_to(root).as_posix()):
        raise ValueError("unsafe configuration")
    config = load_config(root)
    # Use the distributed, reproducible catalog. No repository-specified URLs or score files.
    catalog = Catalog()
    load_bundled_seed(catalog)
    snap = bundled_openrouter()
    load_openrouter(catalog, snap["data"])
    a, b = suite.incumbent, suite.candidate
    src, dst = catalog.lookup(a.model), catalog.lookup(b.model)
    old = life(a, src[0] if src else None, today)
    new = life(b, dst[0] if dst else None, today)
    blockers = []
    notes = []
    if old.status in ("retired", "deprecated"):
        notes.append("Validate an active rollback model before switching traffic.")
    if new.status in ("deprecated", "retired"):
        blockers.append("Candidate is deprecated or retired.")
    if not src or not dst:
        blockers.append("Verify the model IDs against the provider catalog.")
    elif (
        src[1].style != dst[1].style
        or src[1].modifier != dst[1].modifier
        or src[0].vendor != dst[0].vendor
        and src[1].style != "openrouter"
    ):
        blockers.append(
            "Update provider routing, credentials and request serialization."
        )
    if a.token_parameter != b.token_parameter:
        blockers.append(
            f"Change {a.token_parameter} to {b.token_parameter} and re-evaluate the updated request."
        )
    if a.api != b.api:
        blockers.append(
            "Migrate the API endpoint, request parameters and response parser."
        )
    if src and dst and src[1].pinned and not dst[1].pinned:
        blockers.append(
            "Confirm the change from a pinned revision to a floating alias."
        )
    required = set(a.capabilities)
    if any(c.tools for c in cases):
        required.add("tools")
    if any(ch.op == "schema" for c in cases for ch in c.checks):
        required.add("json")
    for feature in sorted(required - set(b.capabilities)):
        blockers.append(f"Verify candidate support for {feature}.")
    if b.context < a.context:
        notes.append(
            "Review truncation and retrieval limits for the smaller context window."
        )
    if dst and dst[1].derived:
        notes.append("Confirm the inferred model identifier with the provider.")
    exclude = {Path(x).as_posix() for x in (name, suite.dataset, suite.fixtures) if x}
    config = replace(config, exclude=(*config.exclude, "**/.modelbump/**"))
    occurrences = [o for o in scan(root, catalog, config) if o.path not in exclude]
    selected = [o for o in occurrences if o.text == a.model]
    counts = Counter(category(o) for o in selected)
    parameters = set()
    for filename in {
        o.path for o in selected if category(o) in {"code", "configuration", "fallback"}
    }:
        source = repository_file(root, filename)
        body = (read_text(source) if source else None) or ""
        parameters.update(
            re.findall(
                r"""\b(temperature|reasoning_effort|max_tokens|max_completion_tokens)\b["']?\s*[:=]""",
                body,
            )
        )
    for param in sorted(parameters):
        if (
            param in {"max_tokens", "max_completion_tokens"}
            and param != b.token_parameter
        ):
            blockers.append(
                f"Review {param} in the application against {b.token_parameter}."
            )
        if (
            param in {"temperature", "reasoning_effort"}
            and param.removesuffix("_effort") not in b.capabilities
        ):
            blockers.append(f"Confirm {param} support or remove the parameter.")
    if counts["pricing_or_registry"]:
        notes.append(
            "Review pricing and registry entries manually. Keep historical rates intact."
        )
    if counts["comparison"]:
        notes.append("Update model-dependent conditions and their tests manually.")
    if counts["fallback"]:
        notes.append(
            "Exercise failover separately and verify that routes stay distinct."
        )
    occupied = {
        o.path
        for o in occurrences
        if o.text == b.model and category(o) in {"code", "fallback", "configuration"}
    }
    keyed = {(o.path, o.line) for o in occurrences if o.is_mapping_key}
    totals: dict[str, set[str]] = {}
    for o in occurrences:
        totals.setdefault(o.path, set()).add(o.text)
    changes = []
    if src and dst and not blockers:
        kind = "snapshot" if src[0] is dst[0] else "switch"
        for o in selected:
            if (
                category(o) not in {"code", "fallback", "configuration"}
                or o.path in occupied
                or (o.path, o.line) in keyed
                or len(totals[o.path]) >= 3
                or any(
                    rule.blocks(o.path, o.text, b.model, k)
                    for rule in config.ignore
                    for k in [kind, "minor", "major"]
                )
            ):
                continue
            changes.append(Change(o, src[0], src[1], dst[0], dst[1], kind, "evaluated"))
    return (
        Inventory(
            incumbent=old,
            candidate=new,
            catalog_date=snap["fetched_at"][:10],
            counts=dict(counts),
            editable=len(changes),
            requirements=notes,
            blockers=blockers,
        ),
        Plan(selected, changes, [], today),
        config,
        catalog,
    )
