#!/usr/bin/env bash
# Starts AI Chatbot Framework for end-to-end tests with a fresh data dir, pointing at the fake model server.
set -euo pipefail
# Settings come from ACF_* variables: drop any the shell or a dev container set (e.g. ACF_LLM_MODEL), so the
# app runs on the configuration below. ACF_PORT and ACF_SECRET_KEY are read on purpose and kept.
for name in $(compgen -e | grep '^ACF_' | grep -v -x -e ACF_PORT -e ACF_SECRET_KEY); do unset "$name"; done
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY=python3
DATA="${E2E_DATA_DIR:-$ROOT/frontend/test-results/acf-data}"
rm -rf "$DATA" && mkdir -p "$DATA"
export ACF_DATA_DIR="$DATA"
# Before anything opens the database: emptying it below reads its stored secrets with this key.
export ACF_SECRET_KEY="${ACF_SECRET_KEY:-e2e-secret-key-that-is-long-enough-0000}"
# E2E_DB_URL (e.g. PostgreSQL in CI) is emptied first so every run starts clean; default is SQLite in $DATA.
if [ -n "${E2E_DB_URL:-}" ]; then
  export ACF_DB_URL="$E2E_DB_URL"
  (cd "$ROOT/backend" && "$PY" -c "from acf import db, config; db.init_db(); db.Base.metadata.drop_all(db._engine); db.Base.metadata.create_all(db._engine)")
fi
export ACF_FRONTEND_DIST="$ROOT/frontend/dist"
export ACF_SANDBOX="${E2E_SANDBOX:-local}"
export ACF_SANDBOX_IMAGE="${E2E_SANDBOX_IMAGE:-python:3.12-alpine}"
export ACF_LLM_PROVIDER=anthropic
export ACF_LLM_BASE_URL="http://127.0.0.1:${FAKE_LLM_PORT:-9100}"
export ACF_LLM_API_KEY=test-key
export ACF_SCHEDULER_INTERVAL=2
# A background review every 2 user messages (learning.spec); without a "learn:" message it saves nothing.
export ACF_REVIEW_INTERVAL=2
export ACF_SANDBOX_PREFIX=acf-e2e
# Main account from the environment; sign-ups stay open so every spec can make its own user.
export ACF_ADMIN_EMAIL=owner@example.com ACF_ADMIN_PASSWORD="owner password" ACF_ADMIN_NAME=Olivia
export ACF_ALLOW_SIGNUP=true
export ACF_MCP_PRESETS_FILE="$ROOT/frontend/e2e/presets.json"
# The fake MCP and model servers listen on 127.0.0.1; any other private address stays refused (connections.spec).
export ACF_ALLOW_PRIVATE_HOSTS=127.0.0.1
cd "$ROOT/backend"
PORT="${ACF_PORT:-8765}"
export ACF_PUBLIC_URL="http://127.0.0.1:$PORT"  # invite links point here
# E2E_REPLICAS=2 (or more): that many app processes sharing run state through Redis, behind a round-robin
# proxy on $PORT, so every page load, request and chat connection may land on a different one.
REPLICAS="${E2E_REPLICAS:-1}"
PIDS=()
# A spec can stop and start an app process (stopApp / startApp in helpers.ts): it writes $CTL/app-<n>.hold
# and stops the pid in $CTL/app-<n>.pid; app <n> starts it again once the hold is gone. An exit without a
# hold (a crash) ends the loop, as before.
CTL="${E2E_CTL_DIR:-$ROOT/frontend/test-results/acf-ctl}"
rm -rf "$CTL" && mkdir -p "$CTL"
cleanup() {
  [ ${#PIDS[@]} -gt 0 ] && kill "${PIDS[@]}" 2>/dev/null
  cat "$CTL"/app-*.pid 2>/dev/null | xargs -r kill 2>/dev/null
  true
}
trap cleanup EXIT
trap 'exit 143' INT TERM
app() {
  while :; do
    while [ -e "$CTL/app-$1.hold" ]; do sleep 0.1; done
    "$PY" -m uvicorn acf.main:app --host 127.0.0.1 --port "$2" --log-level warning &
    echo $! > "$CTL/app-$1.pid"
    wait $! || true
    [ -e "$CTL/app-$1.hold" ] || return
  done
}
serve() {
  if [ "$REPLICAS" -le 1 ]; then
    app 1 "$PORT"
    return
  fi
  if [ -z "${E2E_REDIS_URL:-}" ]; then
    REDIS_PORT=$((PORT + 100))
    redis-server --port "$REDIS_PORT" --bind 127.0.0.1 --save "" --appendonly no >/dev/null &
    PIDS+=($!)
    E2E_REDIS_URL="redis://127.0.0.1:$REDIS_PORT/0"
  fi
  export ACF_REDIS_URL="$E2E_REDIS_URL" ACF_REDIS_PREFIX="acf-e2e-$$"
  BACKENDS=()
  for i in $(seq 1 "$REPLICAS"); do
    P=$((PORT + i))
    app "$i" "$P" &
    PIDS+=($!)
    BACKENDS+=("$P")
  done
  "$PY" -m tests.fakes.round_robin --listen "$PORT" --to "$(IFS=,; echo "${BACKENDS[*]}")"
}
if [ "$ACF_SANDBOX" = docker ]; then
  docker ps -aq --filter name=acf-e2e- | xargs -r docker rm -f >/dev/null
  # As in production: the app reaches Docker only through the narrow proxy, on its own sandbox network.
  export ACF_SANDBOX_NETWORK="${E2E_SANDBOX_NETWORK:-acf-e2e-sandbox}" ACF_SANDBOX_BRIDGE="${E2E_SANDBOX_BRIDGE:-acf-e2e0}"
  PROXY_PORT="${E2E_DOCKER_PROXY_PORT:-2399}"
  "$PY" -m acf.docker_proxy --listen "127.0.0.1:$PROXY_PORT" --socket "${E2E_DOCKER_SOCKET:-/var/run/docker.sock}" &
  PIDS+=($!)
  export DOCKER_HOST="tcp://127.0.0.1:$PROXY_PORT"
fi
serve
