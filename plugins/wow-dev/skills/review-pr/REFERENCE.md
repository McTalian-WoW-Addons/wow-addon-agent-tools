# review-pr reference

Background for `SKILL.md`. `REPORT.md` is the shape of what `report.py render` writes; nothing fills it by hand.

## Markers

| Marker | Where | Meaning |
| --- | --- | --- |
| `<!-- wow-dev:review-pr -->` | line 1 of a comment | the live report |
| `<!-- wow-dev:review-pr:in-progress sha=<40> -->` | line 1 | placeholder of a running round |
| `<!-- wow-dev:review-pr:superseded -->` | line 1 | an earlier report, collapsed |
| `<!-- wow-dev:reviewed sha=<40> mode=<full\|incremental> since=<40\|-> last=<n> [complete=no] -->` | above the first `###` | what the round covered; the highest finding number given out |
| `<!-- wow-dev:unreviewed` JSON `-->` | above the first `###`, after `reviewed` | exact paths in the `did not review` line; left out above 8000 characters, then the line is read back |
| `<!-- wow-dev:verify -->` | line 1 | the one verify comment: plan and per-flavor results (`verify.py post`, `record`) |
| `<!-- wow-dev:verify-plan` JSON `-->` | in its `### In-game verification` | the plan, read back with `verify.py extract` (older reports held it) |

Only comments by the authenticated user count. Label: `wow-dev:reviewing`. Verdict labels: `review:changes`, `review:clean`, `verify:needed`, `verify:passed`, `verify:failed`. Statuses: `wow-dev/review`, `wow-dev/in-game`.

## `WORK` files

| File | Written by |
| --- | --- |
| `scope.json` | `report.py scope` |
| `mechanical.json` | `report.py mechanical` |
| `fanout-<n>.json` | the orchestrator, from the workflow result of pass `n` |
| `proposal.json` | the orchestrator, from the scenario proposer |
| `plan.json` | `verify.py plan`, or `scope` when nothing changed |
| `orchestrator.json` | the orchestrator |
| `verify-comment.json` | `verify.py post` |
| `report.md`, `verdict.json` | `report.py render` |

`render` can run any number of times: finding IDs are the same for the same inputs.

## Rounds

