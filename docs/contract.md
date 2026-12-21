# Per-repo context contract

Consumers: **S** = plugin scripts, **M** = model via skills/agents.

| File | Required | Reader | Content |
|---|---|---|---|
| `Makefile` | yes (addon/lib/go-tool) | S | Target names are the capability signal: `test`, `all_checks`, `i18n_check`, `toc_check`, `check_untracked_files`, `build`, `dev`. Only targets that exist are run. A check is `NOT RUN`, not `FAIL`, when its command exits 127, or `make` exits 2 and reports `Error 127`; any other `***` line on stderr, a parent make's `Error 2` included, keeps it `FAIL`; a script that tests for its own tools exits 127 to be read that way. |
| `<Addon>/<Addon>.toc` | addon kind | S | `## Interface:` → flavors. Dir name → `addonDir`. Every top-level `<Name>/` holding `<Name>/<Name>.toc` is an addon; see Several addon folders. |
| `.busted` | if tests | S | `has.tests` = `.busted` exists **or** (a top-level `*_spec/` directory exists and the Makefile has a `test` target). The first `*_spec/` directory found (sorted) also supplies `specDir` when no addon-specific spec dir applies. |
| `<Addon>/locale/enUS.lua` | if i18n | S | presence in any addon folder → `has.i18n`; `--#region` blocks → `i18n.py` |
| `./trunk` or `.trunk/trunk.yaml` | if lint | S | presence → `has.trunk` |
| `.github/workflows/*.yml` | if CI | S | `uses: McTalian-WoW-Addons/wow-build-tools/.github/workflows/<name>.yml` → `ci.{prChecks,releaseChecks,ci,tocUpdater}` |
| `<Addon>/GameTesting/` | if in-game tests | S | folder in the core addon → `has.ingameTests` |
| `go.mod` | go-tool | S | kind = `go-tool`; `guardPaths` default `cmd/ internal/ go.mod go.sum` |
| `.claude/repo.json` | optional | S | Override keys only: `kind`, `addonDir`, `specDir` (spec folder, when not `*_spec/` or `spec/`), `flavors` (interface numbers, e.g. `[11509, 120100]`, expanded like toc interfaces; for a repo with no toc), `checks` (ordered shell commands replacing detection), `guardPaths` (globs that require checks before commit), `localeVersionStyle` (`"v"` or `""`), `skipChecks` (names to drop, e.g. `all_checks`), `verify` (the one-command in-game check; see Verify contract). Unknown keys are an error. |
| `.claude/settings.json` | yes | harness | `extraKnownMarketplaces` + `enabledPlugins` block (verbatim from `onboard-repo/templates/settings.json`). |
| `CLAUDE.md` | yes | M | ≤2048 B. Required H2s in order: `## Commands` (only commands that differ from `make help`/plugin defaults, ≤8 lines), `## Conventions` (≤8 imperative one-liners; last line `Full list: docs/agent/conventions.md`), `## Docs` (bullet list `path — when to read`, ≤8 bullets). Optional first line: one-sentence description. No other H2s. |
| `docs/agent/conventions.md` | yes, every onboarded repo | M | ≤4096 B. H1 + flat bullet list of imperative rules, each ≤160 chars, under H2s. Always `Structure`, `Testing`, `Packaging`; only with Lua source `WoW API`, `Strings`; a repo may add its own (`Scripts`, `Consumer contract`). Read by `lua-feature-builder`, `spec-author`, `lua-convention-reviewer`. |
| `docs/agent/verification.md` | with a verify command | M | What the in-game run covers; see Verify contract. |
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
 "has":{"tests":true,"i18n":true,"trunk":true,"tocCheck":true,"untrackedCheck":true,"allChecks":true,"wbtBinary":true,"ingameTests":true},
 "ci":{"prChecks":true,"releaseChecks":true,"ci":true,"tocUpdater":true},
 "checks":[{"name":"test","cmd":"make test"},{"name":"i18n","cmd":"make all_checks"},{"name":"toc","cmd":"make toc_check"},
           {"name":"untracked","cmd":"make check_untracked_files"},{"name":"trunk","cmd":"./trunk check --no-fix"}],
 "guardPaths":["RPGLootFeed/"],"localeVersionStyle":"",
 "verify":{"command":"/rlf verify","suite":"Verify","alsoRead":["Smoke Test","Smoke Test: Items","Integration Test"],
           "full":"all","list":"list","noReload":"noreload","endsWith":"reload-click",
           "stepsFile":"RPGLootFeed/GameTesting/VerifyAll.lua","doc":"docs/agent/verification.md"},
 "warnings":[],"overrides":{}}
