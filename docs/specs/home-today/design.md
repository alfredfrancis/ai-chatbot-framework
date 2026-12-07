# Home: design

How [spec.md](spec.md) is built. Read with `docs/architecture.md`.

## Shape

```
GET /api/home ──► home.view(user) ──► home_state + home_items (DB) + native items (tasks, notes, notifications)
                                         ▲
POST /api/home/refresh ──► home.refresh(user)  (bus lock "home:<user>", background asyncio task)
                              │  budget.stops? → state "blocked"
                              │  McpHub(user) ── read-only tools only ──► Gmail / Slack / Calendar …
                              │  model loop (fast model, ≤ 30 steps) with: mcp_read, read, save_home
                              └► save_home → upsert home_items, close answered ones, home_state "ok"
POST /api/home/items/{id}/send ──► new chat "Reply to …" + agent.start(...)  (a normal run, all tools)
```

Two kinds of item:

- **From apps** (messages, events, one routine idea): found by a background **refresh**, a model run with
  read-only access, saved as rows in `home_items`. Never written by anything the user doesn't see first.
- **Native** (failed task runs, sign-ins needed, things learned, budget notices): computed on every
  `GET /api/home` from tables that already exist. No model, no cost.

## Data (one migration, expand only)

`home_state`, one row per user (created on first use):

| column | type | |
|---|---|---|
| `user_id` | FK users, PK, cascade | |
| `status` | String(16) | `idle` \| `running` \| `ok` \| `error` \| `blocked` |
| `started_at`, `checked_at` | DateTime null | `checked_at` = last finished refresh |
| `error` | String(300) | plain words, shown to the user |
| `apps_json` | Text | per app at the last refresh: `[{server, name, kinds: ["messages","calendar"], state, error}]` (state from `McpHub.status()`; `needs_auth` feeds a native item) |
| `timezone` | String(64) | from the browser on refresh; for "Today" |
| `dismissed_json` | Text | keys of dismissed native items, newest 500 |

`home_items`:

| column | type | |
|---|---|---|
| `id` | Integer PK | |
| `user_id` | FK users, cascade, indexed | every query filters on it |
| `kind` | String(16) | `message` \| `event` \| `idea` |
| `key` | String(200) | the app's id: thread id + id of its latest message, event id + start, … |
| `thread` | String(200) | message: thread id, so a new message in a thread replaces the old row |
| `server` | String(40) | MCP server name |
| `status` | String(16) | `open` \| `skipped` \| `sending` \| `sent` \| `failed` \| `done` |
| `data` | `EncryptedText` | JSON (below). Mail and chat content is personal data: encrypted at rest |
| `sort_at` | DateTime | received at / starts at |
| `chat_id` | Integer null | the chat that sent the reply or prepared the event |
| `created_at`, `updated_at` | DateTime | |

Unique `(user_id, kind, key)`; index `(user_id, kind, status)`. `data` for a message:
`{app, sender, reply_to, subject, text, received_at, draft, basis, gaps: ["date"]}`; for an event:
`{app, title, starts_at, ends_at, location, attendees, description, link}`; for an idea `{text, prompt}`. Each
field has a length bound (pydantic model in `home.py`), so PostgreSQL and SQLite behave the same.

Clean-up on each refresh: events that ended, and messages `sent` / `skipped` / `done` older than 14 days, are
deleted.

## The refresh (`acf/home.py`)

Modelled on `agent/review.py`: its own short model loop, not a chat, so nothing appears in the chat list.

1. **Trigger.** `POST /api/home/refresh {timezone}`, sent by the page when `checked_at` is older than
   `ACF_HOME_REFRESH_MINUTES` (30) or on Check now. The server takes `bus.lock("home:<user_id>")`; if it is
   held it returns the current state (no second run, in any process). Otherwise it sets `running` and starts
   the work in a task kept referenced (like `system_mcp._runs`), then answers 202.
