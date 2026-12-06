"""The coding-agent guard hook (scripts/agent/guard.py, wired in .claude/settings.json) refuses what it should."""

import json
import subprocess
import sys
from pathlib import Path

GUARD = Path(__file__).resolve().parents[2] / "scripts" / "agent" / "guard.py"


def run(event: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(GUARD)], input=json.dumps(event), capture_output=True, text=True)


def test_self_test_cases_pass():
    out = subprocess.run([sys.executable, str(GUARD), "--self-test"], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout


def test_refusal_names_the_regenerating_command():
    out = run({"tool_name": "Edit", "tool_input": {"file_path": str(GUARD.parents[2] / "frontend/src/tokens.css")}})
    assert out.returncode == 2
    assert "npm run tokens" in out.stderr


def test_allowed_calls_and_bad_input_pass_through():
    assert run({"tool_name": "Bash", "tool_input": {"command": "make test"}}).returncode == 0
    assert subprocess.run([sys.executable, str(GUARD)], input="not json", text=True).returncode == 0
