---
description: Run every check AI Chatbot Framework's CI runs and report results honestly
---
Run, in order, and report each as pass/fail with the relevant output for failures:
1. `make check` (lint, design rules, guard self-test, generated files, build, backend tests without Docker)
2. `make test` — when you are root and `docker info` works, run it as `scripts/agent/as-user.sh make test`
   (sandboxes refuse root); say whether the Docker tests ran or skipped.
3. `make e2e-docker` if `docker info` succeeds (through `scripts/agent/as-user.sh` when root), otherwise
   `make e2e` (say which one ran).
4. `make evals`; and `make evals-real` if `ACF_LLM_API_KEY` is set (report the summary table).

Do not change tests, checks or eval thresholds to make them pass. If something fails, diagnose the root cause
and propose a fix.
