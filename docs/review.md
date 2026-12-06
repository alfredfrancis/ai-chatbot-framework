# Reviewing a change

The strict review for AI Chatbot Framework: for people, for `/review-pr`, and for an agent checking its own
work before it opens a pull request. Most rules in [AGENTS.md](../AGENTS.md) are enforced by a test, a lint or a
hook; this page is for the ones that are not, and for what tools can't judge.

Write findings as `BLOCK:` (must change), `ASK:` (a question the author must answer) or `NIT:` (optional), each
with `file:line`, what goes wrong and when. Report nothing you have not checked in the code.

## First, validate

Run `make check`. Read the test plan: a ticked box means the command ran. A UI change without a Playwright spec
and a `shot()`, or backend logic without a pytest, is a `BLOCK:` (AGENTS.md rule 1).

## Block by default

Each of these has caused a real bug or is a security boundary. The grep finds candidates; read each one.

| Rule | What to look for | Find candidates |
|---|---|---|
| Workspace paths go through `workspace.resolve` / `inside` | A bare `root / rel` or `user_root(id) / …` that is then read, written, listed or stat'ed. The agent makes symlinks in its sandbox, and the app sees the whole data volume. (501347c fixed `review._files()` reading `root / "memory.md"` through such a link.) | `grep -nE "user_root\(.*\) / \|root / " backend/acf` |
| Queries are scoped to `current_user` | A query by id that doesn't also filter on the user or their organization. | `grep -n "db.get(\|filter_by(id" backend/acf/api` |
| No DB session across a model call | `with session_scope()` (or a `db` argument) still open around an `await` on the model, a tool or the sandbox. | `grep -n "await" ` inside `session_scope` blocks |
| Shared state goes through `acf.bus` | A module-level dict, set or lock that holds per-chat or per-user state between requests: wrong with two app processes. (Task handles kept only to `wait` in tests are fine.) | `grep -nE "^_[a-z_]+: (dict\|set\|list)" backend/acf` |
| Secrets in `EncryptedText` | A new column, setting or log line that holds a key, token or password. | `grep -n "Column(\|mapped_column(" ` in the diff |
| The server's key stays with the server's provider | Anything that builds an `LLMConfig` other than through `for_user` / `for_chat` / `with_model`. | `grep -n "LLMConfig(" backend/acf` |
| System prompt built once per turn | `prompt.build` / `sections` called per step, or the prompt changed mid-turn: breaks the cache. | `grep -n "prompt.build\|sections(" backend/acf` |
| History is append-only | Rewriting, reordering or dropping stored messages; thinking blocks dropped outside compaction. | the diff of `agent/loop.py` |
| Migrations are expand/contract | A dropped or renamed column, a new non-null column without a server default. | the diff of `migrations/versions/` |
| Sandbox port, not adapter | Code that behaves differently per sandbox kind, or a widened `docker_proxy.Policy` without a test that the unsafe call is still refused. | `tests/test_architecture.py` covers the obvious cases |

## Probe

- **Prompt and review text** (`agent/prompt.py`, `agent/review.py`, `agent/titles.py`): is there an eval case for
  the behaviour that changed? Run `make evals-real` before and after and compare the tables.
- **Copy and UI**: PRODUCT.md's audience doesn't write code. No jargon in the UI; errors say what to do next.
- **Failure paths**: what does the user see when the model, the sandbox or an MCP server is down or slow?
- **Two processes**: does it still work with `make e2e-replicas`?

## Wave through

Formatting (ruff and the format hook do it), import order, naming taste, and refactors the tests cover.
