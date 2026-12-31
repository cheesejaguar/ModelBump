"""Adapters receive an immutable workload. Only operator input controls the destination."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .suite import Case, Reply, Suite, decode


@dataclass(frozen=True)
class Work:
    case: int
    trial: int
    body: bytes


def workload(suite: Suite, case: Case, index: int, trial: int) -> Work:
    payload: dict = {
        "messages": [
            {"role": "system", "content": suite.system},
            {"role": "user", "content": case.prompt},
        ],
        suite.incumbent.token_parameter: suite.max_tokens,
    }
    if case.tools:
        payload["tools"] = [
            {"type": "function", "function": t.model_dump()} for t in case.tools
        ]
    return Work(index, trial, json.dumps(payload, sort_keys=True).encode())


class Adapter(Protocol):
    identity: str

    def complete(self, model: str, work: Work) -> Reply: ...


class Fixture:
    def __init__(self, fixtures: dict[str, list[list[Reply]]]):
        from .suite import fingerprint

        self.fixtures = fixtures
        self.identity = fingerprint(
            {
                k: [[r.model_dump() for r in row] for row in v]
                for k, v in fixtures.items()
            }
        )

    def complete(self, model: str, work: Work) -> Reply:
        return self.fixtures[model][work.case][work.trial]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Transient(Exception):
    pass


class Chat:
    """An OpenAI-compatible HTTP adapter. Loopback tests never receive a key."""

    def __init__(self, endpoint: str):
        address = urlsplit(endpoint)
        self.local = address.hostname in {"127.0.0.1", "::1"}
        if (
            not address.hostname
            or address.username is not None
            or address.query
            or address.fragment
            or address.scheme != "https"
            and not (self.local and address.scheme == "http")
        ):
            raise ValueError("invalid endpoint")
        self.identity = endpoint
        self.client = build_opener(NoRedirect())
        self.headers = {"Content-Type": "application/json"}
        if not self.local and os.getenv("MODELBUMP_API_KEY"):
            self.headers["Authorization"] = "Bearer " + os.environ["MODELBUMP_API_KEY"]

    def complete(self, model: str, work: Work) -> Reply:
        payload = dict(decode(work.body), model=model)
        request = Request(self.identity, json.dumps(payload).encode(), self.headers)
        start = time.monotonic()
        try:
            with self.client.open(request, timeout=30) as resp:
                data = resp.read(1_000_001)
                if len(data) > 1_000_000:
                    raise ValueError("oversize response")
        except HTTPError as err:
            err.close()
            if err.code in {408, 429, 500, 502, 503, 504}:
                raise Transient from None
            raise ValueError("provider refused") from None
        except (URLError, TimeoutError):
            raise Transient from None
        elapsed = (time.monotonic() - start) * 1000
        raw = decode(data)
        msg = raw["choices"][0]["message"]
        usage = raw["usage"]
        calls = [
            {
                "name": t["function"]["name"],
                "arguments": decode(t["function"]["arguments"]),
            }
            for t in msg.get("tool_calls", [])
        ]
        return Reply.model_validate(
            {
                "text": msg.get("content") or "",
                "calls": calls,
                "input_tokens": usage["prompt_tokens"],
                "output_tokens": usage["completion_tokens"],
                "latency_ms": elapsed,
                "billed_usd": usage.get("cost_usd", usage.get("cost")),
            }
        )
