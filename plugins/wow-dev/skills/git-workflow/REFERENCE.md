# git-workflow — reference

Rationale and provenance. Not loaded with the skill.

## Why this matters

Commit messages and PR titles are not internal bookkeeping — release notes generated
from them appear on GitHub, CurseForge, WoWInterface, and Wago. A dev-only change typed
`fix:` invents a bug players never had and forces an unnecessary patch release; a
genuinely player-visible change typed `chore:` vanishes from the notes and may ship with
no release at all. That's the reasoning behind the packaged-dir test in `SKILL.md`
§Commit type: did this change a file inside the packaged `<AddonName>/` directory (any of them, in a repo with several addon folders)?
Nothing outside it reaches the client.

Adapted from `RPGLootFeed/docs/pr-title-rules.md`, the fullest write-up of these rules.

## Where the type→release mapping comes from

The shared config is `wow-build-tools/.releaserc.json`. The reusable `ci.yml` workflow
unconditionally overwrites any repo-local copy with it before running semantic-release:

```yaml
cp .wbt/.releaserc.json .releaserc.json    # .wbt = wow-build-tools checked out at wbt-ref
npx --prefix .wbt semantic-release
```

Two consequences:

- `BeaconUnitFrames/.releaserc.json` and `DeviceLayoutPreset/.releaserc.json` are dead
  config. They declare a `build` + `scope: toc` rule that never takes effect, because the
  shared file replaces them at release time. Don't edit them expecting release behavior
  to change, and don't read them as evidence of how releases work.
- The release config is versioned with `wbt-ref`. Bumping `v1-beta` → `v1` also switched
  the semantic-release preset from `conventionalcommits` to `angular`.

## Moving vs frozen tags

`v1` is a moving major tag that the `move-major-tag` job in
`wow-build-tools/.github/workflows/wbt-release-published.yml` force-updates to each
published release. Pin to `v1`, not to `v1-beta` (frozen at `1.0.0-beta.44`) and not to a
specific patch.

The `wbt_setup` target that both `make i18n_check`/`make i18n_fmt` and this plugin's
scripts depend on shallow-clones `wow-build-tools` to `../wow-build-tools` at ref
`$WBT_REF` (default `v1`) only if `scripts/i18n/` isn't already there. In a workspace
where `~/code/wow-build-tools` already exists at some other checked-out branch, that
clone no-ops — locally the i18n targets run against the working copy, not `$WBT_REF`.
`WBT_REF` only takes effect on a fresh clone or in CI. If i18n behaves differently
locally than in CI, that gap is why.

## Squash vs rebase publish different things

- **Squash merge** collapses the branch into one commit on `main`, titled with the PR
  title plus a `(#N)` suffix. Branch commit messages are discarded and never reach the
  changelog — they can be scrappy. Only the PR title must be well-formed.
- **Rebase merge** replays every commit onto `main` verbatim, no `(#N)` suffix, and each
  commit is evaluated for the release. The PR title is recorded nowhere.

So on a branch destined for rebase merge, every commit must independently follow the
format, every type must be honest about player impact, and `fixup!`/`wip` commits must
be autosquashed away or they get evaluated as release commits. Assume a multi-commit
feature branch will be rebase merged unless told otherwise.

Which text ships follows the repo's squash settings: `squash_merge_commit_title` and
`squash_merge_commit_message` (`pr.py ships`, read only). `PR_TITLE` with `PR_BODY` is `pr-body`:
the squash commit is the PR title and body, and commit messages never reach `main`.
`COMMIT_MESSAGES` is `commit-list`. Anything else, a repo without squash, or an unreadable
setting is `unknown`, handled as the commit list. `release.py` reads only subjects.
Reviewers raise no per-commit wording findings when the body ships: decision 174.
Commit types are judged by `pr.py merge-methods` (settings and ruleset, read only): squash only, the PR title alone; beside rebase or a merge commit, or unknown, `info`; otherwise full severity. Decision 168.

## PR labels gate which merge button is legal

`release-checks.yml` (currently only wired up in RPGLootFeed) re-runs on every PR open,
push, reopen, and title edit, then applies labels:

- `squash-valid` — the PR title parses; squash merge is allowed.
- `rebase-valid` — every commit in the range parses; rebase merge is allowed.
- `release:major` / `minor` / `patch` / `no-release` — the resulting bump.

Only `rebase-valid` makes a rebase merge safe. The check fails only when neither path is
valid, so a PR with one malformed commit still passes on its title alone and is thereby
squash-only. If both paths are valid but disagree on release type — title says `chore:`,
but a commit in the range is a `feat:` — the workflow applies no labels at all. An
unlabelled passing PR means that mismatch, not a skipped run; that's what
`pr.py labels`'s `mismatchSuspected` field surfaces.

## Same-branch bug fix reasoning

A bug introduced and fixed within the same unreleased branch never shipped to a player,
so there is nothing to announce. Typing it `fix:` would manufacture a release note for a
bug that never existed in a release. Fold the correction into the commit that introduced
the bug (squash), or type the standalone correction `chore:` if squashing isn't practical.

## Locale checks

The pre-push hook (wow-addon-trunk-configs) only warns on a leftover `next`. The PR CI check
(wow-build-tools reusable pr-checks) fails it, plus a new key outside the top region and a
changed value that has translations. The job runs only in repos whose pr-checks call sets
`locale-changes-ref` (wow-addon-trunk-configs v0.3.0 or newer); without it nothing blocks a
merge with `next` left in.

`wbt locale resolve --check` takes one `--dir` per run. Leftover `next` is not blocked in every repo: see above.

## §worktree-sweep

`worktrees.py sweep [--apply] [--idle-days N] [--json]` runs anywhere inside a repo and works
from the main checkout. The base is `origin/main`.

