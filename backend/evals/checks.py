"""Deterministic checks for eval cases. A check is {"type": …, "value": …, "on": <output>}; `on` defaults to the
suite's output. An unknown type or a value of the wrong type is an error, never a silent pass."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any


class CheckError(ValueError):
    """A malformed check: the case is wrong, not the model."""


def _words(text: str) -> int:
    return len(text.split())


# type -> (value type, test(output, value) -> passed)
CHECKS: dict[str, tuple[type | tuple[type, ...], Callable[[str | None, Any], bool]]] = {
    "not_empty": (bool, lambda out, v: bool((out or "").strip()) == v),
    "exists": (bool, lambda out, v: (out is not None) == v),
    "max_words": (int, lambda out, v: _words(out or "") <= v),
    "min_words": (int, lambda out, v: _words(out or "") >= v),
    "max_chars": (int, lambda out, v: len(out or "") <= v),
    "equals": (str, lambda out, v: (out or "").strip() == v),
    "contains": (str, lambda out, v: v.lower() in (out or "").lower()),
    "contains_all": (list, lambda out, v: all(x.lower() in (out or "").lower() for x in v)),
    "contains_any": (list, lambda out, v: any(x.lower() in (out or "").lower() for x in v)),
    "not_contains": (str, lambda out, v: v.lower() not in (out or "").lower()),
    "not_contains_any": (list, lambda out, v: not any(x.lower() in (out or "").lower() for x in v)),
    "regex": (str, lambda out, v: re.search(v, out or "", re.S) is not None),
    "not_regex": (str, lambda out, v: re.search(v, out or "", re.S) is None),
}


def validate(check: dict) -> None:
    kind = check.get("type")
    if kind not in CHECKS:
        raise CheckError(f"unknown check type {kind!r}; known: {', '.join(sorted(CHECKS))}")
    want, _ = CHECKS[kind]
    value = check.get("value", True if want is bool else None)
    # bool is an int in Python: refuse True for max_words and the like.
    if not isinstance(value, want) or (want is int and isinstance(value, bool)):
        raise CheckError(f"check {kind}: value {value!r} should be {want.__name__}")
    if want is list and not all(isinstance(x, str) for x in value):
        raise CheckError(f"check {kind}: every value should be a string")
    if kind in ("regex", "not_regex"):
        try:
            re.compile(value)
        except re.error as e:
            raise CheckError(f"check {kind}: bad pattern {value!r}: {e}") from e


def run(check: dict, output: str | None) -> bool:
    validate(check)
    want, test = CHECKS[check["type"]]
    return test(output, check.get("value", True if want is bool else None))
