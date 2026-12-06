# Frontend notes for agents

Read the root AGENTS.md first (rule 7 is the design system). This adds what you need while working in here.

- **Imports in e2e specs** come from `./fixtures`, not `@playwright/test`. The fixture fails a test on any browser
  console error or page error, and `shot()` (helpers.ts) runs axe and fails on serious or critical WCAG 2.2 A/AA
  problems. A test that breaks things on purpose declares it: `allowConsoleErrors(/net::ERR_CONNECTION_REFUSED/)`.
  `E2E_CHECKS_REPORT=1 npm run e2e` writes every finding to `test-results/checks.jsonl` instead of failing (to
  survey a large change).
- **Design rules are checked**: `npm run check:design` fails on a colour pair under WCAG AA in either theme, a raw
  colour outside `tokens.css`, a font-size under 13px, spacing off the 4px grid or controls under 40px. Fix the
  component or `design/tokens.json`, never the check.
- **Generated, never hand-edited** (the guard hook refuses): `src/tokens.css` and `DESIGN.md` (from
  `design/tokens.json` + `design/README.md`, `npm run tokens`), `backend/acf/builtin_skills/openui/reference.md`
  (from `src/openui/`, `npm run openui-prompt`). `npm run build` regenerates all three; commit them.
- **Select by role and label** in specs; a changed accessible name changes the tests, which is the point.
- **Playwright is pinned to 1.63.0** to match the preinstalled browser. Don't run `playwright install`.
- **Screenshots** from `shot()` land in `docs/screenshots/e2e/`; put the ones that prove a UI change in the PR.
