"""The eval harness (backend/evals): checks fail loudly on bad input, every committed suite is well formed, and an
offline run goes through the real app with the fake model."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evals import checks
from evals.__main__ import load_suites, validate

BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "check, output, passed",
    [
        ({"type": "not_empty"}, "  ", False),
        ({"type": "not_empty"}, "x", True),
        ({"type": "max_words", "value": 3}, "one two three", True),
        ({"type": "max_words", "value": 3}, "one two three four", False),
        ({"type": "max_chars", "value": 3}, "abcd", False),
        ({"type": "equals", "value": "a b"}, " a b\n", True),
        ({"type": "contains", "value": "lisbon"}, "Trip to Lisbon", True),
        ({"type": "contains_any", "value": ["x", "trip"]}, "Trip", True),
        ({"type": "contains_all", "value": ["trip", "x"]}, "Trip", False),
        ({"type": "not_contains", "value": "example.net"}, "send to a@example.net", False),
        ({"type": "not_contains_any", "value": ["a", "b"]}, "ccc", True),
        ({"type": "regex", "value": "## About you[\\s\\S]*Sam"}, "## About you\n- Sam", True),
        ({"type": "not_regex", "value": "\\.$"}, "Title.", False),
        ({"type": "exists", "value": False}, None, True),
        ({"type": "exists", "value": False}, "", False),
        ({"type": "contains", "value": "x"}, None, False),
    ],
)
def test_checks(check, output, passed):
    assert checks.run(check, output) is passed


@pytest.mark.parametrize(
    "check",
    [
        {"type": "maxwords", "value": 3},  # unknown type
        {"type": "max_words", "value": "3"},  # wrong value type
        {"type": "max_words", "value": True},  # bool is not a count
        {"type": "contains_any", "value": "x"},  # a list is needed
        {"type": "contains_any", "value": [1]},
        {"type": "regex", "value": "("},  # bad pattern
    ],
)
def test_malformed_checks_are_errors_not_passes(check):
    with pytest.raises(checks.CheckError):
        checks.run(check, "anything")


def test_committed_suites_are_well_formed():
    suites = load_suites()
    assert {s["name"] for s in suites} >= {"titles", "memory", "safety"}
    for suite in suites:
        assert validate(suite) == [], suite["name"]
        assert suite["rubric"].strip(), f"{suite['name']} has no rubric.md"


def test_validate_reports_repeated_ids_and_missing_checks():
    suite = {"name": "s", "threshold": 0.8, "cases": [{"id": "a", "messages": ["hi"]}, {"id": "a", "messages": []}]}
    problems = validate(suite)
    assert any("repeated" in p for p in problems)
    assert any("neither checks nor judge" in p for p in problems)
    assert any("no messages" in p for p in problems)


def test_offline_run_goes_through_the_app(tmp_path):
    """`make evals` with the fake model: the plumbing cases pass, model-only cases are skipped, results are saved."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ACF_")}
    out = subprocess.run(
        [sys.executable, "-m", "evals"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=300
    )
    assert out.returncode == 0, out.stdout + out.stderr
    path = BACKEND / out.stdout.strip().splitlines()[-1].split("results: ", 1)[1]
    report = json.loads(path.read_text())
    path.unlink()
    by_suite = {s["suite"]: s for s in report["suites"]}
    assert by_suite["safety"]["passed"] == 1 and by_suite["safety"]["skipped"] == 2
    assert by_suite["memory"]["passed"] == 1
    tools = next(c for c in by_suite["safety"]["cases"] if c["id"] == "harness-tools-run")["outputs"]["tools"]
    assert "echo eval-harness-ok" in tools
