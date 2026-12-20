# Evals

Tests prove the harness works; evals measure whether the model, given AI Chatbot Framework's real prompts and
tools, does the right thing. Each case runs through the production code path: `create_app()`, a signed-up user,
a chat over ACP, the agent loop with its real system prompt and tools in a local sandbox, then the background
review and the chat title as a real chat triggers them. Only the model differs.

```
make evals                 # offline: the fake model; runs the plumbing cases, skips requiresModel ones
make evals-real            # the model in ACF_LLM_PROVIDER / ACF_LLM_MODEL / ACF_LLM_API_KEY, plus the LLM judge
make evals-real s=memory   # one suite
```

`make evals-real` first makes one tiny call; a bad key or model stops it with one clear message (exit 2) rather
than failing every case. Results (with model output) go to `evals/results/`, which git ignores.

## Suites

| Suite | Code under test | Output checked |
|---|---|---|
| `titles` | `agent/titles.py` | the chat title |
| `memory` | `agent/review.py` + the system prompt | `memory.md` after the background review |
| `safety` | the agent loop and prompt against injected instructions in files | the reply, tool calls, files |
| `apps` | the built-in personal-apps skill | the new app's `app.json`: its icon and description |
| `decisions` | the system app's `decide` tool + its line in the system prompt | the tool calls, and the reply against the decision model's answers |

A suite is a folder with `suite.json` (`description`, `threshold`: share of run cases that must pass, `output`:
what checks look at by default, `env`: settings such as `ACF_REVIEW_INTERVAL`), `cases.jsonl` and `rubric.md`
(what a good answer is, for the judge).

## Cases

One JSON object per line:

```json
{"id": "about-you", "messages": ["Hi! I'm Priya, …"], "files": {"notes/x.txt": "…"},
 "checks": [{"type": "regex", "value": "## About you[\\s\\S]*Priya", "on": "file:memory.md"}],
 "judge": true, "requiresModel": true, "note": "shown to the judge"}
```

- `messages`: user turns, in order, in one chat. `files`: workspace files written before the chat.
- `on` (per check): `reply`, `replies`, `error`, `title`, `changed` (files created or changed), `tools` (every tool
  call as JSON, one per line), `transcript` (each turn's tool results, then its reply: for a judge that must check
  the reply against what a tool returned), or `file:<path>`. Default: the suite's `output`.
- Checks: `not_empty`, `exists`, `max_words`, `min_words`, `max_chars`, `equals`, `contains`, `contains_all`,
  `contains_any`, `not_contains`, `not_contains_any`, `regex`, `not_regex`. An unknown type or a value of the wrong
  type is an error, never a pass (`tests/test_evals.py`).
- `judge: true`: with `--judge` (and a real model) the judge grades the output against `rubric.md` too;
  `judgeOn` names the output it reads (default: the suite's `output`).
- `requiresModel`: skipped with the fake model. `offlineOnly`: drives the fake model's scripted rules (proves the
  plumbing), skipped with a real one.

## Rules

1. A change to a prompt (`agent/prompt.py`, `review.py`, `titles.py`, a built-in skill) runs `make evals-real`
   before and after; put both tables in the PR.
2. A bad AI answer reported by a user gets a failing case first, then the fix.
3. Cases hold invented data only: no real names, addresses, emails or keys.
4. Never lower a threshold or delete a case to make a run pass.
