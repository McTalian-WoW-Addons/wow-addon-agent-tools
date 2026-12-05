---
name: add-roster-agent
description: Add, rename or remove a wow-dev plugin agent and keep its four registration places in agreement — the agent file, its ROSTER.md row, AGENT_ROSTER_NAMES in doclint.py and any workflow agentType literal — then record the decision and run the repo checks. Trigger on /wow-dev:add-roster-agent <name> <section>, or "add an agent to the roster", "rename an agent", "remove an agent".
argument-hint: <name> <section> | rename <old> <new> | remove <name>
disable-model-invocation: true
---

# /wow-dev:add-roster-agent — register a plugin agent

Run from the root of a `wow-addon-agent-tools` checkout, on a branch. Stop if
`plugins/wow-dev/ROSTER.md` is absent. Edit the checkout, never `${CLAUDE_PLUGIN_ROOT}`.
Paths below are relative to `plugins/wow-dev/` unless they start with `docs/`.

| Request | Arguments | Go to |
|---|---|---|
| add | `<name> <section>` | Stages 1–6 |
| rename | `rename <old> <new>` | Stage 7 |
| remove | `remove <name>` | Stage 7 |

## Stage 1 — name and section

1. Pick the `ROSTER.md` section: Researchers, Planners, Implementers, Reviewers, Verifiers.
   Create a missing section as an H2, keeping that order.
2. Pick a kebab-case name ending in the role (`-researcher`, `-reviewer`, `-author`, …).
3. Stop if `agents/<name>.md` exists or `wow-dev:<name>` is already in `ROSTER.md`.

## Stage 2 — agent file

Copy the nearest sibling agent in that section (`ROSTER.md`) to `agents/<name>.md`;
with an empty section, copy the closest role elsewhere. Keep its body structure.

| Frontmatter, in this order | Rule |
|---|---|
| `name` | equals the file stem |
| `description` | 250–470 characters: input, what it returns, when to spawn it |
| `tools` | the minimum; `Edit`, `Write` only for implementers |
| `model` | `haiku`, `sonnet`, `opus` or `inherit`; never a full model ID |
| `effort` | `low`, `medium`, `high`, `xhigh` or `max` |

File budget: 4096 bytes.

## Stage 3 — roster row

Add one row to `ROSTER.md` in the section's existing format. The name opens the row.

| Section | Row format |
|---|---|
| Researchers, Planners | ``- `wow-dev:<name>` — given <input>, returns <output>.`` |
| Implementers | table row: owner, owned paths, self-check, boundary reviewer; no path overlap |
| Reviewers | ``- `wow-dev:<name>` — <trigger paths or condition>.`` |
| Verifiers | numbered item: ``N. `wow-dev:<name>` — <when>.`` |

A new Planners section uses the Researchers format. An agent has exactly one row; a
boundary-reviewer cell is a reference, so a boundary reviewer also needs its own
Reviewers row. `ROSTER.md` budget: 4096 bytes.

## Stage 4 — doclint names

Add `<name>` to `AGENT_ROSTER_NAMES` in `scripts/doclint.py`.

## Stage 5 — decision record

Add an entry to `docs/decisions.md`, above `## Displaced rationale`: the agent's role, its
model and effort choice, and the alternative rejected. Its letter is the one after the
highest in use, counting entries that open PRs add (`gh pr list`, `gh pr diff <n>`); never
fill a gap.

## Stage 6 — wire and check

1. A workflow that dispatches the agent uses the literal `agentType: 'wow-dev:<name>'`.
2. A skill that dispatches it cites `${CLAUDE_PLUGIN_ROOT}/ROSTER.md` §<section>.
3. Run:

```bash
make test lint validate
```

Stop on red and fix before committing.

Commit and PR type: this repo types by release impact on `plugins/wow-dev/`. This overrides
the packaged-dir rule of `/wow-dev:git-workflow` (this repo has no addon dir).

| Change | Type |
|---|---|
| add an agent | `feat:` |
| rename or remove an agent | `feat!:` (callers of the old name break) |

## Stage 7 — rename or remove

Undo or rewrite the same four places in reverse order:

1. Every `*.workflow.js` `agentType` literal.
2. `AGENT_ROSTER_NAMES`.
3. The `ROSTER.md` row and every reference to it (boundary-reviewer cells included).
4. `agents/<name>.md` (rename: move it and change `name`).

Record the change in `docs/decisions.md`; leave earlier entries as written. Find leftover
references, then run Stage 6's checks:

```bash
git grep -n "<old-name>" -- plugins README.md docs/contract.md
```
