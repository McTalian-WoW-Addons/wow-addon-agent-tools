# wow-addon-agent-tools

Claude Code plugin marketplace for McTalian WoW addon repos: `wow-dev` — checks, commit typing, PR labels, WoW API lookup, i18n.

## Install (per consuming repo)

Add to the repo's `.claude/settings.json` (committed):

```json
{
  "extraKnownMarketplaces": {
    "mctalian-wow-addons": {
      "source": {
        "source": "github",
        "repo": "McTalian-WoW-Addons/wow-addon-agent-tools"
      }
    }
  },
  "enabledPlugins": {
    "wow-dev@mctalian-wow-addons": true
  }
}
```

Or from the CLI:

```bash
claude plugin marketplace add McTalian-WoW-Addons/wow-addon-agent-tools
```

## Local development

Register this working copy as the same marketplace name, so it resolves locally instead of GitHub:

```bash
claude plugin marketplace add ~/code/wow-addon-agent-tools --scope user
```

## Layout

```
.claude-plugin/marketplace.json            marketplace "mctalian-wow-addons"
plugins/wow-dev/.claude-plugin/plugin.json plugin manifest (version owned by the release workflow)
plugins/wow-dev/hooks/hooks.json           PreToolUse Bash hook -> guard_commit.py
plugins/wow-dev/scripts/                   Python scripts (contract: docs/contract.md)
plugins/wow-dev/skills/                    SKILL.md per skill
plugins/wow-dev/agents/                    agent .md per role
docs/contract.md                           per-repo context contract
docs/decisions/                            one file per decision (naming: its README.md)
.github/scripts/release.py                 release plan / bump / PR guard (tests alongside)
.github/workflows/release.yml              bump, tag, GitHub release on merge
.github/workflows/release-guard.yml        PR check for version and release path
```

See `docs/contract.md` for what a consuming repo must provide (Makefile targets, `.toc`, locale layout, optional `.claude/repo.json` overrides) and what `repo_profile.py` emits.

## Commands

```bash
make help       # list targets
make test       # run plugin script unit tests
make lint       # doclint.py over plugins/wow-dev
make validate   # claude plugin validate --strict, both manifests
make probe REPO=<path>   # print repo_profile.py output for REPO
```

## Release

Releases are automatic. On every merge to `main` that touches `plugins/wow-dev/`, `.github/workflows/release.yml` reads the commit subjects since the last `wow-dev--v*` tag:

| Subject type | Release |
|---|---|
| `feat` | minor |
| `fix`, `perf` | patch |
| `feat!` / `fix!` (breaking) | major (minor while the version is 0.x) |
| `chore`, `docs`, `ci`, `test`, `refactor`, `style`, `build`, `toc`, `locale`, `revert` | none |

If the result is not none, the workflow bumps `version` in `plugins/wow-dev/.claude-plugin/plugin.json`, commits `chore(release): wow-dev X.Y.Z [skip ci]`, tags `wow-dev--vX.Y.Z` (the tag `claude plugin tag` makes), pushes both and creates a GitHub release whose notes are the commit subjects.

The run builds from the latest `main`. If one fails, the next run releases what is pending; to run it by hand:

```bash
gh workflow run release.yml --repo McTalian-WoW-Addons/wow-addon-agent-tools
```

Rules for contributors:

- Squash-merge only; the PR title is the commit subject and the release note, so it must be a conventional commit.
- Do not edit `version` by hand (`main` is protected: PRs only, `test` and `guard` must pass; the release bot pushes through a ruleset bypass). The `Release guard` PR check fails when it differs from the computed bump, when the title is not a conventional commit, or when `release.yml` is missing.
- Use `feat`/`fix`/`perf` for any change consumers should receive. A `chore:` or `docs:` that touches `plugins/wow-dev/` releases nothing (the guard warns).
- Preview locally: `python3 .github/scripts/release.py plan`.

## Updating as a consumer

Claude Code caches a plugin by version, so a new version is what makes `update` fetch fresh files:

```bash
/plugin marketplace update mctalian-wow-addons
/plugin update wow-dev@mctalian-wow-addons
```

Restart the session afterwards to load the new skills and hooks.

## License

MIT, see `LICENSE`.