```
Flavor table (owned by `_common.py`, single source): interface `16xxx`→`forever`/`origin/forever`/`wow_classic_beta` (provisional product; checked before `1xxxx`); `1xxxx`→`classic_era`/`classic_era`/`wow_classic_era`; `2xxxx`→`tbc_anniversary`/`origin/classic_anniversary`/`wow_anniversary`; `5xxxx`→`mop_classic`/`classic`/`wow_classic`; `11xxxx|12xxxx`→`retail`/`live`/`wow`; other bands → `name:"unknown-<n>"`, `ref:null`. Each entry also carries `folder`, the game install directory under the WoW root (`_forever_`, `_classic_era_`, `_anniversary_`, `_classic_`, `_retail_`), used by `deck.py`. Check order when detected: `test` → `all_checks` (else `i18n_check`) → `toc_check` → `check_untracked_files` → `./trunk check --no-fix`; go-tool: `make test` → `./trunk check --no-fix`.

## Several addon folders

An addon folder is any top-level `<Name>/` holding `<Name>/<Name>.toc`; folder names are otherwise free. Its specs are the sibling `<Name>_spec/` and its strings `<Name>/locale/`.

- `addons` lists every addon folder, core first; it is `[]` for other kinds. The core is the first name in sorted order; when a module sorts before it, set `addonDir` in `.claude/repo.json` to the core's folder.
- `addonDir`, `toc`, `specDir`, `localeDir`, `interfaces` and `flavors` describe the core only.
- `guardPaths` defaults to one `<dir>/` per addon; a `guardPaths` override replaces the whole list.
- `warnings` (also printed to stderr by `repo_profile.py`) names a module whose toc lists an interface the core's does not.
- `i18n.py add|translations|regions` take `--addon <name>`, default the core.

## Library repos

A library has no toc. With `kind` `lib` (detected, or set by the `kind` override), a top-level `<Name>/` holding `<Name>/<Name>.lua` or `<Name>/lib.xml` and no `<Name>.toc` is the library folder. Spec and embeds-style folders (`Libs`, `lib`, `libraries`, `embeds`, `vendor`, `external`, `tools`, `scripts`, any case) never qualify. The folder named like the repo directory or the `.pkgmeta` `package-as` wins; else a lone candidate; else `addonDir` is null. An `addonDir` override picks one existing top-level folder by its exact name (not hidden, not a spec folder, not a symlink, not a path), an embeds-named one included, and sets `guardPaths` and the `addons` entry for it; anything else is a `USAGE` error. In a repo with a toc the override works as before.

- `addonDir` is that folder, `guardPaths` is `["<Name>/"]`, and `addons` has one entry with `toc` and `localeDir` null and `interfaces` `[]`. `toc`, `localeDir` and `has.i18n` stay empty.
- `specDir` is the first `*_spec/` folder, else a plain `spec/`; `specDir` in `.claude/repo.json` overrides it and must be an existing folder written plainly: `spec` and `spec/unit` pass; `.`, `spec/`, `./spec`, `..`, absolute, empty and NUL forms fail, as does any path with a symlink in it. A failure exits `USAGE` naming the value.
- A lib repo declares `flavors` in `.claude/repo.json`, because nothing derives them; the list is non-empty and holds known interface numbers only (an unknown one is an error, for a repo of any kind, not only a library). Declare at least two distinct flavors: `flavor-compat-reviewer` stops below two, and the review `flavors>=2` condition fails.
- `lua-convention-reviewer` runs once `<Name>/` and `specDir` are set; its globs read the `addons` entry.
- Once `addonDir` or `flavors` is set, `report.py` reports `inGame` true, so review-pr runs its in-game stage for the repo.
- `docs/agent/conventions.md` in the lib repo states what differs from an addon: no namespace header, no locale table, no toc.

```json
{"flavors": [11509, 20506, 50504, 120100]}
```

## Verify contract

A repo declares its one-command in-game check with the `verify` key of `.claude/repo.json`; tools read the command from the profile.

```json
{"verify":{"command":"/rlf verify","suite":"Verify","alsoRead":["Smoke Test","Smoke Test: Items","Integration Test"],
           "full":"all","list":"list","noReload":"noreload","endsWith":"reload-click",
           "stepsFile":"RPGLootFeed/GameTesting/VerifyAll.lua","doc":"docs/agent/verification.md"}}
