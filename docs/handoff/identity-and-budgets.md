# Handoff: identity, tenancy and budgets

This is the state of PR #263 (branch `claude/admiring-bardeen-c18133`) on 2026-12-04, written so the work can
be resumed elsewhere. Delete this folder before the PR merges.

## Goal and decisions

The goal is to sell ACF to small and medium companies of 100 to 500 people. They need an admin login, a
budget per person, and a way to raise a budget. These decisions were made with the product owner:

- **Tenancy.** Each company runs its own install. The data carries an organization id: `organizations` has
  one row, id 1, with `timezone` and a `settings` JSON column.
- **Sign-in.** People join by invite, by sign-up limited to the company's email domains, or by OIDC SSO.
- **Budgets.** A budget is an amount of money per month, in integer micro-dollars. A month runs from the 1st
  to the 1st in the company's timezone.
- **At 100% of a budget.** New work is blocked and the person is offered "Ask for more". A reply already in
  progress finishes. B2's fixes bound this; see below.

The plan has seven steps. I1, B1, I2 and B2 are on the PR. I3, B3 and B4 are not started.

| Step | What | State |
|---|---|---|
| I1 | Roles (member < admin < owner), the /admin People page, deactivation, the admin log | Done, audited, fixed |
| B1 | Spending ledger (`usage_events`, one row per model call) and model prices | Done, audited, fixed |
| I2 | Invite links, sign-up limited to company domains, optional SMTP | Done; **audit findings open** |
| B2 | Budgets (company default, per-person override, company cap), enforcement, the 80% warning | Done; **audit findings open** |
| I3 | OIDC SSO, accounts created on first sign-in, optional SSO-only mode (owners keep passwords) | Not started |
| B3 | Requests for more budget, an approval queue, auto-approve, in-app notifications | Not started |
| B4 | Usage views (by person and model, a 6-month trend, CSV), the user's own spend, admin price editing | Not started |

## Commits on the PR

| Commit | What it does |
|---|---|
| d8e0086 | I1 |
| 0c70460, 91c4bf7 | B1, and the fixes from its audit |
| 556df16 | Joins the ledger to the organization and its timezone |
| 022b2d3 | I1 audit fixes (see below) |
| 92f44f4 | I2 |
| 04f8a2a | Trusts `X-Forwarded-For` behind Caddy and the Helm ingress; `ACF_SMTP_PASSWORD` becomes a chart secret |
| 48fa681 | B2 |
| 108c3f6 | Stops tracking a `.venv` symlink that 48fa681 committed by mistake |

The migrations are `0007` (organizations, roles, admin log), `0008` (ledger), `0009` (invites) and
`0010` (`users.budget_micros`). The next free number is `0011`.

What the I1 audit fixes in 022b2d3 changed:

- **Admin changes run off the event loop.** Every admin change goes through `admin.change()` in a worker
  thread. `admin.lock()` is an `UPDATE` of the organization row, with a 5 s `lock_timeout` on PostgreSQL.
  Before this, PostgreSQL could deadlock the whole process.
- **The first sign-up decides the owner under the lock.**
- **A password reset or change ends access.** It revokes the ACP token and closes open connections.
- **Deleting an account removes its files reliably.** The folder is moved aside first, read-only folders are
  handled, and failures are logged.
- **Runs check the account is still active before each step.**

## Verification state

- **48fa681** passed all CI checks: backend on SQLite and PostgreSQL, e2e, images and kubernetes. Locally,
  as non-root with Docker:
  - SQLite: 505 passed, 77 skipped
  - PostgreSQL 16: 509 passed, 73 skipped
- **108c3f6** has **e2e red**. `e2e/artifacts.spec.ts:4` failed twice, then retried. The message with an
  attached file never starts a run, so `lastAssistant` never shows "Echo: Summarise this". The commit only
  changes `.gitignore` and removes the `.venv` link, and the same test passed on 48fa681. The job was re-run
  once on 2026-12-04.
  - If it fails again, look for a race between the attachment flow and B2's composer changes:
    `BudgetNote` above the message box, and the `/budget/me` refresh.
  - `chat.spec.ts:84` (stop while streaming) was flaky in the same run.

## Pending work, in order

### 1. Get e2e green on the PR head

See the verification state above.

### 2. Fix the I2 audit findings

Partial, untested work is in `docs/handoff/i2-audit-fixes-wip.patch`. It applies on 108c3f6:

