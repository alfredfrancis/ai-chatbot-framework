# AGENTS.md

Guide for coding agents (and humans) working on AI Chatbot Framework. Read this before changing code.

## What it is

A lean, self-hosted agent for non-technical people. Each user gets a chat with an LLM (via LangChain),
one private Docker sandbox with a persistent `/workspace`, plain-file memory (`context.md`, `memory.md`),
skills (`skills/<name>/SKILL.md`), MCP connections (stdio in the sandbox, HTTP with OAuth) and
recurring tasks. Design of the agent loop: [docs/architecture.md](docs/architecture.md).

## Layout

```
backend/acf/
  main.py            FastAPI app; serves /api and the built web app
  config.py          ACF_* settings — always read as `config.settings` (tests reload it)
  db.py              SQLAlchemy models + session helpers (PostgreSQL in Docker, SQLite by default); migrate()
  migrations/        Alembic migrations, run at startup; `make migration m="…"` writes one from model changes
  auth.py            email/password (scrypt), cookie sessions, roles (member < admin < owner), require_role
  admin.py           managing people: roles, the last-owner rule, deactivation, resets, deletion, the admin log
  invites.py         invite links (hashed, single use, rate limited through the bus); sign-up domains live in auth.py
  mailer.py          optional SMTP (ACF_SMTP_*), sent in a worker thread, best-effort
  llm.py             LangChain init_chat_model, friendly errors, token estimate; `traced` wraps every model call
  usage.py           spending ledger: one usage_events row per model call (from `traced`); month spend
  budget.py          monthly budgets: org default, per-user override, company cap; `check`/`stops` gate new billed work
  prices.py          model prices (admin overrides in model_prices, defaults next to the models list), cost in micro-dollars
  agent/loop.py      Run: steering, stop, parallel tools, compaction, events, history repair
  agent/tools.py     read / write / edit / bash + output truncation
  agent/subagents.py the `agent` tool: sub-agents with a fresh context and their own model, run in parallel
  agent/prompt.py    system prompt (built once per turn): instructions + context.md + skills + apps + project + memory.md
  agent/review.py    background review every N user messages: updates memory.md and skills
  agent/transcripts.py  past chats as .acf/chats/<id>.md for the agent to grep
  bus.py             run state shared by app processes: chat leases, inbox, run feeds, signals, locks (memory or Redis)
  scan.py            prompt-injection check for memory.md, skills and skill uploads
  acp.py             Agent Client Protocol over WebSocket (/api/acp): the chat interface for web + external apps
  acp_bridge.py      stdio <-> ACP WebSocket bridge for editor-style clients
  apps.py            personal apps: apps/<id>/app.json + app.oui (OpenUI Lang) + one action API
  artifacts.py       a chat's artifacts: files attached to it and files the agent made in it
  skills.py          skill discovery, upload (zip / SKILL.md), built-in skills (builtin_skills/), archiving
  workspace.py       per-user folder, path safety
  sandbox.py         Sandbox port + adapters: DockerSandbox (one container per user), LocalSandbox (dev only)
  docker_proxy.py    the only holder of the Docker socket in production; allows sandbox operations only
  secrets_box.py     encryption at rest for secret DB columns (db.EncryptedText, ACF_SECRET_KEY)
  netguard.py        outbound HTTP to user-chosen URLs (MCP, OAuth, model address): public addresses only, pinned
  mcp_client.py      config parsing, McpHub (one asyncio task per server connection), mcp_call + .acf/mcp/ files
  oauth.py           OAuth client for remote MCP servers
  projects.py        projects: instructions + an optional workspace folder; chats and tasks belong to one via project_id
  scheduler.py       tasks: repeating (cron) or one-off (run_at)
  system_mcp.py      built-in `system` MCP server: app features for the agent (tasks)
  api/routes.py      every HTTP endpoint
backend/tests/       pytest; fakes/ = scripted model server + stdio MCP + OAuth MCP + SMTP servers
frontend/src/        React + Vite; pages/ per screen; openui/ = the component library personal apps and chat views are written in; styles.css (components) + tokens.css (generated)
design/              tokens.json (source of truth), README.md (brand book), components.css
PRODUCT.md           who it's for, purpose, principles, accessibility bar (read before UI or copy work)
DESIGN.md            generated: tokens.json as DESIGN.md frontmatter + design/README.md (for design tools)
frontend/e2e/        Playwright specs (import from ./fixtures: console + axe checks); they write docs/screenshots/e2e/*.png
backend/evals/       evals: the real prompts and code path against a model (README.md); results/ is git-ignored
docs/specs/          one spec per feature (_template.md); docs/review.md is the strict review checklist
scripts/agent/       coding-agent hooks (session start, guard, format) and as-user.sh (run as non-root)
sandbox/Dockerfile   the sandbox image
deploy/              Caddyfile, host hardening guide (gVisor, userns-remap), sandbox egress firewall
```

