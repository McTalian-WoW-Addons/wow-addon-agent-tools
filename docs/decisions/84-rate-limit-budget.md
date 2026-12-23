**84. A rate limit is one named error, and dispatch checks quota before it spawns.** Refs #84.

**One error.** `_gh.RateLimitError` (a `GhError`) is raised for four failures: GraphQL primary (`GraphQL: API rate limit … exceeded`), REST primary (HTTP 403 `API rate limit exceeded`), secondary (HTTP 403 `secondary rate limit`, older `abuse detection`) and HTTP 429. It carries `kind`, `reset` and `reset_at`. `gh` prints no reset header, so a primary limit reads it from `gh api rate_limit`, which GitHub does not count; a secondary limit has none and the message says to wait a few minutes. A `Retry-After` line in `gh`'s output sets the reset on any kind. Handlers print `str(exc)`; the two that rebuilt the message from stderr (`issues.py`, `address.py`) now keep it. Rejected: a second subclass per kind, since callers only ever stop.

**Skills stop.** On `rate limit hit`, review-pr, address-comments, git-workflow, file-issue, stack-pr and flavor-verify stop and report the reset time. None retries or writes through `gh api`: the owner denies it, and it spends the quota REST writes do not need.

**Floor.** `org.py quota --live N` fails unless GraphQL remaining ≥ 150 × (N + 1) + 500, and `org-review` runs it before each `create_session`. The 150 is the owner's choice, lowered on 2026-12-22 from a provisional 300 (about 5000 calls an hour over the 16 sessions of the 2026-12-05 incident) after the call counts under **Measured**. The +500 margin and the formula are unchanged.

**Batched reads.** `org.py prs` reads open PRs with one `gh pr list --json` per repo, and `status` reads issues with one paginated REST call per repo, so their `gh` invocations grow with repos, not PRs. `needs` is that list per repo plus per-PR calls: issue comments and statuses, the `review_threads` GraphQL read when a clean review is checked for an owner command, and for a clean draft `ready_check`, which runs a GraphQL `gh pr view` and `gh api user` twice more. Counted in `test_org.py` with a fake `gh`: `prs` makes the same invocations for 1 and for 40 PRs per repo, and one `pr list` per repo for 3 repos of 25 PRs; `status` makes 5 REST invocations for 2 repos plus the plugin repo. These are invocations, not API requests: by gh's documented behaviour `gh pr list --limit 1000` and `gh api --paginate` make one request per page of 100, so "repos, not PRs" holds per invocation only. Request counts per page were not measured.

**Counting.** `_gh.call_counts()` returns `gh` invocations made through `_gh._call` by quota (`graphql`, `rest`, `other`) and `total`; `gh api rate_limit` is not counted, as GitHub does not count it. `org.py --count-calls <command>` adds it as `ghCalls` and resets it at the start of each run; when a `GhError` or rate limit stops the run it prints `ghCalls: {...}` on stderr. Without the flag the output is unchanged (compared on fixtures for `prs`, `status` and `needs`). Scripts that run `gh` through `_common.run` directly (`pr.py`) are not counted. The bucket for `gh label` calls is unverified: they count as `graphql`, and `gh label create --help` does not say which API it uses.

**REST reads.** The bulk reads in `_gh.py` (comments, reviews, statuses, check runs, files, issues) were already REST. Two stay on GraphQL: `review_threads`, because REST has no resolved or outdated state, and `pr()`, because REST `mergeable_state` does not map one to one to `mergeStateStatus` and files need a second call. Neither was changed.

**Measuring.** Counting at the account (`gh api rate_limit` before and after a session) is contaminated by every other session sharing the token: on 2026-12-22 it showed +196 GraphQL during an author session that made 4 calls itself, while two unrelated sessions ran. So calls are counted at the source, per session, in a log that is off by default.

**Call log.** On only while the marker `$XDG_CACHE_HOME/wow-dev/gh-log.on` (default `~/.cache/wow-dev/gh-log.on`) exists; the log is the sibling `gh-log.jsonl`. A marker, not an environment variable, because spawned sessions do not inherit the owner's shell. Off costs one `stat`. Each line is `{ts, session, bucket, cmd, limited}`: UTC time, session key, quota bucket (`_ghlog.bucket`, the classification `_gh._bucket` uses), the command and whether the output said a rate limit was hit. The command is a command group and its subcommand (`pr view`, for `pr`, `issue`, `repo`, `label`, `stack`, `release`, `run`, `workflow` and the like; `-R`/`--repo` and its value are skipped), only the name for any other command (`browse`), and only `api` for `gh api`, because its path names a repository. The bucket still tells `api graphql` from REST. Nothing else of the command line is logged: no other argument, path, repository, body, token or environment. At 1 MB the file moves to `gh-log.jsonl.1`, replacing the older one. Logging swallows every error: a failed write never breaks a `gh` call or a hook. `gh api rate_limit` is not logged, as GitHub does not count it.

