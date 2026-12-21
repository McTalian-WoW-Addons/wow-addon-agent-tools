**122. One security reviewer, and a read-only secret scanning report.** Fixes #122: no reviewer's job was security, and workflow files got no logic review. Amends nothing; keeps 107 and 114.

**One agent, not two.** `wow-dev:security-reviewer` (sonnet, high) covers workflow and action risks and the command, credential and outside-write risks of scripts. A second agent for the workflow half of #46 was rejected (owner decision): the two read the same files and would double the findings. High effort, not medium, because judging whether an input reaches a `run:` body or a token reaches an untrusted step takes reading the whole file.

**Selection by path.** The roster row parses as globs: `.github/workflows/**`, `.github/actions/**`, `**/*.sh`, `**/Makefile`. "Runs commands", "handles credentials" and "writes outside the repository" have no glob form, so shell scripts and makefiles stand in for them; a plain `.py` or addon Lua change does not select it, as the issue asks. Conservative: a Python change that runs commands is not reviewed for security until the owner widens the globs.

**Keeps 107 and 114.** The agent states the private-file limit and never `cd`s into `TREE`, so a fork review stays read-only; it runs no code either way. Findings name a risk class, a `path:line` and a fix, never exploit steps or payloads, because the report is public.

**Secrets by script, not agent.** `secret_scan.py` reports secret scanning and push protection per repository of an organization (default `McTalian-WoW-Addons`). It is read-only and never changes a setting. It makes one paginated listing call and reads `security_and_analysis` from it; a repository whose block is absent (no admin rights) is `unknown`, with no per-repository call. A rate limit stops the run through `_gh.RateLimitError`, with no retry. Exit 0 only when every non-archived repository has both on.

**What the agent does not attempt.** Auditing code the diff does not touch; changing repository settings; scanning for secrets (the script and GitHub do); judging style, locale or tests. Rejected: a regex secret scanner in checks, which duplicates GitHub's own scanning.
