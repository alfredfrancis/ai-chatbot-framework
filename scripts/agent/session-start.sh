#!/usr/bin/env bash
# SessionStart hook (.claude/settings.json): get a fresh cloud container ready to run every check.
# Only acts in Claude Code cloud sessions (CLAUDE_CODE_REMOTE=true); on a laptop it does nothing.
# Idempotent, and quick once the environment's setup script has installed the dependencies.
# What it prints goes into the agent's context, so it says what is ready and what isn't.
set -uo pipefail
[ "${CLAUDE_CODE_REMOTE:-}" = true ] || exit 0
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
LOG=/tmp/acf-session-start.log
note=()

if [ ! -x .venv/bin/python ] || [ ! -d frontend/node_modules ]; then
  if make setup >"$LOG" 2>&1; then note+=("deps: installed now (make setup)"); else note+=("deps: make setup FAILED, see $LOG"); fi
else
  note+=("deps: ready")
fi

# Release tags let the guard hook tell released migrations apart (cloud clones come without tags).
git fetch --tags --quiet origin 2>/dev/null || true

if command -v dockerd >/dev/null; then
  if ! docker info >/dev/null 2>&1; then
    (dockerd >/tmp/dockerd.log 2>&1 &)
    for _ in $(seq 1 30); do docker info >/dev/null 2>&1 && break; sleep 1; done
  fi
  if docker info >/dev/null 2>&1; then
    note+=("docker: running (as root you're refused a sandbox: run Docker tests via scripts/agent/as-user.sh)")
  else
    note+=("docker: dockerd did not start, see /tmp/dockerd.log; Docker tests will skip")
  fi
else
  note+=("docker: not installed; Docker tests will skip")
fi
command -v redis-server >/dev/null && note+=("redis-server: available (bus/cluster tests run)")
[ -n "${ACF_LLM_API_KEY:-}" ] && note+=("ACF_LLM_API_KEY: set, so \`make evals-real\` can measure the real model")

echo "AI Chatbot Framework session setup (scripts/agent/session-start.sh):"
printf '  - %s\n' "${note[@]}"
echo "  Before you finish: make check; then make test / make e2e as AGENTS.md says."
exit 0
