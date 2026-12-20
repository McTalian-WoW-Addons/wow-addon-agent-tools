---
name: git-workflow
description: Branch, commit-type, PR-title and merge-strategy mechanics for McTalian addon repos — packaged-dir test decides which conventional types are allowed, squash vs rebase decides which messages must parse, release-checks labels decide the legal merge button. Use before committing, pushing, titling or merging any PR. Trigger on /wow-dev:git-workflow, or "commit this", "open a PR", "what type is this commit", "can I rebase-merge".
---

# /wow-dev:git-workflow — commit, PR, and merge mechanics for addon repos

## Branch

Never commit on `main`; the hook blocks it.

```bash
git fetch origin && git switch -c <type>/<issue>-<slug> origin/main
```

## Commit type

Does this change touch a packaged addon directory (any `addons[].dir`)?

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" touches-packaged --staged
```

| Release | Types |
|---|---|
| minor | `feat` |
| patch | `fix` `perf` `locale` `toc` |
| none | `build` `chore` `ci` `docs` `refactor` `style` `test` `revert` |

Rules:

- `packaged:false` → only `build chore ci docs refactor style test` are valid types.
- A bug introduced and fixed on one unreleased branch is not `fix:`: squash it, or type it `chore:`.
- Repairing a dev tool (`.scripts/`, `_spec/`, `.github/`, `docs/`) is `build:`, never `fix:`.
- `toc:` is only for `## Interface:` version bumps.

## Message format

`type: description` — one line, lowercase first letter, ≤72 chars.

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" lint-title "<title>"
```

## Which text ships

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" ships --json
```

- `pr-body`: squash puts the PR body on `main`. Commit messages are free-form, short and
  true, no `Co-Authored-By` trailer; keep the body accurate.
- `commit-list` or `unknown`: a commit by Claude ends with the session's `Co-Authored-By` trailer.

## Squash vs rebase

Decide before the first commit.

- Rebase merge: every commit must pass:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" lint-commits origin/main..HEAD
```

- Squash merge: only the PR title must pass `lint-title`.
- Rebase branch: autosquash `fixup!`/`wip` commits before pushing:

```bash
git rebase -i --autosquash origin/main
```

## Open PR

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" create --title "<title>" --body-file <file>
```

- PRs open as drafts (`create` adds `--draft`; `--ready` opts out).
- Body: the template headings, as final text with no placeholder sentence or HTML comment
  (`pr.py lint-body --body-file <file>`). When `ships` is `pr-body`, attribution is the body's
  `Generated with Claude Code` line.
- No test counts or pass/fail results that CI enforces.
- No in-game or verification status, "not run yet" included; it goes in the verify comment
  (`verify.py`).
- `Closes #N` goes in the body only, never the title.
- Use `--body-file`, never inline `--body`; never `gh pr comment --edit-last`.
- A `rate limit hit` error from a script or `gh`: stop, report its reset time. Never retry or write via `gh api`.

## Resolve the locale placeholder

Only when the diff adds keys under `--#region next` in an addon's `enUS.lua`. Needs the PR and its
`release:*` label first; `next` must never merge.

> Needs `wbt` v1.9.0+; without it, stop after step 1 and say `next` is pending.

1. Read the label:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" labels <pr-number>
```

2. `release` is `minor`, `patch` or `major` → resolve (next version = latest tag plus that bump),
   once per `addons[].localeDir` that has an `enUS.lua`; all resolve to the same version.

```bash
wbt locale resolve --dir <localeDir> --bump <release>
```

3. `release` is `none` or empty → do not guess a version; report that the PR needs a publishing
   type or the keys must wait.
4. Confirm no `--#region next` remains in any of those directories; if one does, stop and
   report it. `wbt locale resolve --check` also takes one `--dir` per run. Then stage each
   directory, run `/wow-dev:run-checks`, commit, push:

```bash
git add <localeDir> && git diff --cached --stat
```

   Stage only those `localeDir`s; never `commit -a`. Commit with a `chore:` subject (never
   `locale:`), and the trailer only when `ships` says so:

```
chore: resolve the locale next region to <version>
```

   Then `git push`.

Leftover `next` is not blocked in every repo: REFERENCE.md §Locale checks.

## Before merging

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" labels <pr-number>
```

- `rebaseValid:false` → squash merge only.
- `mismatchSuspected:true` → title and commits disagree on release type; fix first.
- Mark a draft ready (`gh pr ready <pr-number>`) once review and CI are clean; ask the owner first.

## Stale worktrees

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/worktrees.py" sweep
```

- Dry run; read each row's reason (REFERENCE.md §worktree-sweep). `--apply` only with the owner's OK.

## Hook gates

`guard_commit.py` blocks unsafe commits, PRs and pushes. A block names its rule; the rules:
REFERENCE.md §Hook gates.
