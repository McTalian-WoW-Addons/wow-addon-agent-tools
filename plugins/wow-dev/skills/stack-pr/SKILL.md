---
name: stack-pr
description: Split a finished branch into stacked draft PRs with gh stack, one per player-visible release note — propose units, confirm with the owner, build the branches, check the tree, write titles and bodies. Trigger on /wow-dev:stack-pr, "split this branch into stacked PRs", or "stack this branch". Start only when the user asks; never to open a single PR.
---

# /wow-dev:stack-pr — one stacked PR per release note

Needs the `gh stack` extension and a finished, committed branch on top of the latest base.
Types, titles and bodies: `/wow-dev:git-workflow`.

## 1. List the commits

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/stack.py" commits --json
```

`--source <branch>` and `--base <branch>` default to the current branch and `main`.

## 2. Propose units

Read each commit's diff, not only its subject.

- One unit per player-visible note. Commits that end as one fix or feature are one unit; separate notes are separate units.
- A commit that is not player-facing is usually its own unit. It travels with a unit only when that unit needs it.
- Units are whole commits. A commit that mixes two notes: flag it, say what it mixes, and let the owner decide.
- Order bottom to top, so a unit sits above every unit it needs.

## 3. Confirm

Show the units, bottom first: title, commits, and any flagged commit. Stop until the owner confirms
or regroups. Create nothing before that.

## 4. Write the plan

In a new directory outside the repo, write one body file per unit and `plan.json`:

```json
{"base": "main", "source": "<branch>", "sourceSha": "<from step 1>",
 "units": [{"slug": "short-name", "title": "feat: ...", "bodyFile": "short-name.md", "commits": ["<sha>"]}]}
```

- Each body is the squash message: the repo's PR template headings, final text about that unit
  only, ending with the session's attribution line.
- `Closes #N` only in the unit that completes the issue.

## 5. Build

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/stack.py" build --plan <dir>/plan.json
```

- On an ordering conflict or a tree mismatch, report it and regroup with the owner. Never resolve it by editing commits or branches.
- Run `/wow-dev:run-checks` only where the owner asks; CI checks each PR.

## 6. Submit

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/stack.py" submit --plan <dir>/plan.json
```

Pushes the unit branches without force or tags, opens drafts, links the stack, reads back each PR.

- Success is only the `verified` line. Otherwise report the script's message; running it again is safe.
- A title, body or base that differs is reported, never overwritten. Ask the owner whether to change
  the PR or the plan's body file.
- After part of a stack is pushed, rerun `submit` with the source unchanged, even if the base moved.
- Do not run `gh stack submit` or `sync`: they rewrite bodies or force-push.
- Never merge, and never mark a PR ready.

## Rate limits

A `rate limit hit` error: stop, report its reset time. Never retry or write via `gh api`.

## Report

The PR numbers bottom first, each with its title. Review each with `/wow-dev:review-pr <n>`.
Fixes that belong in a lower PR and a whole-stack review are not covered.
