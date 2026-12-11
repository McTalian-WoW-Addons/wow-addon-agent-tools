# org-review reference

## Spawned sessions

| Fact | Consequence |
| --- | --- |
| Each repo has one bridge environment per machine, `<host>:<RepoName>:<hash>` | the repo is matched on the middle part |
| `create_session` starts on the owner's machine, in a new worktree on a `worktree-bridge-cse_*` branch | `review-pr` and `address-comments` check the PR out in place there |
| It inherits the caller's permission mode | pass no `permission_mode` and no `source_url` |
| A prompt may not start with `/` | the prompt names the skill in words |
| It loads the **released** wow-dev from the plugin cache | after each release, dispatch one PR and check it before dispatching more |
| An archived session rejects `send_message` | a new round gets a new session |

An address session's limits are `address-comments`' own: what an unattended round may act on, the round cap, and a push without force. Once it pushes, the PR needs `review` again.

`worktrees.py sweep` removes a session's worktree later (`/wow-dev:git-workflow` §Stale worktrees).

## Tracking

`org.py track` keeps one local file. `live` does not say whether a session is running: only `get_session` does. `done` means a newer session took over the PR and this one counts as finished; the row stays so `archive` can still offer the old one. A row is removed once its session is archived.

A `blocked` address session whose round never ended (`lastRound.ended` false) holds its slot until it is archived in the Claude app.

## A review stuck "in progress"

A session that died mid-review leaves its placeholder comment and the `wow-dev:reviewing` label, and the PR cannot be picked. In that repo, either review it directly with `/wow-dev:review-pr <n>`, which resumes the placeholder, or clear it:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/review.py" abort --pr <n>
```

Check first that no session is still reviewing it.