```bash
git apply docs/handoff/i2-audit-fixes-wip.patch
```

The patch touches `admin.py`, `auth.py`, `bus.py`, `db.py`, `invites.py` and their tests, and adds migration
`0011_signup_confirmations.py`. Its builder stopped while starting on `admin.py`: revoking invites when the
inviter loses access, per-domain changes, and `allow_signup` in the sign-in settings. Nothing in it has been
run. Read it before trusting it.

The findings:

1. **HIGH: domain sign-up doesn't prove the person owns the address.**
   - Anyone can sign up as `ceo@acme.com`. That squats the address, so the real person's invite then gets a
     409, and the impostor spends on the company's key.
   - Fix: in domain mode, `POST /auth/signup` emails a single-use confirmation link, with the same token
     pattern as invites: a SHA-256 hash stored, the token after `#`, sent by POST, a 24 h expiry and rate
     limited.
   - The account is created only on confirmation. Store the password hash with the pending sign-up.
   - Domain mode needs SMTP. `PUT /admin/signin` refuses domains while `mailer.configured()` is false, and
     `signup_mode` treats domains without email as closed.
   - Update the Sign-in page copy, the README "Joining" section and `docs/features.md`. Add a Playwright test
     using `tests/fakes/fake_smtp.py`.
2. **MEDIUM: invites outlive their inviter's access.**
   - In `accept()`, refuse with 410 if the inviter is gone, deactivated, or no longer ranked to grant the
     role: owner for an admin invite, admin or higher for a member invite.
   - Also revoke a person's pending invites when they are deactivated, deleted or demoted below admin, and
     log it.
3. **MEDIUM: `LocalBus.hits` costs O(n) per call above 10k keys.**
   - `attempt()` records a per-token hit before the per-address check, so random tokens grow the dict and
     stall the event loop.
   - Fix: check the address limit first; count tokens only when they match an invite row. Sweep expired
     windows at most once a second, and cap the dict.