## Commands

```
make setup        # venv + npm install
make dev          # API :8000 + web :5173 (ACF_SANDBOX=local if no Docker)
make test         # backend tests (Docker tests auto-skip without a daemon)
make e2e          # build web app + Playwright (local sandbox)
make e2e-docker   # same with real Docker sandboxes
make e2e-replicas # same with two app processes behind a round-robin proxy (CI runs Docker + two, after merge)
make lint         # ruff + tsc
make check        # before you push: lint, design rules, guard self-test, generated files, build, test-fast
make evals        # evals offline (fake model); make evals-real uses ACF_LLM_* and the LLM judge
scripts/agent/as-user.sh make test   # as root (cloud sessions): Docker tests need a non-root user
```

## Rules

1. **Every feature is tested end to end, including the UI.** User-visible changes need a Playwright spec
   in `frontend/e2e/` driving the real UI against the real backend, plus a `shot()` at the key moment.
   Backend logic also gets a pytest. Never weaken or skip a test to make it pass.
2. **No real model or network calls in tests.** Extend `backend/tests/fakes/fake_llm.py` (rules like
   `run: …`, `read: a b`, `edit: p | old | new`, `tool: <name> <json>`, `show system`, `show messages`).
3. **Keep the harness lean.** Prefer a file + the four tools (and `agent` for sub-agents) over a new tool. A new built-in tool needs a
   strong reason; MCP and skills are the extension points. No custom UI editors for context files — the
   agent edits files; the UI browses them.
4. **Model access goes through LangChain** (`acf.llm.make_model`). Don't import provider SDKs elsewhere.
   History is append-only: store `message_to_dict(ai)` and replay it verbatim.
5. **Isolation is a feature.** Anything the agent executes goes through `Sandbox` (`exec`, or `process()` for
   long-lived processes); never branch on the adapter's kind, and every adapter passes
   `tests/test_sandbox_contract.py`. User/model paths go through `workspace.resolve`. Every query is scoped to `current_user`.
6. **MCP connections live in their own task** (`_Connection._run`); never enter SDK contexts in one task
   and exit them in another.
