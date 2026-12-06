---
description: Build a feature end to end (tests first, UI included) following AGENTS.md
argument-hint: <what to build>
---
Build this feature in AI Chatbot Framework: $ARGUMENTS

Follow AGENTS.md. In order:
1. Read the modules and tests this touches. Write `docs/specs/<slug>/spec.md` from `docs/specs/_template.md`:
   user story, acceptance criteria (empty and error states included), out of scope. Ask the user about open
   questions before building on a guess.
2. Write the failing tests first: a pytest for backend behaviour and a Playwright spec in `frontend/e2e/` that
   drives the UI by role/label and calls `shot()` at the key moment. Extend `backend/tests/fakes/fake_llm.py` if
   the scripted model needs a new rule. If the feature changes what the model is told (prompt, review, titles, a
   built-in skill), add eval cases in `backend/evals/`.
3. Implement backend, then UI using only the tokens in `design/tokens.json`.
4. Run `make check`, then `make test` and `make e2e` (`make e2e-docker` for sandbox/MCP changes; as root, through
   `scripts/agent/as-user.sh`). `make evals-real` for AI behaviour when a key is set. Fix until green.
5. Tick each acceptance criterion only with the test that proves it under Evidence. Update README.md/docs if
   configuration or behaviour changed. Self-review against `docs/review.md`. Summarise what changed and how it
   was verified.
