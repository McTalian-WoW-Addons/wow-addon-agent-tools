# wow-dev roster

Skills cite this file by path; never inline it. `<AddonDir>` and `<SpecDir>` are the `dir` and `specDir` of every `addons` entry from `repo_profile.py` (core first).

## Researchers
- `wow-dev:wow-api-researcher` — given symbols/flavors, returns per-flavor presence, signature, deprecation, Blizzard usage pattern.
- `wow-dev:impl-researcher` — given one target file + contract, returns the closest existing file and the pattern to copy.
- `wow-dev:verify-scenario-proposer` — given a PR diff, flavors, verify block and flavor-compat findings, returns in-game scenarios and required flavors.

## Implementers
| Owner | Owns | Self-check | Boundary reviewer |
|---|---|---|---|
| `wow-dev:lua-feature-builder` | `<AddonDir>/**/*.lua`, `*.xml`, `*.toc`, except `<AddonDir>/GameTesting/` | `make toc_check`; `make test` | `wow-dev:lua-convention-reviewer` |
| `wow-dev:ingame-test-author` | `<AddonDir>/GameTesting/**` | `make toc_check`; `make test` | `wow-dev:lua-convention-reviewer` |
| `wow-dev:spec-author` | `<SpecDir>/**` | `make test-file FILE=<spec>` | `wow-dev:lua-convention-reviewer` |

One owner per file; ownership never overlaps.

## Reviewers
Spawn every reviewer whose trigger saw a diff, in one message. Name the ones skipped and why. `review.py select` reads these lines: `` - `wow-dev:<name>` — `<glob>`[, `<glob>`…][; if <cond>] ``; A `**` segment spans zero or more folders (`**/x` matches a root `x`; a trailing `/**` needs a path below); `*` never crosses `/`. `<cond>` is `flavors>=2` (two or more distinct flavor names in the repo profile), `has.i18n` or `always` (runs whatever changed).
- `wow-dev:lua-convention-reviewer` — `<AddonDir>/**/*.lua`, `<SpecDir>/**`, `**/*.xml`, `**/*.toc`
- `wow-dev:code-correctness-reviewer` — `**/*.lua`, `**/*.py`, `**/*.go`
- `wow-dev:flavor-compat-reviewer` — `<AddonDir>/**/*.lua`; if flavors>=2
- `wow-dev:localization-reviewer` — `<AddonDir>/**/*.lua`, `<AddonDir>/locale/**`; if has.i18n
- `wow-dev:security-reviewer` — `**/.github/workflows/**`, `**/.github/actions/**`, `**/*.sh`, `**/*.bash`, `**/Makefile`, `**/makefile`, `**/GNUmakefile`, `**/Makefile.*`
- `wow-dev:python-reviewer` — `**/*.[pP][yY]`
- `wow-dev:commit-type-reviewer` — `**`; if always
- `wow-dev:skill-prose-reviewer` — `**/CLAUDE.md`, `.claude/**`, `docs/agent/**`, `**/skills/**`, `**/agents/**`, `**/ROSTER.md`

## Verifiers
1. `wow-dev:claim-evidence-reviewer` — after checks pass.