```

| Sub-key | Required | Value | Meaning |
|---|---|---|---|
| `command` | yes | string starting with `/` | the slash command the user types |
| `suite` | yes | non-empty string | the saved suite the run writes |
| `endsWith` | yes | `reload-click` or `reload-typed` | how the run ends: a click on the reload button, or a typed `/reload` |
| `stepsFile` | yes | repo-relative path of an existing file inside the repo | where the steps are registered |
| `alsoRead` | no | list of suite names | other suites to read after the run |
| `full` | no | any non-empty string | the repo's word that runs every step |
| `list` | no | any non-empty string | the repo's word that prints the steps and runs nothing |
| `noReload` | no | any non-empty string | the repo's word that ends the run without the reload prompt |
| `doc` | no | non-empty string | path of the repo's verification doc |

`full`, `list` and `noReload` are free strings: the profile does not restrict them to the `NewVerify` words below.

Unknown sub-keys are an error. The profile's `verify` is `null` without the key; with it, every sub-key is present, an omitted string as `null` and an omitted `alsoRead` as `[]`.

`NewVerify` and the library's reload button are in LibGameTest-1.0 from `MINOR` 4. The how-to shipped with the plugin is `plugins/wow-dev/skills/ingame-tests/VERIFY.md`; a change to this section changes it too.

A repo meets the contract when:

- the dev build target passes `--force-alpha`;
- one slash command with the `all` word runs every scripted step on the current client with nobody playing: a LibGameTest `NewVerify` with words `list`, `all`, tags and `noreload`, reporting mistyped tags; with no words it runs only the steps tagged `core` or `recent`;
- the run saves `selection` on the suite entry (see Device contract), and every assertion is in `cases`;
- each step's errors are caught and the run continues; every changed setting is restored through undo; a client lacking an item, API or atlas gives `ctx:skip`, never a failure;
- the run ends in a reload: a click on the library's own button, or `/reload` after `noreload`;
- `addonVersion` names the commit (a `-g<sha7>` suffix from the build tool);
- results hold no personal data;
- `docs/agent/verification.md` exists: what the command runs, its tags, known limits, and that results are recorded on the PR.

A PR's plan and results live in its one verify comment, filled by `/wow-dev:flavor-verify --pr <n>` and `/wow-dev:review-pr <n>`.

## Device contract (`deck.py`)

Settings come from `<repo>/.env` and the environment, which wins; a linked worktree without a `.env` reads the main checkout's, and `status --json` names the file read as `envFile`. The `.env` it would read, in the worktree or the main checkout, is refused before anything connects when git tracks it or the file it links to. The keys: `DECK_HOST` (ssh target, required), `DECK_WOW_DIR` (game root relative to the remote home, default `World of Warcraft`), `DECK_ACCOUNT` (WTF account folder; detected when exactly one exists), `DECK_BUILD_TARGET` (make target that builds the addon, default `dev`), `DECK_LOG_PATH` (see Saved addon log; no default). `DECK_LOCAL_ROOT` replaces ssh with a local directory and is for tests.

Over ssh, `deck.py` names the real cause and exits with its own code: 3 when ssh itself fails (exit 255), 4 when a remote command fails other than `pgrep` finding nothing or `cat` finding no file, 5 when a saved-variables file is read but is not valid Lua (for example truncated). "Client not running" and "no saved variables" are reported only when the command succeeded and said so.

Saved test results live at `<DB>.global.testResults[<suite>]`, where `<DB>` is the first `## SavedVariables:` name in the core addon TOC. `deploy` refuses a fork PR's tree unless the owner approved building it; otherwise it builds once, requires `.release/<Name>/` for every `addons` entry before syncing any, and syncs each; `status` reports every addon's installed version:

```
{"successes": 12, "failures": 0, "failed": ["name: expected X, got Y"], "notes": ["diagnostic line"],
 "time": "2026-11-28 09:40:30", "addonVersion": "v1.2.3", "interface": 11509}
```

A suite may also hold these keys:

| Key | Shape | Meaning |
|---|---|---|
| `running` | `true` or absent | set while a run is in progress; still `true` after a reload means the run stopped part way |
| `cases` | `[{section,name,ok,detail,skip?}]` | one entry per assertion; a skipped case omits `ok`, gives the reason in `skip` and is not a failure |
| `selection` | `{words,tags,ran[],notRun[],skipped[{name,reason}],errored[{name,error}],timedOut[]}` | verify suite only: what was typed and what happened to each step |

A suite that only records notes omits `successes` and `failures`. `deck.py results` exits 1 when any suite has `failures > 0`; `deck.py bugs` exits 1 when BugGrabber saved an error naming any addon folder (or `--match`); `deck.py matrix` combines both over every installed flavor; `results --json` passes `running`, `cases` and `selection` through. Neither checks the build or whether a run finished: `check` does.

### Grading against a plan (`deck.py check`)

`check --plan FILE [--flavors a,b] [--expect-sha S] [--since ISO]` grades saved results against a verification plan (schema 1). Flavors default to those the plan requires, the commit to the plan's `sha`. It prints `{"pr","sha","since","flavors":[{flavor,installed,installedVersion,fresh,suites,scenarios,bugs,ok,reasons}],"ok"}` and exits 0 when ok, 1 when not, 2 for an unreadable or invalid plan. A plan names flavors canonically (`retail`, not the folder `_retail_`); any other name makes it invalid.

A flavor is ok when `reasons` is empty:

- the installed version carries `-g<sha7>` of the expected commit;
- when the plan requires it, at least one scenario lists it;
- the plan's suite, its `alsoRead` suites and each scripted scenario's suite have status `pass`. Others: `missing`; `partial` (still `running`, or a verify or scripted suite with no counts); `stale` (saved by a version other than the installed one, or not of the commit, or with `--since` its run did not start since then: `timestamp`, else `time` as the device's local time, and neither readable counts as stale); `fail` (`failures > 0`);
- every `scripted` scenario is `pass`; `skipped` is also accepted on a flavor the plan does not require;
- BugGrabber's saved variables are readable and hold no error naming a repo addon since `--since` (without it, every saved error counts).

A scripted scenario takes the worst of its cases, matched by exact name: `fail`, `not-run`, `missing`, `skipped`, `pass`. A case that is not saved is `not-run` when the run left steps out and its `selection.tags` share none of the scenario's tags, otherwise `missing`; a `stale` suite's cases are all `missing`. `proposed`, `eyeball` and `manual` scenarios are `manual` and not graded. With no flavor to grade, the plan is ok only when it has no scenarios.

### The verify comment (`verify.py post`, `show`)

One own comment per PR, `<!-- wow-dev:verify -->` on line 1, holds the plan and the results. Another account's comment with that line is neither read nor edited.

`post --pr N [--plan FILE]` creates or updates it and prints `{"commentUrl","pr","head","sha","stale"}`. Without `--plan` it rewrites it against the current head. A plan with no scenario creates no comment, and a plan for an older commit does not replace the head's. When the plan's commit has a record and its `wow-dev/in-game` status names this comment, every `post` sets the status from the record, and the label while the commit is the head; otherwise it sets neither. It never refuses over another account's record: each account keeps its own comment. Results a new plan no longer covers are kept, unshown, for a later plan that does. The comment is marked stale when written after the head moved; `show` reads the head each time.

`show --pr N` prints `{"commentUrl","head","planSha","recordedSha","stale","state","verified","required","flavors"}`. `verified` is true only for a successful record of the current head.

`extract --pr N` reads the plan from this comment, else from the live review report. `review.py act` takes the `wow-dev/in-game` status from the comment's record of the commit, when there is one that decides it.

### Recording on the PR (`verify.py record`)

`record --pr N --sha S --plan FILE --check FILE [--check FILE…] [--eyeball FILE] [--allow-old]`. Each `--check` is `check --json` output for that PR and commit, graded with `--since`; files apply in order. `--eyeball` is `{"pr","sha","answers":[{"scenario","flavor","answer":"pass|fail|not-checked","note"}]}` with the full commit sha, and answers any scenario that is not `scripted`, each once per flavor. It prints `{"commentUrl","state","status":{"context","state"},"labels":{"add","remove"},"bodyLinkUpdated"}`.

| State | When, on a build of the commit |
|---|---|
| `failure` | a suite or case failed, an error names the addon, or an answer is `fail` |
| `success` | every required flavor's check is ok and each of its scenarios passed: `scripted` in the check, any other by a `pass` answer |
| `pending` | otherwise |

A later run on the same commit, or a later file, replaces only what it observed: a stored pass, fail or answer stays where the run has none, and a failed suite or addon error is cleared only by an ok check. A failed scenario stays after a newer plan drops it; deleting the record comment starts over.

It writes the verify comment (a table per commit), the `wow-dev/in-game` status on S, the `verify:*` label while S is the head, and one link line in the PR body (appended, or put first when a code fence is left open; its URL is rewritten when it changes). A commit that is not the head needs `--allow-old`; one whose status points to another account's record is refused.

### Saved addon log (`deck.py log`)

An addon that keeps a log in its saved variables stores a list of entries at a dotted path under `<DB>`, named by `DECK_LOG_PATH` or `--path` (RPGLootFeed: `global.logger`). Entries are free-form; `--match` is a case-sensitive substring search of each one flattened to `key=value` pairs (nested keys dotted). `--since` reads the `timestamp` key (`--time-field` names another): epoch seconds, or an ISO-like date string, taken as the device's local time (its current UTC offset) when it names no zone. `--since` itself is read as UTC when it names no zone, as in the other subcommands; the header and `--json` (`utcOffset`) show the device's offset, and a zone-less `--since` on a device not at UTC adds a warning with the same time carrying that offset. Entries with no readable time, including one no date can represent, are kept. `--limit` shows the newest 80 (0 for all): entries are ordered by time when every one has a readable time, otherwise by numeric key, so a log with undated entries must number them oldest first.

The output says when the file was written and warns when that time cannot be read, when the client is running, when the file predates `--since`, when nothing matched and the log starts after `--since`, when `--since` met entries with no readable time (with their count), and whenever nothing matched (not proof that nothing happened). Exit 0 once the log is read, matched or not; 1 when the file or table is missing. An empty result is not proof: a crash or alt-F4 never writes the file, and an addon may save secret values as placeholders.
