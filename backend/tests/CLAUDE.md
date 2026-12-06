# Backend test notes for agents

- **No real model calls.** The scripted model is `fakes/fake_llm.py`: its docstring lists every rule (`run:`,
  `read:`, `edit:`, `tool: <name> <json>`, `learn:` for the review, `show system`, …). Add a rule there rather
  than mocking LangChain. Real-model behaviour belongs in `backend/evals/`, not here.
- **Chat traffic is ACP.** Use `send(client, chat_id, text)` / `prompt(acp, chat_id, text)` from conftest; the
  returned `Turn` has `.final`, `.texts`, `.results`.
- **Settings**: conftest drops every `ACF_*` variable and sets its own; change one with `monkeypatch.setenv` +
  `config.reload_settings()`. Read `config.settings`, never `from acf.config import settings`
  (`test_architecture.py` fails on it).
- **Docker tests refuse root** (sandboxes never run as root). In a root container run them as a normal user:
  `scripts/agent/as-user.sh make test`. Without a daemon they skip; the session-start hook starts `dockerd`.
- **Both databases**: `ACF_TEST_DB_URL=postgresql://… make test`. PostgreSQL enforces column lengths.
- **Architecture rules** live in `test_architecture.py` (AST) and ruff TID251 (`pyproject.toml`). Each rule has a
  case proving it catches a violation; keep it that way when adding one.