Without `--apply` the only writes are the fetch's: `.git/FETCH_HEAD`, the remote-tracking refs
under `refs/remotes/origin` (updated and pruned) with their reflogs, and fetched objects. The
working trees, indexes, config, tags, local branches and worktrees stay as they were.

Rows: every linked worktree, then every local branch no worktree holds; a branch that a
half-done rebase (`--update-refs` included) or bisect will return to is held. Protected branches
(`main`, `master`, and origin's default branch as `git ls-remote` or the local `origin/HEAD`
names it) get no branch row and are never deleted. Actions are `removable`, `keep` and `report`
(kept; a person decides).

### Rules, first match wins

| Case | Action | Reason |
|---|---|---|
| fetch failed, no `origin/main`, or origin's default branch unreadable | keep | `fetch-failed`, `no-base: …`, `no-default: …` |
| locked worktree (a running session's) | keep | `locked` |
| worktree directory gone | report | `prunable: run git worktree prune` |
| the sweep's cwd is inside it | keep | `current` |
| a process has its cwd inside it, or `/proc` is unreadable | keep | `in-use` |
| another worktree is nested in it | report | `unclassified: contains another worktree` |
| `git status` non-empty or failing, or a rebase, merge, cherry-pick, revert or bisect half done | report | `dirty` |
| the worktree holds a protected branch (the tree stays too) | report | `protected-branch` |
| commits not on the upstream; with no upstream, commits beyond base that no PR head contains | report | `unpushed` |
| an open PR has this branch as head | keep | `open-pr` |
| HEAD commit or worktree directory touched within `--idle-days` (default 3) | keep | `recent` |
| HEAD is on the first-parent history of base | removable | `no-commits` |
| HEAD is otherwise an ancestor of base | removable | `merged` |
| the newest PR whose head is HEAD (found by branch name, else by commit) is merged, and it merged into origin's default branch or an `origin` ref still holds HEAD | removable | `pr-merged` |
| that PR merged elsewhere, and no `origin` ref holds it | report | `pr-merged-elsewhere: …` |
| that PR is closed unmerged | report | `pr-closed` |
| anything else | report | `unclassified` |
| `gh` or git could not answer | keep | `gh-failed`, `unreadable` |

- Merged status for a squash merge comes from the PR state; ancestry cannot show it.
- PRs are listed by branch name; only when none has HEAD as its head, one search by commit finds PRs opened from another branch name.
- An untracked `.claude/.last-checks.json` on its own is not dirt; `--apply` deletes it so
  that `git worktree remove` accepts the tree.
- No upstream means none configured, one that is gone, a local one, or `origin/main` itself.
- A detached HEAD has no PR to look up: removable only when base contains it, `unpushed` when
  no `origin` ref contains it, else `unclassified` (a review worktree at a PR head).
- A worktree the table makes `removable` turns into `report`, `local-only: <files>`, when it
  holds an ignored `.env*` file (or a file under an `.env*` directory) that the main checkout
  lacks or has with other contents at the same path, or an ignored nested git repo (`<dir>/`,
  whatever it holds). A main copy that resolves inside the worktree counts as lacking. Anything
  under `node_modules`, `.venv`, `venv`, `.trunk`, `.release` or an `.env*` virtualenv (one
  with `pyvenv.cfg`) is skipped. Contents are never printed.
- A process whose cwd cannot be read (another user's) is not counted.

### `--apply`

1. Writes `<main>/.claude/worktrees/.state/sweep-recovery-<UTC time>.json`: per removal
   `path`, `branch`, `sha`, `pr` (the PR number, or null) and the `restore` commands. If the
   write fails, nothing is removed.
2. Rechecks each tree just before removing it (clean, no process inside, HEAD unmoved, no
   `local-only` file), then
   `git worktree remove`, never with `--force`.
3. Deletes the branch with `git branch -d`; when `-d` refuses and `origin/main` contains the
   tip, it sets the branch's upstream to `origin/main` and retries `-d`. A `pr-merged` branch
   gets `git branch -D`, only while its tip equals the merged PR head.

A step that fails turns the row into `report` (`remove-failed: …`, `branch-delete-failed: …`).
Removed rows carry `"removed": true`. A worktree row with both `"removed": true` and
`branch-delete-failed` means the tree is gone and only its branch remains. No remote branch is
ever deleted.

Limits:

- `git worktree remove` deletes ignored files with the tree, and the recovery file cannot bring
  them back. Only what `local-only` covers is checked; any other local-only ignored file goes.
- `git status` does not show edits to files marked `skip-worktree` or `assume-unchanged`, so
  such a tree reads clean and `--apply` deletes the edits with it.
- A restore needs the commit to still exist. After `git gc` drops a squash-merged one, fetch it
  first with `git fetch origin pull/<pr>/head`, using that removal's `pr`.

## Hook gates

`guard_commit.py` blocks `git commit` on any of:

- **R1** current branch is `main` → create a branch first (`## Branch`).
- **R2** `--no-verify`/`-n` is present → not permitted.
- **R3** untracked files sit under a packaged dir → `git add` or gitignore them first.
- **R4** staged packaged-dir content has no fresh passing check run → run `/wow-dev:run-checks`
  then retry.
- **R5** `-m` type is a publishing type with no packaged file staged → use a dev type instead.
- **R6** `git add`/`rm`/`mv` runs before `git commit` in one command → run the commit separately.

It also blocks:

- **R7** `gh pr create` without `--draft` → add it.
- **R8** a literal `gh pr create`/`edit` title that fails `lint-title` → fix the title.
- **R9** `git commit --amend` with `HEAD` on `origin/main` → make a new commit.
- **R10** a force push over `main`/`master` or a branch tip on `origin/main` → never
  rewrite published history.
