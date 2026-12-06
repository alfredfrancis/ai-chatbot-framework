#!/usr/bin/env bash
# Regenerates the generated files (npm run build does) and fails if that changed any of them: they were stale,
# or someone edited one by hand. Compares before/after, so it works on uncommitted changes too.
set -euo pipefail
cd "$(dirname "$0")/.."
FILES=(frontend/src/tokens.css DESIGN.md backend/acf/builtin_skills/openui/reference.md)
before="$(sha256sum "${FILES[@]}")"
(cd frontend && npm run -s build >/dev/null)
after="$(sha256sum "${FILES[@]}")"
if [ "$before" != "$after" ]; then
  diff <(echo "$before") <(echo "$after") | grep '^>' | awk '{print "  regenerated: " $3}'
  echo "Generated files were stale or hand-edited; they are regenerated now. Review and commit them."
  echo "Sources: design/tokens.json, design/README.md, frontend/src/openui/ (AGENTS.md rule 7)."
  exit 1
fi
echo "generated files: current"
