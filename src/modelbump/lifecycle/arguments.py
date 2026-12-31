import argparse
import datetime as dt
from pathlib import Path


def arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("-C", "--root", type=Path, default=Path("."))
    p.add_argument(
        "--suite",
        default=".modelbump/suite.json",
        help="JSON manifest relative to root",
    )
    p.add_argument(
        "--today", type=dt.date.fromisoformat, help="freeze the lifecycle date"
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--offline", action="store_true", help="use recorded replies (default)"
    )
    mode.add_argument(
        "--endpoint", help="enable live requests to this HTTPS chat-completions URL"
    )
    p.add_argument("--max-calls", type=int, default=20000)
    p.add_argument(
        "--max-usd", default="0", help="total reservation budget for this invocation"
    )
    p.add_argument(
        "--reserve-usd",
        default="0",
        help="operator-approved maximum per request, including retries",
    )
    p.add_argument("--retries", type=int, default=0)
    p.add_argument(
        "--cache-dir",
        type=Path,
        help="private directory outside the checkout for replay",
    )
    p.add_argument(
        "--history-dir",
        type=Path,
        help="private directory outside the checkout for dated results",
    )
    p.add_argument(
        "--previous", type=Path, help="compare with an earlier run of the same workload"
    )
    p.add_argument("--report-json", type=Path)
    p.add_argument("--html", type=Path, help="write the standalone dashboard")
    p.add_argument("--summary", type=Path, help="append Markdown evidence")
    p.add_argument("--json", action="store_true", help="print versioned result")
    p.add_argument(
        "--schema", action="store_true", help="print result JSON Schema and exit"
    )
    p.add_argument(
        "--locations", action="store_true", help="show local paths for manual review"
    )
    p.add_argument(
        "--diff",
        action="store_true",
        help="print the local patch including source context",
    )
    p.add_argument(
        "--open-pr",
        action="store_true",
        help="open a draft only on a fresh live upgrade",
    )
    p.add_argument("--base")
    p.add_argument("--fail-on-regression", action="store_true")