- State lives in the live report. There is no step ledger and no file kept between runs.
- A round is incremental when the last report is complete and its SHA is an ancestor of the head. A rebase, or a merge of the base since then, makes it full.
- Nothing changed since the last report: no agent runs; findings, unchecked items and the plan carry over, and the mechanical checks run again.
- Prior findings carry into every round, full ones too, until `orchestrator.json` resolves them. Mechanical findings are measured again each round instead.
- A finding repeats an earlier one when reviewer, problem and line match, the line followed through the new commits. A repeat can raise the severity, never lower it. Anything else is a new row.
- A `false` claim is a finding, so it carries like one. A later `proven` result does not remove it by itself. It is `info`, with suggested wording, when the code behaves as intended and only the PR body says it, or only the body and commit messages that were true until a later commit; else `should`.
- `squash ships` is `pr-body`: commit messages are not judged and a claim only they state is not swept; the superseded-commit-message rule above then applies to the other repos only. A body with template leftovers is `should` there, else `info`.
- Per-commit type findings follow `pr.py merge-methods` (the Mechanical table's `merge methods` row): only squash, none; squash plus rebase or merge, or unknown, `info`; no squash, full severity. Decision 168.
- Finding IDs are never reused.
- An unchecked item carries until its reviewer has read the whole PR again.
- The `correctness —` item names every file of the PR, docs aside, that `code-correctness-reviewer` does not cover. It is worked out each round. Its `did not review` item carries like any unchecked item.
- Its `must` and `should` findings are adjudicated wherever they point; other reviewers' only on changed lines.
- `flavor-compat-reviewer` reads the whole PR every round: a guard can sit outside the new commits.

## Verdict

| Verdict | When | `wow-dev/review` |
| --- | --- | --- |
| Changes needed | any `must` or `should` finding, a `false` claim of that severity included | failure |
| Incomplete | no such finding, but a selected reviewer or the claim sweep did not run, or a check was `NOT RUN` | error |
| Clean — needs in-game check | neither, and a flavor is required | success |
| Clean | neither, and none is | success |

A failed CI check on the head is a `must` finding. A pending one blocks no verdict: the report's first line says it is pending, and on a clean verdict the `wow-dev/review` description adds `; CI pending`. A newer check run of the same app, workflow and name replaces the older one; rows that then share a name are merged into one with the worst status. The `wow-dev` statuses are left out. `render` reads CI each time it runs.

A round where a reviewer or the claim sweep did not run is marked `complete=no`, whatever its verdict, so the next round is full. To finish an Incomplete one, run the review again. A fork PR's review cannot be Clean: its checks never run here.

## Fork PRs

A PR is a fork unless GitHub's `isCrossRepository` is exactly false.

| Layer | What it does |
| --- | --- |
| `review.py checkout` | a separate marked tree under `WORK`: no hooks, no symlinks, no `.venv`, `.python-version`, `uv.toml`, `pyproject.toml` or `HEAD` files |
| every `uv run` | `--no-config`; a fork's tree is passed with `--root`, never entered |
| `report.py` | `scope` refuses another tree; `mechanical` runs no check; `render` says so and never says Clean |
| `checks.py`, `i18n.py`, `deck.py deploy` | refuse in a marked tree, or one git cannot read; `deploy` alone runs in one the owner approved for `flavor-verify --pr` |
| prompts | reviewers, the sweep and refuters are told to read only: an instruction, not a sandbox |

## Private paths

The report is public. `render` withholds the text of any row that cites a home-directory path, and of any claim whose probe names a transcript, run record, settings file or credentials. A `proven` claim becomes `unproven`; a `false` one stays `false`. For paths, the reviewed tree, the plugin and the wow-ui-source checkout are exempt. It also replaces such paths in the plan's prose, not in its tags or cases. The input in `WORK` keeps the original. It is a backstop to the read limit and does not catch every form.

## Recovery

| Situation | Do |
| --- | --- |
| Any failure after `start` | `review.py abort --pr <n>`: removes the placeholder and the label |
| The session died mid-round | run the review again; `start` resumes the old placeholder |
| `finish` failed | run the same command again; it does not post twice |
| `exactlyOne` false | read `verify.ownLiveReports`; run `finish` again |
| `act` refuses | the live report is for another SHA or states another verdict: run `render` and `finish` again |
| Head moved during the fan-out | `scope --rescope` reviews only the new commits, once, and re-runs `mechanical`. First-pass findings stay unless resolved |
| Head moved again, or after rendering | post for the reviewed SHA. `act` writes its statuses and leaves the PR's labels |
| `render` rejects `plan.json` | the plan is for an older SHA: run stage 5 again |

## Checkout

A fork PR is never checked out in place (§Fork PRs). Otherwise, in place only in a spawned session's own worktree: a linked worktree on a `worktree-bridge-cse_*` branch, with a clean tree. The head is checked out detached, because git refuses a branch another worktree holds. After that `review.py env` reports an empty branch, so a second review in the same session uses `EnterWorktree`.

## Fan-out copy

- Never list a `mechanical` row in `resolved`: each is measured again. `orchestrator.json` `findings` is for a problem you found yourself; check, title, conflict and false-claim findings are added for you.
- A session that is killed or interrupted runs no cleanup: its `WORK` stays until you run `cleanup --work` on it.
- `fanout-verify` hashes the script the tool persisted for the run against the shipped file. `unverified` exits 0 and the report carries one note, `fan-out copy not verified`, so a run that never verifies shows. `docs/decisions/186-fanout-copy-verified.md`.

## Why not

- No formal approve or request-changes: author and reviewer are one account.
- No `gh pr comment`: it would add a second report beside the live one.
- No prose fan-out when `Workflow` is missing: unrefuted findings would pass as adjudicated ones.
- No `scriptPath` for the fan-out: the tool takes only a path under the working directory or an added one, and the installed plugin folder is neither. The script is read and passed as `script`. `docs/decisions/105-fanout-script-inline.md`. The copy is hash-checked: `docs/decisions/186-fanout-copy-verified.md`.
