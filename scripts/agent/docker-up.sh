#!/usr/bin/env bash
# Start dockerd on demand, for containers without a service manager (cloud sessions). as-user.sh calls it, so
# `scripts/agent/as-user.sh make test` / `make e2e-docker` bring Docker up only when a run needs it.
# Does nothing if Docker is already reachable, dockerd isn't installed, or we aren't root. Never fails the caller.
set -uo pipefail
docker info >/dev/null 2>&1 && exit 0
command -v dockerd >/dev/null && [ "$(id -u)" = 0 ] || exit 0
echo "starting dockerd (log: /tmp/dockerd.log)" >&2
(dockerd >/tmp/dockerd.log 2>&1 &)
for _ in $(seq 1 30); do docker info >/dev/null 2>&1 && exit 0; sleep 1; done
echo "dockerd did not start, see /tmp/dockerd.log; Docker tests will skip" >&2
exit 0
