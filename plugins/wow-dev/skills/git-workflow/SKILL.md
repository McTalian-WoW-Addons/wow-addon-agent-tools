---
name: git-workflow
description: Branch, commit-type, PR-title and merge-strategy mechanics for McTalian addon repos — packaged-dir test decides which conventional types are allowed, squash vs rebase decides which messages must parse, release-checks labels decide the legal merge button. Use before committing, pushing, titling or merging any PR. Trigger on /wow-dev:git-workflow, or "commit this", "open a PR", "what type is this commit", "can I rebase-merge".
---

# /wow-dev:git-workflow — commit, PR, and merge mechanics for addon repos

## Branch

Never commit on `main` — the pre-commit hook blocks it.

```bash
git fetch origin && git switch -c <type>/<issue>-<slug> origin/main
```

## Commit type

Check whether this change touches a packaged addon directory (any `addons[].dir`):

```bash
uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" touches-packaged --staged
```

| Type | Release |
|---|---|
| `feat` | minor |
| `fix` | patch |
| `perf` | patch |
| `locale` | patch |
| `toc` | patch |
| `build` | none |
| `chore` | none |
| `ci` | none |
| `docs` | none |
| `refactor` | none |
| `style` | none |
| `test` | none |
| `revert` | none |

Rules:

- `packaged:false` → only `build chore ci docs refactor style test` are valid types.
- A bug introduced and fixed on the same unreleased branch is not `fix:` — squash it
  into the commit that introduced it, or type the fix `chore:`.
- Repairing a dev tool (`.scripts/`, `_spec/`, `.github/`, `docs/`) is `build:`, never `fix:`.
- `toc:` is only for `## Interface:` version bumps.

## Message format

`type: description` — one line, lowercase first letter, ≤72 chars.

```bash
uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" lint-title "<title>"
```

A commit authored by Claude ends with this trailer:

```
Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>
```

## Squash vs rebase

Decide before the first commit — it decides which messages must parse.

- Default to rebase merge for a multi-commit branch. Every commit in the range must pass:

```bash
uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" lint-commits origin/main..HEAD
```

- On squash-merge branches only the PR title must pass `lint-title`; branch commits can
  be scrappy.
- Before pushing a rebase branch, autosquash any `fixup!`/`wip` commits:

```bash
git rebase -i --autosquash origin/main
```

## Open PR

```bash
uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" create --title "<title>" --body-file <file>
```

- PRs open as drafts (`create` adds `--draft`; `--ready` opts out).
- Body follows `.github/pull_request_template.md` headings.
- No test counts or pass/fail results that CI enforces, even under a template heading: say
  what the tests cover. State in-game and local-only runs only as observed.
- `Closes #N` goes in the body only, never the title.
- Write bodies with `--body-file`; never inline `--body`.
- Never `gh pr comment --edit-last`.

## Resolve the locale placeholder

Only when the diff adds keys under `--#region next` in any addon's `enUS.lua`. Needs the PR and its
`release:*` label first; `next` must never merge.

> **Needs `wbt` v1.9.0 or newer (`wbt locale resolve`).** If the installed `wbt` lacks it, stop
> after step 1 and tell the user `next` is still pending.

1. Read the label:

```bash
uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" labels <pr-number>
```

2. `release` is `minor`, `patch` or `major` → resolve (the next version is the latest tag plus
   that bump). One run covers one directory: run it once per `addons[].localeDir` that has an
   `enUS.lua`. All addons release under one tag, so each resolves to the same version.

```bash
wbt locale resolve --dir <localeDir> --bump <release>
```

3. `release` is `none` or empty → no version exists to name; do not guess. Report that new
   keys need a publishing type (retype the PR) or the keys must wait.
4. Confirm no `--#region next` remains in any of those directories; if one does, stop and
   report it. `wbt locale resolve --check` also takes one `--dir` per run. Then stage each
   directory, commit and push:

```bash
git add <localeDir> && git diff --cached --stat
```

   `<localeDir>` is each such `addons[].localeDir` only; never `commit -a`. Commit with a
   `chore:` subject (a `locale:` subject would become a release note), ending with the
   trailer above:

```
chore: resolve the locale next region to <version>
```

   Then `git push`.

Hooks and CI do not block a leftover `next` in every repo: REFERENCE.md §Locale checks.

## Before merging

```bash
uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" labels <pr-number>
```

- `rebaseValid:false` → squash merge only.
- `mismatchSuspected:true` → title and commits disagree on release type; fix before merge.
- A draft is marked ready (`gh pr ready <pr-number>`) once review and CI are clean; the
  owner decides, so ask first.

## Stale worktrees

```bash
uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/worktrees.py" sweep
```

- Dry run; read each row's reason (REFERENCE.md §worktree-sweep).
- Add `--apply` only with the owner's OK. Allowlist the dry run only.

## Hook gates: commit, push, PR

The hook (`guard_commit.py`) blocks `git commit` on any of:

- **R1** current branch is `main` → create a branch first (`## Branch` above).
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

Rationale: REFERENCE.md
