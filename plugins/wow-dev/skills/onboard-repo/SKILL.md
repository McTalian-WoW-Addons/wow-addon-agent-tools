---
name: onboard-repo
description: Bring a McTalian addon or tool repo onto the wow-dev plugin — write .claude/settings.json, generate a ≤2KB CLAUDE.md with the contract headings from the detected profile, scaffold docs/agent/conventions.md, add gitignore entries, and verify discovery. Trigger on /wow-dev:onboard-repo, or "enable the plugin here", "set up Claude tooling for this repo".
disable-model-invocation: true
---

# /wow-dev:onboard-repo — enable the plugin in a repo

## 1. Profile

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/repo_profile.py" --json
```

Use `kind`, `addonDir`, `addons`, `has.*`, and `makeTargets` from the output for every later step.
Several `addons` entries: `addonDir` must be the core; if it is not, set `addonDir` in
`.claude/repo.json`. Report every `warnings` line.

## 2. Settings

```bash
mkdir -p .claude
cp "${CLAUDE_PLUGIN_ROOT}/skills/onboard-repo/templates/settings.json" .claude/settings.json
```

If `.claude/settings.json` already exists, merge the `extraKnownMarketplaces` and
`enabledPlugins` keys into it instead of overwriting the file.

## 3. CLAUDE.md

Fill `${CLAUDE_PLUGIN_ROOT}/skills/onboard-repo/templates/CLAUDE.md.tmpl` from the
profile and write the result to `CLAUDE.md` at repo root:

- `{{description}}` — the first paragraph of `README.md`.
- `## Commands` — only targets absent from the shared default set (`make help`,
  `/wow-dev:run-checks`); ≤8 lines.
- `## Conventions` — copy the bullets of an existing `CLAUDE.md` if one exists,
  otherwise write 3 seed bullets from the profile's `has.*`; keep the closing
  `Full list: docs/agent/conventions.md.` line.
- `## Docs` — one bullet per file under `docs/**.md` and `.github/docs/**.md` that
  already exists, `path — when to read`; ≤8 bullets.

If a `CLAUDE.md` already exists at repo root: move any rationale sentences out to
`docs/agent/decisions.md`, move its convention bullets to `docs/agent/conventions.md`
(§4), then overwrite `CLAUDE.md` with the template output above — never keep the old
structure alongside the new one.

## 4. Conventions

Every onboarded repo gets `docs/agent/conventions.md`; step 3 points to it. Fill
`${CLAUDE_PLUGIN_ROOT}/skills/onboard-repo/templates/conventions.md.tmpl` and write it there:

- Always: `Structure`, `Testing`, `Packaging`.
- `WoW API` and `Strings`: only when the repo has Lua source; delete both headings otherwise.
- Other headings the repo needs are allowed (`Scripts`, `Consumer contract`).
- Bullets: imperative, ≤160 chars, ≤4096 B in all. Take them from what the repo already
  enforces — `docs/decisions/`, lint rules, CI workflows, README — not from `has.*` alone.
  Skip a heading with no sourced bullet, except that every repo keeps `Structure`.
- Ask the owner whether consumers rely on a contract (file layout, output schema, command
  names) worth documenting. Yes: add its bullets under `Consumer contract`. No: add none.

## 5. Verification doc

Only when the profile's `verify` is not null. Fill
`${CLAUDE_PLUGIN_ROOT}/skills/onboard-repo/templates/verification.md.tmpl` and write it to
`verify.doc` (`docs/agent/verification.md` when null). Keep an existing file.

| Placeholder | Fill with |
| --- | --- |
| `{{command}}`, `{{suite}}` | `verify.command`, `verify.suite` |
| `{{full}}`, `{{list}}`, `{{noReload}}` | `verify.full`, `.list`, `.noReload`; null: `all`, `list`, `noreload` |
| `{{also_read}}` | `verify.alsoRead` joined with commas; empty: `none` |
| `{{how_it_ends}}` | `reload-click`: `a click on the **Reload** button`; `reload-typed`: `a typed /reload`, and delete the `{{noReload}}` row |
| `{{what_it_runs}}` | one sentence naming the steps in `verify.stepsFile` |
| `{{core_covers}}` | what the `core` steps there check |
| `{{tag}}`, `{{tag_covers}}` | one row per other tag there except `recent`; none: delete the row |
| `{{known_limit}}` | what no step can check on some flavor; none known: delete the line |

No `{{` may remain. A profile error on `verify` is fixed in `.claude/repo.json` first.

## 6. Gitignore

Append these two lines to `.gitignore` before any check runs and writes a record:

```
.claude/worktrees/
.claude/.last-checks.json
```

## 7. Verify

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/doclint.py" --root "${CLAUDE_PROJECT_DIR}"
wc -c CLAUDE.md
```

`doclint.py` must exit clean; `wc -c` must read ≤2048.

Install the plugin for this user — `.claude/settings.json` registers the marketplace
but does not install anything for anyone:

```bash
claude plugin install wow-dev@mctalian-wow-addons
```

A teammate cloning this repo runs the same install command once. Local development
against an unpublished clone uses
`claude plugin marketplace add <path-to-clone> --scope user` in place of the GitHub
marketplace add.

Then confirm discovery:

```bash
claude -p "List every skill name available. One per line." --output-format text
```

The output must contain `wow-dev:run-checks`.

## 8. Commit

```
chore: enable wow-dev plugin
```

Commit and open the change via `/wow-dev:git-workflow`.
