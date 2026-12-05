# Per-repo context contract

Consumers: **S** = plugin scripts, **M** = model via skills/agents.

| File | Required | Reader | Content |
|---|---|---|---|
| `Makefile` | yes (addon/lib/go-tool) | S | Target names are the capability signal: `test`, `all_checks`, `i18n_check`, `toc_check`, `check_untracked_files`, `build`, `dev`. Only targets that exist are run. |
| `<Addon>/<Addon>.toc` | addon kind | S | `## Interface:` → flavors. Dir name → `addonDir`. Every top-level `<Name>/` holding `<Name>/<Name>.toc` is an addon; see Several addon folders. |
| `.busted` | if tests | S | `has.tests` = `.busted` exists **or** (a top-level `*_spec/` directory exists and the Makefile has a `test` target). The first `*_spec/` directory found (sorted) also supplies `specDir` when no addon-specific spec dir applies. |
| `<Addon>/locale/enUS.lua` | if i18n | S | presence in any addon folder → `has.i18n`; `--#region` blocks → `i18n.py` |
| `./trunk` or `.trunk/trunk.yaml` | if lint | S | presence → `has.trunk` |
| `.github/workflows/*.yml` | if CI | S | `uses: McTalian-WoW-Addons/wow-build-tools/.github/workflows/<name>.yml` → `ci.{prChecks,releaseChecks,ci,tocUpdater}` |
| `go.mod` | go-tool | S | kind = `go-tool`; `guardPaths` default `cmd/ internal/ go.mod go.sum` |
| `.claude/repo.json` | optional | S | Override keys only: `kind`, `addonDir`, `checks` (ordered shell commands replacing detection), `guardPaths` (globs that require checks before commit), `localeVersionStyle` (`"v"` or `""`), `skipChecks` (names to drop, e.g. `all_checks`). Unknown keys are an error. |
| `.claude/settings.json` | yes | harness | `extraKnownMarketplaces` + `enabledPlugins` block (verbatim from `onboard-repo/templates/settings.json`). |
| `CLAUDE.md` | yes | M | ≤2048 B. Required H2s in order: `## Commands` (only commands that differ from `make help`/plugin defaults, ≤8 lines), `## Conventions` (≤8 imperative one-liners; last line `Full list: docs/agent/conventions.md`), `## Docs` (bullet list `path — when to read`, ≤8 bullets). Optional first line: one-sentence description. No other H2s. |
| `docs/agent/conventions.md` | yes when repo has Lua source | M | ≤4096 B. H1 + flat bullet list of imperative rules, each ≤160 chars, grouped under H2s `Structure`, `WoW API`, `Strings`, `Testing`, `Packaging`. Read by `lua-feature-builder`, `spec-author`, `lua-convention-reviewer`. |
| `docs/agent/decisions.md` | optional | humans | Free-form rationale. Never cited by a skill or agent. |

`repo_profile.py` output schema (all readers depend on these keys):
```json
{"root":"/abs","kind":"addon|lib|go-tool|unknown","addonDir":"RPGLootFeed|null",
 "toc":"RPGLootFeed/RPGLootFeed.toc|null","specDir":"RPGLootFeed_spec|null","localeDir":"RPGLootFeed/locale|null",
 "addons":[{"name":"RPGLootFeed","dir":"RPGLootFeed","toc":"RPGLootFeed/RPGLootFeed.toc","specDir":"RPGLootFeed_spec",
            "localeDir":"RPGLootFeed/locale","interfaces":[11509,20506,50504,120100]}],
 "interfaces":[11509,20506,50504,120100],
 "flavors":[{"interface":11509,"name":"classic_era","ref":"classic_era","product":"wow_classic_era"},
            {"interface":20506,"name":"tbc_anniversary","ref":"origin/classic_anniversary","product":"wow_anniversary"},
            {"interface":50504,"name":"mop_classic","ref":"classic","product":"wow_classic"},
            {"interface":120100,"name":"retail","ref":"live","product":"wow"}],
 "makeTargets":["all_checks","test","toc_check","..."],
 "has":{"tests":true,"i18n":true,"trunk":true,"tocCheck":true,"untrackedCheck":true,"allChecks":true,"wbtBinary":true},
 "ci":{"prChecks":true,"releaseChecks":true,"ci":true,"tocUpdater":true},
 "checks":[{"name":"test","cmd":"make test"},{"name":"i18n","cmd":"make all_checks"},{"name":"toc","cmd":"make toc_check"},
           {"name":"untracked","cmd":"make check_untracked_files"},{"name":"trunk","cmd":"./trunk check --no-fix"}],
 "guardPaths":["RPGLootFeed/"],"localeVersionStyle":"","warnings":[],"overrides":{}}
```
Flavor table (owned by `_common.py`, single source): interface `16xxx`→`forever`/`origin/forever`/`wow_classic_beta` (provisional product; checked before `1xxxx`); `1xxxx`→`classic_era`/`classic_era`/`wow_classic_era`; `2xxxx`→`tbc_anniversary`/`origin/classic_anniversary`/`wow_anniversary`; `5xxxx`→`mop_classic`/`classic`/`wow_classic`; `11xxxx|12xxxx`→`retail`/`live`/`wow`; other bands → `name:"unknown-<n>"`, `ref:null`. Each entry also carries `folder`, the game install directory under the WoW root (`_forever_`, `_classic_era_`, `_anniversary_`, `_classic_`, `_retail_`), used by `deck.py`. Check order when detected: `test` → `all_checks` (else `i18n_check`) → `toc_check` → `check_untracked_files` → `./trunk check --no-fix`; go-tool: `make test` → `./trunk check --no-fix`.

