"""Opt-in evaluation CLI. Loading the module never starts a provider or a PR."""

from __future__ import annotations

import datetime as dt
import json
import sys
from decimal import Decimal

from pydantic import ValidationError

from ..editor import render_diff
from ..github import open_pull_requests
from .decision import Result, compare
from .migration import category, inspect
from .providers import Chat, Fixture
from .render import dashboard, markdown
from .runner import Budget, atomic, private_directory, run, workload_id
from .suite import Case, Check, Policy, Reply, Suite, Target, load


def execute(args) -> int:
    if args.schema:
        print(json.dumps(Result.model_json_schema(mode="serialization"), indent=2))
        return 0
    if args.json and (args.diff or args.locations):
        raise ValueError("incompatible output")
    root = args.root.resolve(strict=True)
    live = args.endpoint is not None
    if args.open_pr and (not live or args.cache_dir or args.today):
        print(
            "Drafts require a fresh live evaluation with today's date.", file=sys.stderr
        )
        return 1
    today = args.today or dt.date.today()
    suite, cases, fixtures = load(root, args.suite, live)
    inventory, plan, config, catalog = inspect(root, suite, cases, args.suite, today)
    budget = Budget(
        args.max_calls, Decimal(args.max_usd), Decimal(args.reserve_usd), args.retries
    )
    cache = private_directory(root, args.cache_dir) if args.cache_dir else None
    history = private_directory(root, args.history_dir) if args.history_dir else None
    previous = (
        Result.model_validate_json(args.previous.read_bytes())
        if args.previous
        else None
    )
    adapter = Chat(args.endpoint) if live else Fixture(fixtures)
    if previous and previous.workload_id != workload_id(suite, cases, adapter):
        print("The previous report uses a different workload.", file=sys.stderr)
        return 1
    key, records = run(suite, cases, adapter, budget, cache)
    result = compare(
        suite, cases, key, budget, records, inventory, today.isoformat(), live
    )
    data = result.model_dump_json(indent=2) + "\n"
    evidence = markdown(result)
    if history:
        atomic(history / f"{today}-{result.run_id}.json", data)
    if args.report_json:
        atomic(args.report_json, data)
    if args.summary:
        if args.summary.is_symlink():
            raise ValueError("unsafe summary")
        with args.summary.open("a", encoding="utf8") as f:
            f.write(evidence)
    if args.html:
        atomic(args.html, dashboard(result, previous))
    print(data if args.json else evidence, end="")
    if args.locations:
        for o in plan.occurrences:
            print(f"{category(o)} {json.dumps(o.location)}")
    if args.diff and result.changes:
        print(render_diff(root, plan.changes), end="")
    if args.open_pr and result.changes:
        actions = open_pull_requests(
            plan, root, catalog, config, today, base=args.base, evaluation=evidence
        )
        for action in actions:
            print(f"Draft {action.action} {action.url or ''}", file=sys.stderr)
    if budget.error:
        return 1
    return (
        2
        if args.fail_on_regression
        and (
            result.recommendation == "reject" or any(p.regression for p in result.pairs)
        )
        else 0
    )


def command(args) -> int:
    try:
        return execute(args)
    except ValidationError as exc:
        # Print only known field names and indexes. Extra keys and input values can contain secrets.
        fields = set().union(
            *(set(m.model_fields) for m in (Case, Check, Policy, Reply, Suite, Target))
        )
        error = exc.errors(
            include_input=False, include_context=False, include_url=False
        )[0]
        field = ".".join(
            str(k) for k in error["loc"] if isinstance(k, int) or k in fields
        )
        print(
            f"modelbump: invalid {field or 'evaluation data'} ({error['type']})",
            file=sys.stderr,
        )
        return 1
    except Exception:  # noqa: BLE001 - never log repository values, API errors or responses
        print(
            "modelbump: evaluation failed. Check suite and fixtures, output paths, budget and operator settings.",
            file=sys.stderr,
        )
        return 1
