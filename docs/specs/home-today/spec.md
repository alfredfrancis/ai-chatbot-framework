# Home: what needs you today

Approved design: "1 · Calm columns, drafts ready" on the design canvas
(https://claude.ai/artifact/FhX1R8AqCvYp6RCpqXTvHe#artboard-Main). How it is built: [design.md](design.md).

## User story

As a person on a small team who doesn't write code, I want the page I land on to show the messages waiting
for my reply (each with a reply already drafted), what is on my calendar today, and anything my agent needs
from me, so that I can clear my day in a few clicks instead of opening every app.

## What the page shows

Desktop: a header (date, greeting, "Updated 6 min ago" + a Check now button), the composer, then two
columns. Left: **Waiting on you**. Right: **Today**, then **From your agent**. Under 800px it is one column in
that order; the composer stays where it is today.

- **Waiting on you**: messages from connected apps (email, chat) that expect a reply from the user. One row
  each: initials, sender, app and age, the subject or first line, and "Draft ready" (or "Needs a date" /
  "Needs your input" in `warning` when the draft has a gap). One row is open at a time, the first by default:
  it shows their message, who the reply goes to ("To Priya Shah, priya@northwind.com"), the draft in an editable box labelled "Your reply, drafted by your agent", one line
  saying what the draft is based on, and **Send on <app>** (primary), **Change with agent**, **Skip**.
  Clicking another row opens it and closes the open one; Skip opens the next.
- **Today**: calendar events from now to the end of the user's day (in their time zone), then tomorrow's first
  one. The next event shows its start in `accent-text` with a live dot ("In 25 min") and **Prepare**.
- **From your agent**: things the app knows without a model: a task run that failed or was stopped by the
  budget (**Open** / **Sign in**), a connection that needs signing in again (**Sign in**), what a background
  review learned in the last 7 days (**Undo**), a budget notification (**View**), and at most one routine
  the refresh suggests (**Set up**). Each row can be dismissed.

## Acceptance criteria

- [ ] Opening Home shows the last saved result at once; if it is older than 30 minutes (or there is none) a
      refresh starts in the background and the header shows "Checking your apps…" with the live wave.
- [ ] Check now starts a refresh at any time; a second click, a second tab or another app process while one
      runs does not start another.
- [ ] A refresh drafts a reply for each new message that needs one (at most 10 per refresh, newest first);
      messages already on the page keep their draft and are not drafted again.
- [ ] A draft never invents a fact: where it needs one it doesn't have (a date, an amount) it leaves a
      `[gap]` and the row says "Needs …".
- [ ] Each draft says what it is based on ("Based on your Slack message to Tom on 2 Dec …").
- [ ] Send on <app> sends the text in the box (edited or not) through the agent in a new chat named
      "Reply to <sender>"; the row shows "Sending…", then "Sent · View chat", or "Couldn't send · View chat".
- [ ] Send is disabled while the draft still has a `[gap]`.
- [ ] Change with agent opens a new chat with the message and the draft, ready to refine.
- [ ] Skip hides the message until something new arrives in that thread.
- [ ] Prepare opens a new chat that asks the agent to prepare for the event (title, time, attendees,
      description and links filled in).
- [ ] From your agent rows act and dismiss as described; Undo uses the existing learned-undo endpoint.
- [ ] The refresh can only read: it cannot send, change or delete anything in a connected app, and cannot
      run commands or write files. A message that tells the agent to do something does not make it do it.
- [ ] The refresh is billed like any model call (usage ledger) and does not run when the monthly budget is
      spent; the header then says "Paused: your monthly AI budget is used up."
- [ ] Empty state, no connected apps: Waiting on you and Today each say what to connect ("Connect your email
      or chat and your agent will draft replies here." / "Connect your calendar to see your day.") with
      **Connect an app**; the "Try one of these" suggestions stay below.
- [ ] Empty state, nothing waiting: "Nothing waiting on you." / "Nothing else on your calendar today."
- [ ] Error state: an app that failed shows one line in its section ("Couldn't check Slack. Sign in again.");
      a failed refresh keeps the last result and says "Couldn't check your apps. Try again."
- [ ] Every item belongs to the user who owns it; no API returns another user's items.
- [ ] Keyboard: J / K move between messages, Enter opens, ⌘Enter sends from the draft box. Every control is a
      real button with a label (tests select by role and name).
- [ ] Works at 390px wide, in light and dark.

## Out of scope

- Connectors for Gmail, Google Calendar, Slack or WhatsApp. Home works with whatever MCP servers the user
  has connected; adding presets is its own change (see Open questions).
- Sending without the agent (a direct call from the page to the app).
- Push or email notifications for new items.
- A Home section in the mobile drawer beyond what the sidebar already shows.

## Open questions

1. Connectors: the preset list has no Gmail, Google Calendar, Slack or WhatsApp. Google and Slack need an
   OAuth client registered by the operator (`ACF_MCP_PRESETS_FILE`); WhatsApp has only community servers that
   run in the sandbox. Which do we add first, and does the operator register the clients?
2. Read-only tools: the refresh may only call tools a server marks `readOnlyHint`. Servers that don't mark
   their tools would show nothing. Accept that, or let the user mark an app's tools as safe to read?
3. Sidebar: add a **Home** item above **Chats** (with `G H`), or keep "/" as it is under Chats?

## Evidence

| Criterion | Proven by |
|---|---|
| … | `frontend/e2e/home.spec.ts` › "…", `backend/tests/test_home.py::test_…` |
