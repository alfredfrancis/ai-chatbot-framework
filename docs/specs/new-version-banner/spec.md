# New version banner

## User story

As a person who keeps AI Chatbot Framework open in a tab for days, I want to be told when a new version is out,
so that I get its fixes without wondering why a bug I was told is fixed is still there.

## Acceptance criteria

- [x] `/api/health` reports the build the server serves (`build`: the entry script of `index.html`; `""` without a
      built web app).
- [x] The page compares that build with the script it loaded when the window gets focus, at most once a minute.
- [ ] It also checks when the tab becomes visible, after it reconnects to the server, and every 15 minutes (same
      check, other triggers; no e2e drives them yet).
- [x] A different build shows a banner at the top, "A new version is ready.", with a Reload button that reloads the
      page. The app never reloads by itself, so text being typed is not lost.
- [x] Empty state: the same build, or no build reported (a development server), shows nothing.
- [x] Error state: a health check that fails shows nothing and is tried again on the next trigger.
- [x] Works at 390px wide, in light and dark.

## Out of scope

- Reloading by itself, or keeping a half-typed message across the reload.
- A rolling deploy where the tab asks an old process: the banner may show (or not) until the rollout ends.

## Evidence

| Criterion | Proven by |
|---|---|
| health reports the build | `backend/tests/test_pwa.py::test_health_reports_the_build_it_serves` |
| checks, banner, reload, nothing on same build or error | `frontend/e2e/new-version.spec.ts` › "a new build shows a banner that reloads the page" |
| 390px, light | `frontend/e2e/new-version.spec.ts` › "the banner reads well on a phone, in light" |