7. **Design** follows the "AI Chatbot Framework" design system (Claude Design). Its tokens are committed as
   `design/tokens.json` — the single source; `npm run tokens` (also run by `build`/`dev`) generates
   `frontend/src/tokens.css` and the root `DESIGN.md`, which must never be edited by hand (CI checks both).
   `design/README.md` is the brand book (in DESIGN.md's section order) and `design/components.css` the
   reference component styles. `PRODUCT.md` says who it is for and the accessibility bar (WCAG 2.2 AA).
   Dark first, light via the OS; the logo green (`brand-signal`) is for the mark only, `accent` for the one
   primary action, focus and live state. Text ≥ 16px (caption 13px floor), controls 40px (44px on touch). No new colours or one-off values in
   components; inline 1.75px stroke SVG icons in `components/icons.tsx`. Light + dark + 390px wide must
   all work; real buttons/labels (tests select by role and label). Keyboard: ⌘K menu, `C`, `G`+letter.
8. **Style**: Python 3.12, ruff (line length 120), type hints on public functions; TypeScript strict.
9. **AI behaviour is measured.** A change to what the model is told (prompts, the review, titles, built-in
   skills) runs `make evals-real` before and after; a bad answer gets a failing eval case first, then the fix.
   Never lower a threshold or a check to make a run pass.

## Definition of done

CI on a pull request runs only the backend tests and the web checks (`ci.yml`); the end-to-end suite (`e2e.yml`) and
the images and Kubernetes jobs (`deploy.yml`, also on PRs that touch deploy paths) run after merge to master. So run
the e2e suite yourself before you push: `make check` passes; `make test` (with Docker, as a non-root user) and `make e2e` pass, `make e2e-docker` for
sandbox/MCP changes; evals for AI changes. The PR follows `.github/pull_request_template.md`: tick only commands
you ran, and attach the evidence (screenshots for UI, eval tables for AI). Self-review against `docs/review.md`.

## Guardrails for agents

`.claude/settings.json` wires hooks from `scripts/agent/`: at session start (cloud only) it installs missing
dependencies and fetches release tags, and starts no services (`as-user.sh` starts `dockerd` when a run needs it);
before a tool call it refuses hand edits to generated files and released migrations, `--no-verify` and force-push
(the refusal names the right command); after an edit it formats the Python file. Rules ruff can't express are AST tests in `backend/tests/test_architecture.py`; ruff
TID251 bans provider SDKs outside `llm.py` and processes outside `sandbox.py`.

## Workflow

1. Read the relevant modules and tests; for a feature, write `docs/specs/<slug>/spec.md`. 2. Write the failing
test(s) (and eval cases for AI behaviour). 3. Implement. 4. `make check`, then `make test e2e` (and
`make e2e-docker` for sandbox/MCP changes). 5. Update README/docs when behaviour or config changes.

## Gotchas

- Docker deployments need `ACF_SANDBOX_HOST_DATA_DIR` (bind mounts use host paths).
- Sandboxes never run as root: Docker tests must run as a non-root user. A change to how DockerSandbox
  calls Docker must also pass `docker_proxy.Policy` (tests/test_docker_proxy.py); never widen the
  proxy to get a feature working without a test that the unsafe variant is still refused.
- The server's model key only goes to the server's own provider and address (`LLMConfig.for_user`).
- Columns holding secrets use `EncryptedText`; never put secrets in other columns.
- The app's own requests to a URL a user chose (remote MCP, OAuth endpoints, a user's model address) go through
  `acf.netguard` (`netguard.client()` / `netguard.transport(httpx2)`, or `check_url` when a library connects); a
  user's URL must never reach a private address from the app process (`tests/test_netguard.py`). Never show a
  remote server's response body to the user.
- The agent can make symlinks in its sandbox and the app sees the whole data volume: every workspace path the
  app reads or writes on its own (memory, skills, the review) goes through `workspace.resolve` / `workspace.inside`,
  never a bare `root / rel` (`tests/test_workspace_links.py`).
- A model change needs a migration (`make migration m="…"`, then read and fix what it wrote);
  `tests/test_migrations.py` fails when models and migrations disagree. Never edit a released migration.
  Migrations are expand/contract: the previous release must keep working on the new schema (rolling
  deploys), so new columns are nullable or have a server default, and drops wait a release.
- Keep DB sessions short; never hold one across an `await` on the model. PostgreSQL enforces column
  lengths (SQLite doesn't): bound user input in the API models and run tests on both
  (`ACF_TEST_DB_URL=postgresql://… make test`; CI runs both).
- Build the system prompt once per turn (`Run._turn`); never rebuild it per step — that breaks the cache.
- Thinking blocks are bound to their prefix: only compaction may drop them, and only for messages
  before the cut.
- The app scales out: any process serves any request. State that outlives a request lives in the database
  or goes through `acf.bus` (leases, inbox, feeds, signals, locks) — never in a module-level dict or a
  process-local lock. Bus/multi-process changes need `tests/test_bus.py` / `tests/test_cluster.py` (real
  processes + Redis; they skip without `redis-server` or `ACF_TEST_REDIS_URL`).
- Kubernetes tests (`-m kubernetes`) run when `ACF_TEST_K8S_NAMESPACE` names a namespace for them to create
  (and delete) on the cluster `kubectl` reaches; the data volume is a hostPath PV on the test data dir, so
  the cluster must run on the same machine (k3s locally). They skip otherwise.
- All chat traffic is ACP (`acp.py`, `frontend/src/acp.ts`); there are no chat REST/SSE endpoints. Backend
  tests drive it in-process with `tests/acp_client.py` (`send()` / `prompt()` in conftest).
- Personal apps and ` ```openui ` blocks in chat replies are OpenUI Lang rendered by `frontend/src/openui/library.tsx`
  (+ `charts.tsx`). Changing it regenerates `backend/acf/builtin_skills/openui/reference.md` (`npm run build`); commit both.
  Install with `OPENUI_TELEMETRY_DISABLED=1` (`@openuidev/lang-core` pings PostHog on install otherwise).
- The E2E Playwright version is pinned to the preinstalled browser build (1.63.0).
