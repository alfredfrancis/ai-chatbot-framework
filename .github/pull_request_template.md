## What and why

<!-- One paragraph: what changes for the person using AI Chatbot Framework, and why. Link the spec if there is one
     (docs/specs/<slug>/spec.md). -->

## Test plan

<!-- Tick only what you ran on this branch. Say why for anything left unticked. -->

- [ ] `make check` (lint, design rules, generated files, build, backend tests without Docker)
- [ ] `make test` (with Docker: `scripts/agent/as-user.sh make test` when you are root)
- [ ] `make e2e` (UI changes)
- [ ] `make e2e-docker` (sandbox or MCP changes)
- [ ] `make evals` / `make evals-real` (prompt, review, titles or other AI behaviour)
- [ ] PostgreSQL: `ACF_TEST_DB_URL=postgresql://… make test` (model or query changes)

## Evidence

<!-- What proves it works. Match the kind of change:
     - UI state: the screenshots from docs/screenshots/e2e/ the new spec writes (light, dark, 390px if layout).
     - UI flow: the Playwright spec name, and a short recording if the flow is the point.
     - API: the pytest that drives it, and its output.
     - AI behaviour: the `make evals-real` summary table (before and after for a prompt change).
     - Refactor: "No visible change", and which tests cover the code. -->

## Checklist

- [ ] Reviewed against [docs/review.md](../docs/review.md)
- [ ] Migration, if any, is expand/contract: the previous release still runs on the new schema
- [ ] README/docs updated where behaviour or configuration changed
- [ ] No secrets, real personal data or model output in fixtures, evals or screenshots
