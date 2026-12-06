#!/usr/bin/env python3
"""PreToolUse guard for coding agents (wired in .claude/settings.json).

Reads the hook's JSON on stdin. Exits 2 with a reason on stderr to refuse the call (the agent sees the reason);
exits 0 to allow it. It refuses:
  - hand edits to generated files, naming the command that regenerates them;
  - edits to migrations that shipped in a release tag (AGENTS.md: never edit a released migration);
  - git commands that skip hooks or rewrite a shared branch (--no-verify, commit -n, push --force without lease).

`python3 scripts/agent/guard.py --self-test` runs its own cases (also run by backend/tests/test_agent_guard.py).
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

GENERATED = {
    "frontend/src/tokens.css": "edit design/tokens.json, then `cd frontend && npm run tokens`",
    "DESIGN.md": "edit design/tokens.json or design/README.md, then `cd frontend && npm run tokens`",
    "backend/acf/builtin_skills/openui/reference.md": (
        "edit frontend/src/openui/, then `cd frontend && npm run openui-prompt`"
    ),
}
MIGRATIONS = "backend/acf/migrations/versions/"


def rel(path: str) -> str:
    p = Path(path)
    if not p.is_absolute():
        p = Path.cwd() / p
    try:
        return p.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def released(path: str) -> str | None:
    """The newest release tag that contains this file, if any."""
    try:
        tag = subprocess.run(
            ["git", "-C", str(ROOT), "tag", "--list", "v*", "--sort=-creatordate"],
            capture_output=True, text=True, timeout=10,
        ).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    if not tag:
        return None
    ok = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{tag[0]}:{path}"], capture_output=True)
    return tag[0] if ok.returncode == 0 else None


def check_file(path: str) -> str | None:
    r = rel(path)
    if r in GENERATED:
        return f"{r} is generated; don't edit it by hand: {GENERATED[r]}."
    if r.startswith(MIGRATIONS) and r.endswith(".py"):
        tag = released(r)
        if tag:
            return (f"{r} shipped in {tag}; never edit a released migration. "
                    "Write a new one: make migration m=\"…\" (AGENTS.md, Gotchas).")
    return None


HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\b", re.S)
SEPARATORS = {"&&", "||", ";", "|", "&"}


def check_bash(command: str) -> str | None:
    # Text in heredocs and quotes (a commit message that mentions a flag) is data, not arguments: only the git
    # command's own words count, up to the next shell separator.
    command = HEREDOC.sub("<<heredoc", command)
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        words = command.split()
    for i, w in enumerate(words):
        if w != "git":
            continue
        rest = words[i + 1 :]
        rest = rest[: next((j for j, x in enumerate(rest) if x in SEPARATORS), len(rest))]
        if "--no-verify" in rest:
            return "--no-verify skips the repository's checks. Fix what the hook reports instead."
        sub = next((x for x in rest if not x.startswith("-")), "")
        if sub == "commit" and any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", x) for x in rest):
            return "git commit -n skips the repository's checks. Fix what the hook reports instead."
        if sub == "push" and any(x in ("--force", "-f") or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", x) or x.startswith("+")
                                 for x in rest[rest.index(sub) + 1 :]):
            return "Force-push is refused. Use --force-with-lease, and only on a branch only you push to."
    for target, how in GENERATED.items():
        name = re.escape(Path(target).name)
        if re.search(rf"(>>?|\btee\b[^|;&]*|\bsed\s+-i[^|;&]*)\s*\S*{name}\b", command):
            return f"{target} is generated; don't write it from the shell: {how}."
    return None


def decide(event: dict) -> str | None:
    tool = event.get("tool_name", "")
    data = event.get("tool_input") or {}
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        path = data.get("file_path") or data.get("notebook_path") or ""
        return check_file(path) if path else None
    if tool == "Bash":
        return check_bash(data.get("command", ""))
    return None


def self_test() -> int:
    released_mig = f"{MIGRATIONS}0001_baseline.py"
    cases = [
        ({"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / "frontend/src/tokens.css")}}, True),
        ({"tool_name": "Write", "tool_input": {"file_path": str(ROOT / "DESIGN.md")}}, True),
        ({"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / "design/tokens.json")}}, False),
        ({"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / "backend/acf/llm.py")}}, False),
        ({"tool_name": "Bash", "tool_input": {"command": "git commit --no-verify -m x"}}, True),
        ({"tool_name": "Bash", "tool_input": {"command": "git commit -nm x"}}, True),
        ({"tool_name": "Bash", "tool_input": {"command": "git commit -m 'no -n here'"}}, False),
        ({"tool_name": "Bash", "tool_input": {"command": "git push --no-verify origin b"}}, True),
        ({"tool_name": "Bash", "tool_input": {"command": "git status && git commit --no-verify -m x"}}, True),
        # A commit message that mentions the flags is not using them.
        ({"tool_name": "Bash", "tool_input": {"command": "git commit -F - <<'EOF'\nNo --no-verify, git push -f\nEOF"}}, False),
        ({"tool_name": "Bash", "tool_input": {"command": "git commit -m 'refuse --no-verify'"}}, False),
        ({"tool_name": "Bash", "tool_input": {"command": "git commit -m x && ls -n"}}, False),
        ({"tool_name": "Bash", "tool_input": {"command": "git push --force origin main"}}, True),
        ({"tool_name": "Bash", "tool_input": {"command": "git push -f"}}, True),
        ({"tool_name": "Bash", "tool_input": {"command": "git push origin +main"}}, True),
        ({"tool_name": "Bash", "tool_input": {"command": "git push --force-with-lease origin b"}}, False),
        ({"tool_name": "Bash", "tool_input": {"command": "git push -u origin claude/x"}}, False),
        ({"tool_name": "Bash", "tool_input": {"command": "echo x >> frontend/src/tokens.css"}}, True),
        ({"tool_name": "Bash", "tool_input": {"command": "sed -i s/a/b/ DESIGN.md"}}, True),
        ({"tool_name": "Bash", "tool_input": {"command": "cat DESIGN.md | head"}}, False),
    ]
    if released(released_mig):
        cases.append(({"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / released_mig)}}, True))
    else:
        print("note: no release tags here (git fetch --tags); released-migration case not run")
    bad = [(e, want) for e, want in cases if bool(decide(e)) != want]
    for e, want in bad:
        print(f"FAIL: {e['tool_input']} should be {'refused' if want else 'allowed'}")
    print(f"{len(cases) - len(bad)}/{len(cases)} guard cases pass")
    return 1 if bad else 0


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    reason = decide(event)
    if reason:
        print(f"Refused by scripts/agent/guard.py: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
