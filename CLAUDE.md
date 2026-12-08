# wow-addon-agent-tools
Claude Code plugin marketplace for McTalian WoW addon repos: `wow-dev` — checks, commit typing, PR labels, WoW API lookup, i18n.

## Commands
- `make lint` — doclint over `plugins/wow-dev`
- `make validate` — strict plugin and marketplace manifest validation
- `make probe REPO=<path>` — repo profile for another repo

## Conventions
- Squash-merge only; the PR title must be a conventional commit.
- Use `feat`/`fix`/`perf` for any `plugins/wow-dev/` change consumers should receive.
- Never edit `version` in `plugin.json`; the release workflow owns it.
- Keep rationale out of hot-path files; add it under `docs/decisions/`.
Full list: `docs/agent/conventions.md`.

## Docs
- docs/contract.md — before changing scripts or what a consuming repo provides
- docs/decisions/README.md — before recording or amending a decision
- README.md — install, local development, release