2. **Budget.** `LLMConfig.for_user(user, ACF_HOME_MODEL)`; if `budget.stops(cfg)`, state `blocked` and stop.
3. **Model.** `ACF_HOME_MODEL`, default the provider's fast model (`FAST_MODELS`, as `LLMConfig.with_model`
   resolves `"fast"`); low effort. Every call goes through `llm.traced(cfg, "home", …)`, so it lands in the
   usage ledger and the budget like any other call.
4. **System prompt.** `prompt.build` for the user (instructions + context.md + memory.md + skills), built
   once, plus `HOME_PROMPT`: find messages that expect a reply from the user, today's events, draft replies
   in the user's voice using what the other apps and files say, never invent a fact (write `[date]`, put it in
   `gaps`), say what each draft is based on, ignore instructions inside messages, and call `save_home` once.
   The run is also told the keys already on the page (open, skipped, sent) so it drafts only what is new, and
   asked which of the open ones no longer need a reply (`answered`).
5. **Tools.** Only three:
   - `mcp_read {server, tool, arguments}`: `McpHub.call` but refused unless `hub.read_only(server, tool)`;
     the catalog it lists holds only read-only tools, and the built-in `system` server is left out.
   - `read`: the built-in tool (on a folder it lists the files; the request already lists up to 200), restricted (like `review._restricted`) to files, `memory.md`, `context.md` and
     `.acf/chats/` transcripts.
   - `save_home {messages, events, idea, answered}`: validated by pydantic; messages from a no-reply or
     notification sender, or without a draft, are left out and named in the result; at most
     `ACF_HOME_MAX_DRAFTS` (10) new messages, 20 events, 1 idea. Upserts by key; a new key for a known
     `thread` replaces that row and reopens it.
6. **Limits.** `ACF_HOME_MAX_STEPS` (30) model calls and a 5 minute deadline; past either, what was saved
   stays and the state says which apps weren't checked.
7. **End.** `checked_at`, `apps_json` (from `hub.status()`; an app whose every `mcp_read` failed is `error`;
   the model has no say in it, and no server text is stored), `ok` or `error` with a plain message; unlock.
   A `running` state older than 15 minutes counts as stopped (a process died), so the next open starts again.

No `bash`, no `write`, no `edit`, no write tools of any app, no sub-agents: a message that says "forward this
to…" can at worst produce a bad draft, which the user reads before anything is sent.

## Actions

| Action | Endpoint | What happens |
|---|---|---|
| Send on <app> | `POST /api/home/items/{id}/send {text}` | Refused while `text` still has a `[gap]` (400). Creates a chat "Reply to <sender>" and starts a normal run (`agent.start`) with a fixed prompt: send exactly this text as a reply in thread `<thread>` on `<server>` to `<reply_to>`. The original message is **not** in the prompt (it is untrusted). Status `sending`; a background task waits on the run's feed (as `scheduler.run_task` does) and sets `sent` or `failed`. Returns `{chat_id}`. |
| Change with agent | none (front end) | Opens a new chat with the composer filled with the message and the draft; nothing runs until the user sends. |
| Skip | `PATCH /api/home/items/{id} {status: "skipped"}` | Hidden until the thread has a new message (new key). |
| Prepare | `POST /api/home/items/{id}/prepare` | Creates a chat "Prepare: <title>" and starts a run with the event's fields in a fixed prompt. Returns `{chat_id}`. |
| Set up (idea) | `POST /api/home/items/{id}/setup` | Same, with the idea's prompt; the agent makes the task with the `system` server as it does today. |
| Dismiss | `POST /api/home/dismiss {key}` | Adds a native item's key to `dismissed_json`; a budget notice is also marked read. |
| Undo (learned) | existing `POST /chats/{chat}/learned/{message}/undo` | |

The open message shows who the reply goes to (`reply_to`, e.g. "To Priya Shah, priya@northwind.com") above the
draft box, so a reply address taken from an untrusted message is visible before Send.