**Choke points.** `_common.run` logs every list-form command that starts with `gh`, which covers `_gh._call` (its default `RUNNER`) and the direct `pr.py` calls once. A `PreToolUse` Bash hook, `gh_log_hook.py`, logs the `gh` commands the model runs itself (`gh pr create`). It logs a `gh` that is a simple command in a chain (`;`, `&&`, `|`, newline), inside `$(...)` or after `VAR=`, `env`, `command`, `sudo` or `if`-style prefixes, found through `_shell.split_commands`. It misses backticks, `bash -c`, `eval`, `xargs`, `timeout` and `nohup`; the backtick miss was left open because `split_commands` does not parse them. It logs before the command runs, so a denied or failing command still counts and no rate limit can be flagged. A bare `gh` logs an empty command. A test that replaces `_gh.RUNNER` skips the log.

**Session key.** The hook uses `session_id` from its stdin payload. Scripts use `CLAUDE_CODE_SESSION_ID`, which Claude Code sets in the environment of its Bash children; when it is unset the key is `ppid:<parent pid>`, which separates processes but not a session's several script runs. Checked on 2026-12-22 with plugin 0.44.1: in one session, one `gh pr view` through Bash (hook) and one `org.py repos` (plugin script: 1 `repo list` plus 11 `api`) gave 13 log lines under a single key equal to `CLAUDE_CODE_SESSION_ID`, each call logged once. The hook and script keys match.

**First live cycle check.** Run these in one session:

1. Enable the marker:

```bash
mkdir -p ~/.cache/wow-dev && touch ~/.cache/wow-dev/gh-log.on
```

2. Run one `gh` command through Bash (hook key):

```bash
gh pr view 216 --json number
```

3. Run one plugin script (script key):

```bash
uv run --no-project plugins/wow-dev/scripts/org.py repos
```

4. Read the log:

```bash
uv run --no-project plugins/wow-dev/scripts/ghlog.py summary --json
```

5. Two session keys in the same time window mean the hook and script keys differ.

6. Disable the marker:

```bash
rm ~/.cache/wow-dev/gh-log.on
```

**Per review and per address round.**
1. Enable: `mkdir -p ~/.cache/wow-dev && touch ~/.cache/wow-dev/gh-log.on`
2. Run the cycle (one author, one review or one address session; others may run at the same time).
3. Read: `uv run --no-project plugins/wow-dev/scripts/ghlog.py summary --since <ISO time>` (`--session KEY`, `--json`). It lists calls per session by bucket and command with first and last time, and reads no GitHub.
4. Disable: `rm ~/.cache/wow-dev/gh-log.on`

**Measured.** With the call log on and no rate limit hit, on 2026-12-22. These count `gh` invocations, not GraphQL quota points: one `gh` call can cost several points or none, and `--paginate` makes one request per page.

| Round | Sample | `gh` calls | GraphQL / REST |
| --- | --- | --- | --- |
| author | PR #221 | 3 | 3 / 0 |
| review | PR #219 | 55 | 21 / 34 |
| review | PR #221 | 55 | 19 / 36 |
| address | PR #219 (a 4-line move) | 30 | 9 / 21 |
| address | PR #221 | 23 | 7 / 16 |

The author sample is one small change and says little about a large one. An earlier author sample was discarded because the test suite wrote into the real log (fixed in #219). The log sees only `gh` run through plugin scripts (`_common.run`; no script starts `gh` any other way) and through the Bash and PowerShell hook; a `gh` outside those, such as one run by `bash -c`, `eval`, `xargs` or in backticks, or by another tool, is not counted, so these are lower bounds.

**Not done.** The floor is a count of invocations, not of quota points, so 150 is a chosen number and not a derived one: the highest measured round is 55 calls, and only 19 to 21 of those were GraphQL. The author sample is one small change. Request counts per page were not measured.

**Status shows quota.** `org.py status` adds `quota` — `graphql` and `rest`, each `{remaining, limit, resetAt}` — from the same uncounted `gh api rate_limit` read as `quota`. When that read fails `quota` is `null` and the rest of the output is unchanged.
