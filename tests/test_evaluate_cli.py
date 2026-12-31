"""Black-box CLI and composite Action checks, with local HTTP transport."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/lifecycle"
NAME = ".modelbump/suite.json"


def cli(root, *args, status=0):
    proc = subprocess.run(
        [sys.executable, "-m", "modelbump", "evaluate", "-C", str(root), *args],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        timeout=25,
    )
    assert proc.returncode == status, proc.stderr
    return proc


def test_report_contract_and_history(tmp_path):
    history = tmp_path / "history"
    html = tmp_path / "page.html"
    proc = cli(
        EXAMPLE,
        "--offline",
        "--json",
        "--history-dir",
        history,
        "--today",
        "2026-11-27",
    )
    data = json.loads(proc.stdout)
    schema = json.loads((ROOT / "docs/evaluation-v1.schema.json").read_text())
    assert schema == json.loads(cli(EXAMPLE, "--schema").stdout)
    Draft202012Validator(schema).validate(data)
    assert data["version"] == "modelbump.evaluation.v1" and data["changes"] == 2
    previous = next(history.glob("*.json"))
    second = cli(
        EXAMPLE, "--previous", previous, "--html", html, "--diff", "--locations"
    )
    assert "Since 2026-11-27" in html.read_text()
    assert (
        "pricing_or_registry" in second.stdout
        and "+export const fallback" in second.stdout
    )
    for private in ["BK9", "CANCEL", "bookstore", "router.ts", "<script"]:
        assert private not in html.read_text() + proc.stdout
    assert "fresh live" in cli(EXAMPLE, "--open-pr", status=1).stderr


def test_action_shell(tmp_path):
    steps = yaml.safe_load((ROOT / "action.yml").read_text())["runs"]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "run")
    output = tmp_path / "output"
    env = dict(
        os.environ,
        MB_COMMAND="evaluate",
        MB_REGRESSION="true",
        MB_PATH=str(EXAMPLE),
        MB_SUITE=NAME,
        RUNNER_TEMP=str(tmp_path),
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
        GITHUB_OUTPUT=str(output),
        MODELBUMP_BIN=str(Path(sys.executable).parent / "modelbump"),
    )
    subprocess.run(["bash", "-c", script], check=True, env=env, cwd=ROOT)
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert outputs["updates"] == "2" and outputs["recommendation"] == "upgrade"
    assert json.loads(Path(outputs["report"]).read_text())["mode"] == "fixture"
    assert "Case breakdown" in Path(outputs["dashboard"]).read_text()
    assert "Rollback" in (tmp_path / "summary").read_text()


@pytest.fixture
def server():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((raw, self.headers.get("Authorization")))
            if self.path == "/redirect":
                self.send_response(307)
                self.send_header("Location", "/forbidden")
                self.end_headers()
                return
            if len(requests) == 1:
                self.send_error(429, "private-value")
                return
            cost = 0.001 if raw["model"] == "gpt-5-mini" else 0.004
            data = json.dumps(
                {
                    "choices": [{"message": {"content": "private-answer"}}],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "cost_usd": cost,
                    },
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

    http = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}", requests
    finally:
        http.shutdown()
        thread.join()
        http.server_close()


def minimal(root):
    shutil.copytree(EXAMPLE, root, dirs_exist_ok=True)
    suite = json.loads((root / NAME).read_text())
    suite.update(trials=1, policy={"min_cases": 2, "require_billed": True})
    (root / NAME).write_text(json.dumps(suite))
    (root / suite["dataset"]).write_text(
        json.dumps(
            [
                {
                    "prompt": f"private-{n}",
                    "checks": [{"op": "equals", "expected": "private-answer"}],
                }
                for n in range(2)
            ]
        )
    )


def test_http_and_reservations(tmp_path, server, monkeypatch):
    minimal(tmp_path)
    url, requests = server
    monkeypatch.setenv("MODELBUMP_API_KEY", "private-value")
    args = ["--endpoint", url, "--json", "--reserve-usd", "0.01", "--retries", "1"]
    limited = cli(tmp_path, *args, "--max-usd", "0.02", status=1)
    assert json.loads(limited.stdout)["error"] == "budget_exhausted"
    assert len(requests) == 2 and requests[0] == requests[1]
    requests.clear()
    proc = cli(tmp_path, *args, "--max-usd", "0.05")
    data = json.loads(proc.stdout)
    assert data["attempts"] == 5 and data["reserved_usd"] == 0.05
    assert data["metrics"]["incumbent"]["billed_usd"] == 0.008
    assert data["metrics"]["candidate"]["estimated_calls"] == 0
    assert data["recommendation"] == "upgrade"
    assert not any(token for _, token in requests)
    assert "private-" not in proc.stdout + proc.stderr
    for i in [1, 3]:
        a, b = requests[i][0], requests[i + 1][0]
        assert a.pop("model") != b.pop("model") and a == b


def test_no_redirects_or_implicit_spend(tmp_path, server):
    minimal(tmp_path)
    url, requests = server
    args = ["--endpoint", url + "/redirect", "--json"]
    cli(tmp_path, *args, status=1)
    assert requests == []
    proc = cli(tmp_path, *args, "--max-usd", "1", "--reserve-usd", ".01", status=1)
    assert json.loads(proc.stdout)["error"] == "provider_error" and len(requests) == 1


def test_historical_migration_shape(tmp_path):
    # Synthetic repo spanning UI, runtime, settings, tests and a budget table.
    minimal(tmp_path)
    (tmp_path / "router.ts").write_text(
        'client.send({model:"gpt-5.4-mini",max_tokens:650,temperature:0.2})'
    )
    (tmp_path / "panel.tsx").write_text('const selection = "gpt-5.4-mini"')
    (tmp_path / "budget.ts").write_text('const prices = {"gpt-5.4-mini": [2, 8]}')
    (tmp_path / "config.yaml").write_text("fallback: gpt-5.4-mini\n")
    (tmp_path / "model.test.ts").write_text('if (model === "gpt-5.4-mini") {}')
    suite = json.loads((tmp_path / NAME).read_text())
    suite["candidate"]["token_parameter"] = "max_completion_tokens"
    (tmp_path / NAME).write_text(json.dumps(suite))
    reply = {
        "text": "private-answer",
        "latency_ms": 12,
        "input_tokens": 12,
        "output_tokens": 5,
    }
    fixtures = {
        target["model"]: [[dict(reply, billed_usd=cost)] for _ in range(2)]
        for target, cost in [(suite["incumbent"], 0.01), (suite["candidate"], 0.002)]
    }
    (tmp_path / suite["fixtures"]).write_text(json.dumps(fixtures))
    r = json.loads(cli(tmp_path, "--json").stdout)
    assert r["recommendation"] == "investigate" and r["changes"] == 0
    assert r["inventory"]["counts"] == {
        "code": 2,
        "comparison": 1,
        "pricing_or_registry": 1,
        "fallback": 1,
    }
    assert "temperature" in str(r["reasons"]) and "max_completion_tokens" in str(
        r["reasons"]
    )
    (tmp_path / "router.ts").write_text(
        'client.send({model:"gpt-5.4-mini",max_completion_tokens:650})'
    )
    suite["incumbent"]["token_parameter"] = "max_completion_tokens"
    (tmp_path / NAME).write_text(json.dumps(suite))
    diff = cli(tmp_path, "--diff").stdout
    assert (
        "+++ b/panel.tsx" in diff
        and "+++ b/config.yaml" in diff
        and "+++ b/router.ts" in diff
    )
    assert "budget.ts" not in diff and "model.test.ts" not in diff


def test_reviewed_and_placeholder_lanes(tmp_path):
    minimal(tmp_path)
    suite = json.loads((tmp_path / NAME).read_text())
    # Independent synthetic parcel classifications. No external case material.
    items = [
        {
            "prompt": f"Route parcel {i} to the blue bay",
            "critical": True,
            "checks": [
                {
                    "op": "set_f1",
                    "path": ["destinations"],
                    "expected": ["blue", "inbound"],
                },
                {"op": "at_least", "path": ["count"], "expected": 1},
            ],
        }
        for i in range(33)
    ]
    (tmp_path / suite["dataset"]).write_text(json.dumps(items))
    reply = {
        "text": '{"destinations":["inbound","blue"],"count":1}',
        "latency_ms": 10,
        "input_tokens": 15,
        "output_tokens": 10,
    }
    fixtures = {
        target["model"]: [[dict(reply, billed_usd=cost)] for _ in items]
        for target, cost in [(suite["incumbent"], 0.01), (suite["candidate"], 0.002)]
    }
    f = tmp_path / suite["fixtures"]
    f.write_text(json.dumps(fixtures))
    suite["provisional"] = True
    (tmp_path / NAME).write_text(json.dumps(suite))
    assert json.loads(cli(tmp_path, "--json").stdout)["recommendation"] == "investigate"
    suite["provisional"] = False
    (tmp_path / NAME).write_text(json.dumps(suite))
    assert json.loads(cli(tmp_path, "--json").stdout)["recommendation"] == "upgrade"
    fixtures[suite["candidate"]["model"]][24][0]["text"] = (
        '{"destinations":["outbound"],"count":0}'
    )
    f.write_text(json.dumps(fixtures))
    report = json.loads(
        cli(tmp_path, "--json", "--fail-on-regression", status=2).stdout
    )
    assert report["recommendation"] == "reject" and report["pairs"][24][
        "new_failures"
    ] == [1, 2]


def test_changed_recording_invalidates_cache_but_preserves_history(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(EXAMPLE, app)
    report = tmp_path / "before.json"
    cache = tmp_path / "cache"
    cli(app, "--report-json", report, "--cache-dir", cache)
    f = app / ".modelbump/replies.json"
    data = json.loads(f.read_text())
    data["gpt-5-mini"][0][0]["text"] = "private-marker"
    f.write_text(json.dumps(data))
    page = tmp_path / "comparison.html"
    r = json.loads(
        cli(
            app, "--json", "--cache-dir", cache, "--previous", report, "--html", page
        ).stdout
    )
    assert r["cache_hits"] == 0 and r["recommendation"] == "reject"
    assert (
        "Quality -5.56 pp" in page.read_text()
        and "private-marker" not in page.read_text()
    )
    assert r["run_id"] != json.loads(report.read_text())["run_id"]


def test_untrusted_fields_remain_private(tmp_path):
    minimal(tmp_path)
    suite = json.loads((tmp_path / NAME).read_text())
    suite["policy"]["min_quality"] = "private-input"
    suite["private-key"] = True
    (tmp_path / NAME).write_text(json.dumps(suite))
    proc = cli(tmp_path, status=1)
    assert "private-" not in proc.stderr and "min_quality" in proc.stderr