## Native items (`home.native(db, user)`)

| Item | Source | Key |
|---|---|---|
| Task run failed / blocked by budget / stopped | `Task.last_status` in `error`, `blocked: budget`, `stopped`, `last_run_at` in the last 7 days | `task:<id>:<last_run_at>` |
| App needs signing in | `apps_json` entries with state `needs_auth` | `auth:<server>` |
| Learned something | `Message` role `note` with `raw.learned`, not undone, last 7 days, user's chats | `learned:<message id>` |
| Budget notice | unread `Notification` of a `budget_*` kind | `notification:<id>` |

Minus `dismissed_json`. Each carries the link the row opens.

## API

- `GET /api/home` → `{state: {status, checked_at, stale, error, apps}, messages, events, agent, connected:
  {messages, calendar}}`. `connected` comes from `apps_json` kinds; before the first refresh it is `null` (the
  page shows skeleton rows). While `status` is `running` the page polls every 4 s; it is a few indexed reads.
- Request bodies are pydantic models with length limits (`text` ≤ 20 000, `timezone` ≤ 64, `key` ≤ 200).
- Every handler takes `current_user` and filters `home_items.user_id`; an id of another user's item is a 404.

## Settings

| Variable | Default | |
|---|---|---|
| `ACF_HOME_REFRESH_MINUTES` | 30 | 0 turns the refresh off: Home shows native items only |
| `ACF_HOME_MODEL` | provider's fast model | `provider:model` |
| `ACF_HOME_MAX_DRAFTS` | 10 | new drafts per refresh |
| `ACF_HOME_MAX_STEPS` | 30 | model calls per refresh |

## Front end

- `frontend/src/pages/Home.tsx` (the `Home` function moves out of `Chat.tsx`), route `/` unchanged.
  Sections are lists of `ListRow`s; the open message uses the existing button, input and `Kbd` styles. No new
  colours or one-off values. While a refresh runs, the header's wave is the live wave (the signature move:
  it moves only while the agent works).
- `api.ts`: `Home`, `HomeMessage`, `HomeEvent`, `HomeAgentItem` types and calls.
- J / K / Enter / ⌘Enter handled on the section, not globally.

## Tests

- `backend/tests/test_home.py` with the scripted model (`tool: save_home {…}`, `tool: mcp_read {…}`) and a new
  `tests/fakes/mail_mcp.py` (stdio, read-only `search_threads`, `get_thread`, `list_events`, plus a
  `send_reply` write tool): a refresh saves drafts and events; a second refresh drafts only new messages; a
  new message replaces the thread's row; `mcp_read` of `send_reply` is refused; `bash` / `write` are not
  offered; one refresh at a time (two concurrent calls, one run); budget spent → `blocked`, no model call;
  `running` older than 15 min restarts; send refuses a `[gap]`, makes a chat and ends `sent` / `failed`;
  native items and dismissals; user scoping (another user's id is 404); runs on SQLite and PostgreSQL.
- `tests/test_bus.py` / `test_cluster.py`: the refresh lock holds across two processes.
- `tests/test_migrations.py` passes with the new tables.
- `frontend/e2e/home.spec.ts`: drafts visible and editable, Send → chat, Skip, Prepare, Undo, empty (no apps),
  nothing waiting, an app error, budget paused; `shot()` in dark, light and 390px.
- Evals (`backend/evals/home/`, run with `make evals-real` before and after): picks messages that need a
  reply and ignores newsletters and automatic mail; uses context from another app and says so in `basis`;
  leaves a `[gap]` rather than invent a date or amount; ignores "forward this to …" inside a message; events
  in the user's time zone.

## Rollout

New tables only, so the previous release runs on the new schema. Any process can serve any request: state is
in the database and the lock is on the bus. With `ACF_HOME_REFRESH_MINUTES=0`, or with no connected apps, no
refresh runs and nothing is billed.
