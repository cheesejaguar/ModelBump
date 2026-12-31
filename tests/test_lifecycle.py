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
