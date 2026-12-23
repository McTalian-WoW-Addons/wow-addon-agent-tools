<!-- wow-dev:review-pr -->
> **<Changes needed \| Incomplete \| Clean \| Clean — needs in-game check>** · <n> ⛔ · <n> ⚠️ · reviewed <sha40> · <full \| incremental since sha7>[ · did not run: <names>][ · <n> unchecked][ · CI pending: <names>][ · <n> false claims]

<!-- wow-dev:reviewed sha=<sha40> mode=<full|incremental> since=<sha40|-> last=<n>[ complete=no] -->

### Mechanical

<Checks ran on the PR head <sha7>, not on a merge with <base>. \| fork PR: No check ran: … see CI on <sha7>.> Base since the branch point: <not moved \| moved N commits>.

| Check | Status |
| --- | --- |
| test, i18n, toc, untracked, trunk | <PASS \| FAIL \| SKIP — not detected in this repo \| NOT RUN — fork PR \| NOT RUN — exit 127> |
| title | <PASS \| FAIL>[ — <errors or warnings>] |
| mergeable | <PASS \| FAIL — paths \| UNKNOWN — merge-tree clean \| UNKNOWN — unresolved> |
| CI: <name>, one row per check on the head | <PASS \| FAIL \| PENDING \| SKIP \| HELD> |
| CI, when the head has none | NONE — nothing reported on <sha7> |

Commit lint: rebaseValid <true \| false> · releaseType <minor \| patch \| none> · merge labels <labels \| not used in this repo>

### Findings

| ID | Sev | Where | Problem | Fix | Reviewer |
| --- | --- | --- | --- | --- | --- |
| F1 | <⛔ \| ⚠️ \| ℹ️> | <path:line> | <problem> | <fix> | <reviewer \| claim-evidence-reviewer for a `false claim:` row \| orchestrator \| mechanical> |

### Unchecked

- <reviewer> — <what was not checked, for example a flavor with no ref>
- correctness — <changed files, docs aside, that nothing reviewed for logic>

### In-game verification — plan for <sha7>

<link to the verify comment and the required flavors; with no scenario, `verify.py render-plan` output>

### Claims

| Claim | Probe | Result | Verdict |
| --- | --- | --- | --- |
| <claim as written> | <command> | <result> | <unproven \| false> |

<collapsed table of the proven claims, with a count>

### Refuted

<collapsed table: severity, where, problem, reviewer, why refuted>

### Out of range

<collapsed table of findings outside the changed lines>

### Skipped reviewers

- <reviewer> — **did not run**: <why>
- <reviewer> — <why it had nothing to review>

### Toolchain

- <missing tool or ref, and what it leaves unchecked>

### Notes

- <resolved findings, unadjudicated findings, previous report URL>
