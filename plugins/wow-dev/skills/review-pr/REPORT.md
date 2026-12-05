## wow-dev review — <sha7>

### Mechanical

Checks ran on the PR head <sha7>, not on a merge with <base>. Base since the branch point: <not moved \| moved N commits>.

| Check | Status |
|---|---|
| test | <PASS \| FAIL \| SKIP> |
| i18n | <PASS \| FAIL \| SKIP> |
| toc | <PASS \| FAIL \| SKIP> |
| untracked | <PASS \| FAIL \| SKIP> |
| trunk | <PASS \| FAIL \| SKIP> |
| title | <PASS \| FAIL> |
| mergeable | <PASS \| FAIL — conflicting paths \| UNKNOWN — merge-tree clean \| UNKNOWN — unresolved> |

### Commit lint

- rebaseValid: <true \| false>
- releaseType: <minor \| patch \| none>
- labels: <label, label, ...>

### Findings

#### orchestrator

<conflicting-path>:- — ⛔ — conflicts with <base> — merge <base> into the branch and resolve the conflict
-:- — ⛔ — mergeability against <base> is unresolved — re-run the review once GitHub or `git merge-tree` answers

#### <reviewer-name>

<repo-relative/path>:<line> — <⛔ \| ⚠️ \| ℹ️> — <problem, one clause> — <fix, one imperative clause>

No findings.

#### <reviewer-name>

No findings.

### Claims

| claim | probe | result | verdict |
|---|---|---|---|
| <claim as written> | <exact command run> | <one-line result> | <proven \| unproven \| false> |

### Skipped reviewers

- <reviewer-name> — <why its trigger did not match>

### Verdict

<merge-ready \| fix ⛔ first \| needs in-game check on <flavors>>