4. **MEDIUM: the per-address limit blocks valid links.**
   - A 410 counts as a failure, and once an address is over the limit, valid links are refused too. A whole
     office behind one NAT can be locked out.
   - Fix: count only 404s, and never refuse a token that matches a pending invite.
   - Helm: document that `trustedProxies: "*"` is only right when the ingress replaces `X-Forwarded-For`
     (Caddy, ingress-nginx's default). AWS ALB and GCE append to it instead. Make the chart's
     `FORWARDED_ALLOW_IPS` refusal message point to `trustedProxies`.
5. **LOW: revoking races accepting.**
   - `revoke()` and `create()`'s replace loop read, then update without a condition.
   - Fix: use a conditional `UPDATE … WHERE accepted_at IS NULL AND revoked_at IS NULL` and answer 409 when
     no row changes. When `accept()`'s claim fails, re-read the row and give the right reason.
6. **LOW: duplicate invites and a 500.**
   - `create()` takes no lock, so two pending invites can exist for one address. Fix: call `admin.lock()`.
   - An invite accepted at the same time as a sign-up for the same address raises `IntegrityError`. Return
     409, not 500.
7. **LOW: the Sign-in page.**
   - Removing the last domain silently opens sign-up to anyone when `ACF_ALLOW_SIGNUP` is true. Ask for
     confirmation first.
   - Adding or removing a domain sends the page's whole list, so two admins overwrite each other. Change one
     domain per request.
8. **LOW: input checks.**
   - `normal_email` accepts `, < > " ( ) ;` and NUL. `a@x.com,b` becomes two recipients, and NUL causes a
     PostgreSQL 500.
   - `Invite.tsx` shows a blank page on a malformed `%` in the link. Wrap `decodeURIComponent` in try/catch.

### 3. Fix the B2 audit findings

No code exists for these yet.

1. **MEDIUM: a company cap with no per-person default is stored but never enforced.**
   - `Policy.on` is `default_micros is not None`.
   - Fix: budgets are on when the default or the cap is set; `allowance=None` means no personal limit.
   - Fix the "Budgets are off." save message and the admin-log text.
2. **MEDIUM: overspending has no upper bound.**
   - The budget is checked once per turn. After that come up to 40 steps, compaction, and up to 8
     sub-agents of 40 steps each. A steering message restarts the model call even when the person is
     blocked, and parallel chats that start at 99% all run.
   - Rough cost: $100 to $300 over budget per chat on an expensive model.
   - Fix: re-check before every model step in `Run._turn`, together with `_still_active`, and before every
     sub-agent step.
   - Once the person is blocked, the call already running finishes, then the turn stops with a saved note.
     Steering while blocked is saved but gets no model call. Update the docs to say exactly this.
3. **LOW, but needed for fix 2: `check()` makes 9 queries, and the cap sums the whole company month every
   time.**
   - Fix: read the organization row once.
   - Add a rollup table `spend_months (org_id, user_id, month 'YYYY-MM' in the org's timezone,
     cost_micros)`, unique on (user_id, month) and indexed on (org_id, month). Upsert it with
     `ON CONFLICT DO UPDATE` in the same transaction as each billed ledger row, and backfill the current
     month in the migration.
   - Decide how a rolling deploy behaves while the old release doesn't write the rollup.
   - Run budget checks off the event loop.
4. **LOW: admins can change the company policy that binds owners.** Proposal, pending the owner's OK:
   `PUT /admin/budgets` becomes owner-only. Admins keep per-person budgets and a read-only view.
5. **LOW: `BudgetNote` problems.**
   - A user whose own key still works is shown as blocked. `/budget/me` should say blocked only when the
     next call would actually be stopped.
   - The disabled "Ask for more" button can't be reached by keyboard. Until B3, show text instead.
   - Keep the `role="status"` region mounted so changes are announced.
   - The text is 14px; it should be 16px.
6. **LOW: a blocked one-off task is used up and never runs.** `_claim_due` disables it first. Keep it pending
   until there is budget.
7. **LOW: a run reports `refusal` even when an earlier turn in it answered.** This happens when a trailing
   turn is refused. Report refusal only if nothing in the run answered.
8. **NITS.**
   - The admin-log CSV writes `budgets_changed` details as a Python repr; write JSON.
   - Explain in the Set-budget dialog that a budget does nothing while budgets are off.
   - Refuse a `base_url` change through `put_provider` while own keys are off.

### 4. I3: OIDC SSO

- One identity provider, configured per install: issuer URL, client id, and the client secret in an
  `EncryptedText` column.
- Use authorization code flow with PKCE, state and nonce, and validate the ID token.
- Create the account on first sign-in, as a member, matching the email domain to the allowed domains.
- Optional SSO-only mode, in which owners keep passwords as the way back in.
- Record everything in the admin log.
- Write e2e tests against a fake OIDC server in `tests/fakes/`.

### 5. B3: requests for more budget

- "Ask for more" sends a request with an amount and a reason.
- Admins get an approval queue. An approval tops up this month; `budget.allowance()` is the single place to
  add top-ups.
- Requests under `auto_approve_micros` are approved automatically.
- In-app notifications go to the requester and to admins, and every step is recorded in the admin log.

### 6. B4: usage views

- An admin view by person and by model, a 6-month trend, and a CSV export.
- Each user sees their own spend.
- Admins can edit prices in the `model_prices` table. Defaults live next to the models list, and unpriced
  models are flagged.

### 7. Decisions left to the product owner

- An admin's password reset lets the admin sign in as that person and read their chats. This contradicts
  "admins see metadata only", though the admin log records it.
- Login reports "deactivated" only after a correct password, so it confirms the password of a deactivated
  account.
- At startup, `ensure_admin` silently reactivates the `ACF_ADMIN_EMAIL` account, with no admin-log entry.
- Whether company budget policy is owner-only: B2 finding 4.

## How to run the checks

Read `AGENTS.md` for the rules. In short:

- Tests run as a non-root user.
- Run the full backend suite on SQLite and on PostgreSQL:
  ```bash
  ACF_TEST_DB_URL=postgresql://… make test
  ```
  Each PostgreSQL run needs a **fresh database**: rows left by an earlier run are encrypted with that run's
  generated key and raise `SecretKeyError`.
- Docker tests skip without a daemon.
- `test_bus.py` and `test_cluster.py` need `redis-server`.
- Playwright takes the ports from `ACF_PORT`, `FAKE_LLM_PORT` and `OAUTH_MCP_PORT`. `e2e/presets.json` still
  hardcodes 9200.
- Never `git add -A` in a worktree whose `.venv` or `node_modules` is a symlink. 48fa681 committed `.venv`
  that way, and checking it out replaced a real venv with a link to itself.