## Several addon folders

An addon folder is any top-level `<Name>/` holding `<Name>/<Name>.toc`; folder names are otherwise free. Its specs are the sibling `<Name>_spec/` and its strings `<Name>/locale/`.

- `addons` lists every addon folder, core first; it is `[]` for other kinds. The core is the first name in sorted order; when a module sorts before it, set `addonDir` in `.claude/repo.json` to the core's folder.
- `addonDir`, `toc`, `specDir`, `localeDir`, `interfaces` and `flavors` describe the core only.
- `guardPaths` defaults to one `<dir>/` per addon; a `guardPaths` override replaces the whole list.
- `warnings` (also printed to stderr by `repo_profile.py`) names a module whose toc lists an interface the core's does not.
- `i18n.py add|translations|regions` take `--addon <name>`, default the core.

## Device contract (`deck.py`)

Settings come from `<repo>/.env` and the environment: `DECK_HOST` (ssh target, required), `DECK_WOW_DIR` (game root relative to the remote home, default `World of Warcraft`), `DECK_ACCOUNT` (WTF account folder; detected when exactly one exists), `DECK_BUILD_TARGET` (make target that builds the addon, default `dev`), `DECK_LOG_PATH` (see Saved addon log; no default). `DECK_LOCAL_ROOT` replaces ssh with a local directory and is for tests.

Saved test results live at `<DB>.global.testResults[<suite>]`, where `<DB>` is the first `## SavedVariables:` name in the core addon TOC. `deploy` builds once, requires `.release/<Name>/` for every `addons` entry before syncing any, and syncs each; `status` reports every addon's installed version:

```
{"successes": 12, "failures": 0, "failed": ["name: expected X, got Y"], "notes": ["diagnostic line"],
 "time": "2026-11-28 09:40:30", "addonVersion": "v1.2.3", "interface": 11509}
```

A suite that only records notes omits `successes` and `failures`. `deck.py results` exits 1 when any suite has `failures > 0`; `deck.py bugs` exits 1 when BugGrabber saved an error naming any addon folder (or `--match`); `deck.py matrix` combines both over every installed flavor.

### Saved addon log (`deck.py log`)

An addon that keeps a log in its saved variables stores a list of entries at a dotted path under `<DB>`, named by `DECK_LOG_PATH` or `--path` (RPGLootFeed: `global.logger`). Entries are free-form; `--match` searches each one flattened to `key=value` pairs (nested keys dotted). `--since` reads the `timestamp` key (`--time-field` names another): epoch seconds, or an ISO-like date string, taken as the device's local time (its current UTC offset) when it names no zone. Entries with no readable time are kept. `--limit` shows the newest 80 (0 for all).

The output says when the file was written and warns when the client is running, when the file predates `--since`, or when nothing matched and the log starts after `--since`. Exit 0 once the log is read, matched or not; 1 when the file or table is missing. An empty result is not proof: a crash or alt-F4 never writes the file, and an addon may save secret values as placeholders.
