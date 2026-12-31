"""Bounded scoring functions over assertion results, without dynamic evaluation."""

from __future__ import annotations

import math
import re
from statistics import fmean

from jsonschema import Draft202012Validator

from .suite import Case, Check, Reply, decode, fingerprint


def formula(tokens: list[str], values: list[float]) -> float:
    """Postfix expression. c1 is the first check. No loops, names or functions from the host."""
    stack: list[float] = []
    for token in tokens:
        if re.fullmatch(r"c[1-9][0-9]?", token):
            stack.append(values[int(token[1:]) - 1])
        elif token in ("+", "-", "*", "min", "max"):
            b, a = stack.pop(), stack.pop()
            result = {
                "+": a + b,
                "-": a - b,
                "*": a * b,
                "min": min(a, b),
                "max": max(a, b),
            }[token]
            if not math.isfinite(result):
                raise ValueError("score overflow")
            stack.append(result)
        else:
            value = float(token)
            if not 0 <= value <= 1:
                raise ValueError("bad score constant")
            stack.append(value)
    if len(stack) != 1:
        raise ValueError("invalid formula")
    return min(1.0, max(0.0, stack[0]))


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"\w+", text.casefold())) + " "


def cosine(vectors: dict[str, list[float]], reference: str, text: str) -> float:
    """Cosine of pooled repository-owned domain embeddings. Unknown words contribute zero."""
    from collections import Counter

    def pool(sentence):
        counts = Counter(re.findall(r"\w+", sentence.casefold()))
        result = [0.0] * len(next(iter(vectors.values())))
        for word, count in counts.items():
            if word in vectors:
                for i, v in enumerate(vectors[word]):
                    result[i] += count * v
        return result

    a, b = pool(reference), pool(text)
    norm = math.hypot(*a) * math.hypot(*b)
    if not norm:
        return 0.0
    return max(0.0, min(1.0, sum(x * y for x, y in zip(a, b)) / norm))


def evaluate(check: Check, reply: Reply) -> float:
    want = check.expected
    if check.op == "calls":
        return float(
            fingerprint([c.model_dump() for c in reply.calls]) == fingerprint(want)
        )
    actual = reply.text
    if check.op in ("schema", "set_f1", "at_least") or check.path:
        actual = decode(actual)
        for field in check.path:
            if not (
                isinstance(actual, dict)
                and isinstance(field, str)
                or isinstance(actual, list)
                and isinstance(field, int)
            ):
                return 0.0
            actual = actual[field]
    if check.op == "schema":
        return float(Draft202012Validator(want).is_valid(actual))
    if check.op == "contains":
        return float(isinstance(actual, str) and want in actual)
    if check.op == "one_of":
        return float(any(fingerprint(actual) == fingerprint(v) for v in want))
    if check.op == "at_least":
        return float(type(actual) in (int, float) and actual >= want)
    if check.op == "cosine":
        return cosine(check.vectors, want, actual) if isinstance(actual, str) else 0.0
    if check.op == "concepts":
        if not isinstance(actual, str):
            return 0.0
        words = _words(actual)
        return fmean(any(_words(alias) in words for alias in group) for group in want)
    if check.op == "set_f1":
        if not isinstance(actual, list) or not all(isinstance(v, str) for v in actual):
            return 0.0
        predicted, gold = set(actual), set(want)
        return 2 * len(predicted & gold) / (len(predicted) + len(gold))
    return float(fingerprint(actual) == fingerprint(want))


def score(case: Case, reply: Reply) -> tuple[float, list[int]]:
    values = []
    failed = []
    for i, check in enumerate(case.checks, 1):
        try:
            value = evaluate(check, reply)
        except (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            RecursionError,
            OverflowError,
        ):
            value = 0.0
        if value < check.threshold:
            failed.append(i)
        values.append(value)
    if any(case.checks[i - 1].required for i in failed):
        return 0.0, failed
    if case.formula:
        return formula(case.formula, values), failed
    if case.scoring == "minimum":
        return min(values), failed
    if case.scoring == "product":
        return math.prod(values), failed
    weights = [c.weight for c in case.checks]
    return sum(v * w for v, w in zip(values, weights)) / sum(weights), failed
