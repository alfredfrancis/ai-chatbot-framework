#!/usr/bin/env bash
# Run a command as a non-root user, for containers where the agent is root (cloud sessions).
# Sandboxes refuse to run as root (sandbox._owner), so Docker tests and `make e2e-docker` need this:
#   scripts/agent/as-user.sh make test
#   scripts/agent/as-user.sh make e2e-docker
# It starts dockerd if it isn't running (docker-up.sh), makes the user (ACF_DEV_USER, default acfdev) once, adds it
# to the docker group, gives it the folders the tests write, and copies a CA bundle it can't read (e.g. under /root) to a readable place.
set -euo pipefail
[ $# -gt 0 ] || { echo "usage: $0 <command> [args…]" >&2; exit 64; }
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if [ "$(id -u)" != 0 ]; then cd "$ROOT" && exec "$@"; fi
"$ROOT/scripts/agent/docker-up.sh"

U="${ACF_DEV_USER:-acfdev}"
id "$U" >/dev/null 2>&1 || useradd -m -s /bin/bash "$U"
getent group docker >/dev/null && id -nG "$U" | tr ' ' '\n' | grep -qx docker || usermod -aG docker "$U" 2>/dev/null || true
H="$(getent passwd "$U" | cut -d: -f6)"
mkdir -p "$H/tmp" && chown "$U" "$H/tmp"

# Folders the test runs write. The rest of the checkout stays root's (git keeps working for root). Playwright
# deletes and recreates frontend/test-results, so the user also owns frontend/ itself (not what is in it).
chown "$U" "$ROOT/frontend"
for d in frontend/test-results frontend/playwright-report frontend/dist docs/screenshots/e2e backend/evals/results; do
  mkdir -p "$ROOT/$d" && chown -R "$U" "$ROOT/$d"
done

ENVS=(HOME="$H" USER="$U" TMPDIR="$H/tmp" PYTHONDONTWRITEBYTECODE=1 PYTEST_ADDOPTS="-p no:cacheprovider ${PYTEST_ADDOPTS:-}")
# Variables naming a CA bundle the user can't read (the cloud proxy's): point them at a readable copy.
for name in $(compgen -e); do
  val="${!name}"
  if [[ "$val" == /root/*.crt || "$val" == /root/*.pem ]] && [ -f "$val" ]; then
    copy="/usr/local/share/acf-dev/$(basename "$val")"
    [ -f "$copy" ] || { mkdir -p /usr/local/share/acf-dev && cp "$val" "$copy" && chmod 644 "$copy"; }
    ENVS+=("$name=$copy")
  fi
done
cd "$ROOT"
exec runuser -u "$U" -- env "${ENVS[@]}" "$@"
