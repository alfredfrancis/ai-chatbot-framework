# Design review fixes

Seven fixes from a design review. Each one lets a person recognise something, or tells them something,
where the screen used to make them read or guess.

## User story

As a person on a small team who doesn't write code, I want each screen to show me what things are and why
something is off, so that I can act without reading long text or guessing.

## Acceptance criteria

1. **Connections: real logos.** A preset has an optional `icon`, the base name of a bundled SVG in
   `frontend/public/connections/` (`^[a-z0-9-]+$`; a presets file entry with any other value is refused).
   Linear, Notion, Atlassian, Sentry, monday.com, Intercom and Stripe ship one. Each preset row, and each of
   the user's connections made from a preset (same name and address), shows a 40px tile with the logo at
   24px on `logo-ground` (white, so dark marks read on the dark theme). Without an icon the tile shows the
   name's first letter on `bg-hover`. The tile is decorative; the name stays text.
   - [ ] `tests/test_mcp.py` presets carry `icon`; a bad `icon` in a presets file is refused.
   - [ ] `e2e/connections.spec.ts` logos show for presets and for an added connection; letter tile otherwise.
2. **Skills: a line for people.** A skill has a `summary`: the frontmatter `summary`, else the description up
   to the first sentence that starts with "Use when", "Use for" or "Use whenever". The Skills page shows the
   summary; the system prompt keeps the description. Every built-in skill has a `summary` in "you" voice.
   - [ ] `tests/test_skills.py` the cut rule, the frontmatter override, built-ins all have one.
   - [ ] `e2e/skills.spec.ts` the page shows summaries, not "Use when …".
3. **Home: say why Send is off.** While a draft has gaps, a line under it says "Fill in date before you
   send." (several gaps listed naturally) and describes the Send button; "Go to the gap" selects the first
   gap in the draft; the draft box border is `warning`. The "Needs a date" tag shows only on a closed row.
   - [ ] `e2e/home.spec.ts` the line, the button selecting the gap, the tag on a closed row.
4. **Buttons answer the press.** A pressed button moves down 1px and shrinks a little; a non-primary one
   fills `bg-selected`, the primary one darkens. No movement under `prefers-reduced-motion`.
   - [ ] `e2e/ux.spec.ts` a button's computed transform changes while the mouse is down.
5. **44px on touch.** On a coarse pointer `control-md` is 44px and `control-sm` 40px.
   - [ ] `e2e/ux.spec.ts` a default button is 44px on a touch phone.
6. **Apps: a tile of their own.** `app.json` takes an optional `icon` from a fixed set; an unknown one falls
   back to the grid glyph and never breaks the app. The Apps page, the sidebar and the ⌘K menu show it. The
   personal-apps skill tells the agent to set `icon` and write a description of what the app holds.
   - [ ] `tests/test_apps.py` known icon kept, unknown icon dropped, app still valid.
   - [ ] `e2e/apps.spec.ts` the icon shows on the Apps page, in the sidebar and in ⌘K.
   - [ ] `evals/apps` the agent sets a valid icon and a description that is not the title.
7. **Projects: a list.** The Projects page lists projects as rows like Apps (folder tile, name, description,
   counts), each a link.
   - [ ] `e2e/projects.spec.ts` rows link to the project.
- [ ] Empty state: no icon (letter tile, grid glyph); a skill with no description shows nothing under its name.
- [ ] Error state: a presets file with a bad `icon` stops with a message naming the entry.
- [ ] Works at 390px wide, in light and dark.

## Out of scope

- Logos for connections not made from a preset, and uploaded app icons.
- Changing what the agent sees of a skill (the prompt keeps `description`).

## Evidence

| Criterion | Proven by |
|---|---|
| 1 | `backend/tests/test_mcp.py::test_presets_carry_their_icon`, `::test_builtin_preset_icons_are_bundled`, `::test_presets_file_icon`, `frontend/e2e/connections.spec.ts` › "preset logos" |
| 2 | `backend/tests/test_skills.py::test_summary_*`, `frontend/e2e/skills.spec.ts` |
| 3 | `frontend/e2e/home.spec.ts` › "home shows waiting messages, today's events, and agent items" |
| 4, 5 | `frontend/e2e/ux.spec.ts` › "buttons answer the press", "controls are 44px on touch" |
| 6 | `backend/tests/test_apps.py::test_app_icon_*`, `frontend/e2e/apps.spec.ts`, `backend/evals/apps` |
| 7 | `frontend/e2e/projects.spec.ts` |
