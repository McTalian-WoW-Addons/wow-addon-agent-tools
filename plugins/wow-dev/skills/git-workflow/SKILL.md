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

A commit authored by Claude ends with the `Co-Authored-By` trailer from the session's attribution.

## Squash vs rebase

Decide before the first commit; it sets which messages must parse.

- Rebase merge for a multi-commit branch: every commit must pass:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" lint-commits origin/main..HEAD
```

- Squash merge: only the PR title must pass `lint-title`.
- Before pushing a rebase branch, autosquash `fixup!`/`wip` commits:

```bash
git rebase -i --autosquash origin/main
```

## Open PR

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" create --title "<title>" --body-file <file>
```

- PRs open as drafts (`create` adds `--draft`; `--ready` opts out).
- Body follows `.github/pull_request_template.md` headings.
- No test counts or pass/fail results that CI enforces.
- `Closes #N` goes in the body only, never the title.
- Use `--body-file`, never inline `--body`; never `gh pr comment --edit-last`.

## Resolve the locale placeholder

Only when the diff adds keys under `--#region next` in an addon's `enUS.lua`. Needs the PR and its
`release:*` label first; `next` must never merge.

> Needs `wbt` v1.9.0+ (`wbt locale resolve`); without it, stop after step 1 and say `next` is pending.

1. Read the label:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" labels <pr-number>
```

2. `release` is `minor`, `patch` or `major` → resolve (next version = latest tag plus that bump),
   once per `addons[].localeDir` that has an `enUS.lua`; all resolve to the same version.

```bash
wbt locale resolve --dir <localeDir> --bump <release>
```

3. `release` is `none` or empty → no version to name; do not guess. Report that the PR needs a
   publishing type or the keys must wait.
4. Confirm no `--#region next` remains in any of those directories; if one does, stop and
   report it. `wbt locale resolve --check` also takes one `--dir` per run. Run
   `/wow-dev:run-checks`, then stage those `localeDir` paths, commit and push in one call
   (a `chore:` subject, never `locale:`; the second `-m` is the `## Message format` trailer):

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/pr.py" commit-push -m "chore: resolve the locale next region to <version>" -m "<trailer>" <localeDir>...
```

   `commit-push` stages only the named paths, never force-pushes, and the guard judges its
   commit and push (REFERENCE.md §Hook gates).

Hooks and CI do not block a leftover `next` in every repo: REFERENCE.md §Locale checks.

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

- Dry run; read each row's reason (REFERENCE.md §worktree-sweep).
- `--apply` only with the owner's OK.

## Hook gates

`guard_commit.py` blocks a commit on `main`, with `--no-verify`, over untracked or unchecked
packaged files, with a publishing type and no packaged file, or with staging in the same
command; and a PR without `--draft`, a bad title, an amend of a published commit or a force
push over `main`. A block names its rule; the rules: REFERENCE.md §Hook gates.
