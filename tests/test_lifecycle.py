from decimal import Decimal
from pathlib import Path

import pytest

from modelbump.lifecycle.providers import Fixture
from modelbump.lifecycle.runner import Budget, run
from modelbump.lifecycle.suite import Case, load

ROOT = Path(__file__).resolve().parents[1] / "examples/lifecycle"
NAME = ".modelbump/suite.json"


def offline(limit=100, cache=None):
    suite, cases, fixtures = load(ROOT, NAME, False)
    b = Budget(limit, Decimal(0), Decimal(0))
    key, results = run(suite, cases, Fixture(fixtures), b, cache)
    return key, b, results


def test_replay(tmp_path):
    key, b, partial = offline(7, tmp_path)
    assert b.error == "budget_exhausted" and len(partial) == 7
    again, b, results = offline(29, tmp_path)
    assert b.hits == 7 and b.calls == 29 and not b.error
    assert key == again and results == offline()[2]
    assert [(r.case, r.trial, r.side, r.failed) for r in results if r.quality != 1] == [
        (4, 2, "incumbent", [1])
    ]
    assert not any("CANCEL" in p.read_text() for p in tmp_path.iterdir())


@pytest.mark.parametrize(
    "check",
    [
        {
            "op": "schema",
            "expected": {
                "type": "object",
                "properties": {"x": {"type": "string", "$ref": "https://example.com"}},
            },
        },
        {"op": "shell", "expected": "echo no"},
        {"op": "calls", "expected": [{"name": "lookup", "arguments": {}}]},
    ],
)
def test_untrusted_checks(check):
    with pytest.raises(ValueError):
        Case.model_validate({"prompt": "p", "checks": [check]})


def test_links_and_duplicate_keys(tmp_path):
    (tmp_path / "a").symlink_to(ROOT / NAME)
    with pytest.raises(ValueError):
        load(tmp_path, "a", False)
    (tmp_path / "b").write_text('{"version":1,"version":2}')
    with pytest.raises(ValueError, match="duplicate"):
        load(tmp_path, "b", False)


def decision(change=None, limit=100):
    import datetime as dt

    from modelbump.lifecycle.decision import compare
    from modelbump.lifecycle.migration import inspect

    suite, cases, fixtures = load(ROOT, NAME, False)
    if change:
        change(suite, fixtures[suite.candidate.model])
    day = dt.date(2026, 12, 31)
    info, plan, _, _ = inspect(ROOT, suite, cases, NAME, day)
    b = Budget(limit, Decimal(0), Decimal(0))
    key, items = run(suite, cases, Fixture(fixtures), b)
    return compare(suite, cases, key, b, items, info, day.isoformat(), False), plan


def test_decision_and_table_safety():
    from modelbump.editor import render_diff

    r, plan = decision()
    assert r.recommendation == "upgrade" and r.changes == 2
    assert r.inventory.counts == {"code": 1, "fallback": 1, "pricing_or_registry": 1}
    assert r.metrics["candidate"].p95_ms == 580
    assert r.metrics["candidate"].input_tokens == 5985
    assert r.metrics["candidate"].monthly_usd == pytest.approx(
        (332.5 * 0.25 + 68 * 2) * 0.25 * 30 / 7
    )
    assert r.ci95[0] == 0 and r.ci95[1] > 0
    assert [p.case for p in r.pairs if p.candidate > p.incumbent] == [4]
    added = [
        line
        for line in render_diff(ROOT, plan.changes).splitlines()
        if line.startswith("+export")
    ]
    assert added == [
        '+export const primary = "gpt-5-mini";',
        '+export const fallback = "gpt-5-mini";',
    ]


def test_investigate_or_defer():
    for change in [
        lambda s, f: setattr(s.policy, "min_cases", 7),
        lambda s, f: setattr(s.candidate, "api", "responses"),
        lambda s, f: setattr(s.policy, "require_billed", True),
    ]:
        r, _ = decision(change)
        assert r.recommendation == "investigate" and r.changes == 0
    r, _ = decision(limit=6)
    assert (
        r.error == "budget_exhausted"
        and not r.metrics
        and r.recommendation == "investigate"
    )
    r, _ = decision(lambda s, f: setattr(s.policy, "min_savings", 99999))
    assert r.recommendation == "defer"


def test_critical_regression_and_shutdown():
    def regress(s, f):
        f[1][0].calls[0].arguments["sku"] = "WRONG"
        s.policy.max_regressions = 1
        s.policy.min_quality = 0.8

    r, _ = decision(regress)
    assert r.recommendation == "reject" and r.pairs[1].new_failures == [1]
    assert "A critical assertion failed." in r.reasons
    r, _ = decision(lambda s, f: setattr(s.candidate, "retires", "2027-01-01"))
    assert r.inventory.candidate.status == "deprecated" and r.recommendation == "reject"


def test_domain_embeddings_and_custom_program():
    from modelbump.lifecycle.scoring import score
    from modelbump.lifecycle.suite import Reply

    case = Case.model_validate(
        {
            "prompt": "p",
            "checks": [
                {
                    "op": "cosine",
                    "expected": "delay",
                    "vectors": {
                        "delay": [1.0, 0.0],
                        "late": [0.99, 0.01],
                        "early": [0.0, 1.0],
                    },
                    "threshold": 0.99,
                },
                {"op": "contains", "expected": "train"},
            ],
            "formula": ["c1", "0.8", "*", "c2", "0.2", "*", "+"],
        }
    )
    reply = Reply(text="late train", input_tokens=8, output_tokens=2, latency_ms=55)
    result, failed = score(case, reply)
    assert result > 0.999 and not failed
    reply.text = "early train"
    assert score(case, reply) == (0.2, [1])
    with pytest.raises(ValueError):
        Case.model_validate({**case.model_dump(), "formula": ["c2", "__import__"]})
