# wow-addon-agent-tools conventions

## Structure
- Register an agent with the `add-roster-agent` skill; `test_roster.py` checks the registration places agree.
- Keep SKILL.md, agent, ROSTER.md and CLAUDE.md files within the `doclint.py` budgets.
- Put rationale in `docs/decisions/` or a skill's `REFERENCE.md`, never in a hot-path file.

## Scripts
- Python 3.12+, stdlib only; run with `uv run --no-project`.
- Exit with `OK`, `FAIL` or `USAGE` from `_common.py`.
- Add `gh` calls to `_gh.py`, not inline.
- Pass a list, not a shell string, to `_common.run` when the command holds untrusted text.
- Change `docs/contract.md` with any change to `repo_profile.py` output or `.claude/repo.json` keys.

## Testing
- Use `unittest`; tests never touch the network.
- Run `make test lint`; CI runs both.
- Run `make validate` after changing a manifest; CI does not.

## Packaging
- Only `plugins/wow-dev/` ships; type changes there `feat`/`fix`/`perf` when consumers should receive them.
- Never edit `version` in `plugin.json`.
