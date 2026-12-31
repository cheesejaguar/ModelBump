"""Data-only repository contract. Never import repository modules."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Annotated, Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..scanner import repository_file

Unit = Annotated[float, Field(ge=0, le=1)]
Money = Annotated[float, Field(ge=0, le=1e9)]
Label = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9./:_-]{0,127}$")]
Text = Annotated[str, Field(min_length=1, max_length=65536)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Target(Strict):
    model: Label
    context: int = Field(gt=0, le=10**9)
    input_per_million: Money
    output_per_million: Money
    api: Label
    token_parameter: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    capabilities: list[
        Literal["tools", "json", "vision", "audio", "reasoning", "temperature"]
    ] = []
    deprecated: str | None = None
    retires: str | None = None

    @model_validator(mode="after")
    def dates(self):
        import datetime

        for d in [self.deprecated, self.retires]:
            if d is not None and datetime.date.fromisoformat(d).isoformat() != d:
                raise ValueError("expected ISO date")
        return self


class Policy(Strict):
    min_quality: Unit = 0.9
    max_loss: Unit = 0
    max_regressions: int = Field(default=0, ge=0)
    max_p95_ms: float | None = Field(default=None, gt=0)
    min_context: int = Field(default=1, gt=0)
    min_cases: int = Field(default=10, ge=2)
    min_savings: float = Field(default=0, ge=-1e9, le=1e12)
    # Dollar value per month of improving mean quality by one percentage point.
    dollars_per_point: Money = 0
    require_billed: bool = False


def check_schema(schema: dict, depth: int = 0) -> None:
    # Deliberately omit all URI resolution, regular expressions and combinators.
    allowed = {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "const",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
        "minLength",
        "maxLength",
        "description",
    }
    if depth > 12 or set(schema) - allowed or "type" not in schema:
        raise ValueError("unsupported schema")
    if not isinstance(schema.get("additionalProperties", True), bool):
        raise TypeError("additionalProperties must be boolean")
    for child in list(schema.get("properties", {}).values()) + (
        [schema["items"]] if "items" in schema else []
    ):
        if not isinstance(child, dict):
            raise TypeError("schema must be an object")
        check_schema(child, depth + 1)
    if depth == 0:
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError:
            raise ValueError("invalid schema") from None


class Tool(Strict):
    name: Label
    description: Text
    parameters: dict

    @model_validator(mode="after")
    def validate_parameters(self):
        check_schema(self.parameters)
        return self


class Call(Strict):
    name: Label
    arguments: dict


class Check(Strict):
    op: Literal[
        "equals",
        "contains",
        "schema",
        "calls",
        "concepts",
        "cosine",
        "set_f1",
        "one_of",
        "at_least",
    ]
    expected: Any
    vectors: dict[str, list[Annotated[float, Field(ge=-1e6, le=1e6)]]] = Field(
        default_factory=dict, max_length=5000
    )
    path: list[str | int] = Field(default_factory=list, max_length=12)
    weight: float = Field(default=1, gt=0, le=1000)
    required: bool = False
    threshold: Unit = 1

    @model_validator(mode="after")
    def validate_expected(self):
        v = self.expected
        if self.op == "cosine":
            dims = {len(vec) for vec in self.vectors.values()}
            if len(dims) != 1 or not 1 <= next(iter(dims)) <= 512:
                raise ValueError("expected equal vector dimensions")
            if not isinstance(v, str) or not any(
                w in self.vectors for w in re.findall(r"\w+", v.casefold())
            ):
                raise ValueError("reference needs an in-vocabulary word")
        elif self.vectors:
            raise ValueError("vectors require cosine")
        if self.op == "schema":
            if not isinstance(v, dict):
                raise ValueError("invalid schema")
            check_schema(v)
        if self.op == "calls":
            if self.path or not isinstance(v, list):
                raise ValueError("expected call list")
            for item in v:
                Call.model_validate(item)
        if self.op in ("one_of", "set_f1", "concepts"):
            if not isinstance(v, list) or not v or len(v) > 128:
                raise ValueError("expected nonempty list")
            if self.op == "set_f1" and not all(isinstance(x, str) for x in v):
                raise ValueError("expected string list")
            if self.op == "concepts" and not all(
                isinstance(g, list)
                and g
                and len(g) <= 32
                and all(isinstance(s, str) and re.search(r"\w", s) for s in g)
                for g in v
            ):
                raise ValueError("expected concept groups")
        if self.op == "contains" and (not isinstance(v, str) or not v):
            raise ValueError("expected substring")
        if self.op == "at_least" and type(v) not in (float, int):
            raise ValueError("expected number")
        return self


class Case(Strict):
    prompt: Text
    tools: list[Tool] = Field(default_factory=list, max_length=32)
    checks: list[Check] = Field(min_length=1, max_length=32)
    scoring: Literal["weighted_mean", "minimum", "product"] = "weighted_mean"
    formula: list[str] | None = Field(default=None, min_length=1, max_length=64)
    critical: bool = False

    @model_validator(mode="after")
    def validate_tools(self):
        if self.formula:
            from .scoring import formula

            try:
                formula(self.formula, [1.0] * len(self.checks))
            except IndexError:
                raise ValueError("invalid formula operands") from None
        tools = {t.name: t for t in self.tools}
        if len(tools) != len(self.tools):
            raise ValueError("duplicate tool")
        for check in self.checks:
            if check.op == "calls":
                for call in check.expected:
                    tool = tools.get(call["name"])
                    if not tool or not Draft202012Validator(tool.parameters).is_valid(
                        call["arguments"]
                    ):
                        raise ValueError("invalid expected call")
        return self


class Reply(Strict):
    text: str = Field(max_length=262144)
    calls: list[Call] = Field(default_factory=list, max_length=64)
    input_tokens: int = Field(ge=0, le=10**9)
    output_tokens: int = Field(ge=0, le=10**9)
    latency_ms: float = Field(gt=0, le=1e9)
    billed_usd: Money | None = None


class Suite(Strict):
    version: Literal[1]
    incumbent: Target
    candidate: Target
    dataset: Text
    fixtures: Text | None = None
    system: Text
    provisional: bool = False
    trials: int = Field(default=3, ge=1, le=100)
    max_tokens: int = Field(default=512, ge=1, le=65536)
    monthly_requests: int | None = Field(default=None, ge=1, le=10**12)
    observed_requests: int | None = Field(default=None, ge=1, le=10**12)
    observed_days: int | None = Field(default=None, ge=1, le=3650)
    policy: Policy = Policy()

    @model_validator(mode="after")
    def valid_pair(self):
        if self.incumbent.model == self.candidate.model:
            raise ValueError("models must differ")
        if (
            self.monthly_requests is None,
            self.observed_requests is None,
            self.observed_days is None,
        ) not in [(True, False, False), (False, True, True)]:
            raise ValueError("supply one workload")
        return self

    @property
    def monthly(self) -> float:
        return self.monthly_requests or 30 * (self.observed_requests or 0) / (
            self.observed_days or 1
        )


def decode(raw: str | bytes):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    def number(value):
        import math

        x = float(value)
        if not math.isfinite(x):
            raise ValueError("nonfinite number")
        return x

    return json.loads(
        raw, object_pairs_hook=unique, parse_float=number, parse_constant=number
    )


def fingerprint(data: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            data, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def read(root: Path, name: str):
    p = repository_file(root, name)
    if not p or p.stat().st_size > 8_000_000:
        raise ValueError("missing, unsafe or oversized input")
    return decode(p.read_bytes())


def load(root: Path, name: str, live: bool):
    suite = Suite.model_validate(read(root, name))
    rows = read(root, suite.dataset)
    if not isinstance(rows, list) or not 1 <= len(rows) * suite.trials <= 10000:
        raise ValueError("invalid workload")
    cases = [Case.model_validate(row) for row in rows]
    fixtures: dict[str, list[list[Reply]]] = {}
    if not live:
        raw = read(root, suite.fixtures or "")
        for target in [suite.incumbent, suite.candidate]:
            series = raw[target.model]
            if not isinstance(series, list) or len(series) != len(cases):
                raise ValueError("fixture count mismatch")
            fixtures[target.model] = []
            for trials in series:
                if not isinstance(trials, list) or len(trials) != suite.trials:
                    raise ValueError("trial count mismatch")
                fixtures[target.model].append([Reply.model_validate(t) for t in trials])
    return suite, cases, fixtures
