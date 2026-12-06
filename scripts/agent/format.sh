#!/usr/bin/env bash
# PostToolUse hook (.claude/settings.json): format a Python file the agent just wrote or edited, and fix its
# imports, so `make lint` doesn't fail on style. Never blocks: lint errors that need a human stay for `make lint`.
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
RUFF="$ROOT/.venv/bin/ruff"
[ -x "$RUFF" ] || exit 0
file="$(python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("tool_input") or {}).get("file_path",""))' 2>/dev/null)"
case "$file" in
  "$ROOT"/backend/*.py | backend/*.py) ;;
  *) exit 0 ;;
esac
cd "$ROOT/backend" || exit 0
"$RUFF" check --fix --select I --quiet "$file" >/dev/null 2>&1
"$RUFF" format --quiet "$file" >/dev/null 2>&1
exit 0
