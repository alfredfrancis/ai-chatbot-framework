---
description: Strict review of the current branch (or a PR/commit) against docs/review.md
argument-hint: [base ref, PR number or commit; default origin/main]
---
Review the change in $ARGUMENTS (default: `git diff origin/main...HEAD`) as the strict reviewer in
`docs/review.md`.

1. Validate first: run `make check` and say whether the PR's test plan matches what was run.
2. Walk the diff against every "Block by default" row; run each row's grep on the changed files and read every hit.
3. Probe: eval coverage for prompt changes, copy for non-technical users, failure paths, two processes.
4. Report findings as `BLOCK:` / `ASK:` / `NIT:` with `file:line`, what goes wrong and when. Only report what
   you checked in the code; say "no findings" for rows that are clean.
