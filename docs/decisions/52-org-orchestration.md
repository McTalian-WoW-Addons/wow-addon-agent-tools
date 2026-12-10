**52. Org view — orchestration runs locally, and its only state is the spawned session ids.** `org.py` reads what each PR needs from GitHub (reports, statuses, labels, round comments) on every run, so there is nothing to keep in step with the PRs. The one thing GitHub cannot say is which local session is already working on a PR; that goes in `$XDG_STATE_HOME/wow-dev/sessions.json`, one live entry per PR. It starts no session: only a model can call the session tools.

**Local only.** It runs on the owner's machine with full `gh`. Rejected: a scheduled workflow or hosted service, which would need its own token for every repo and could not reach the local bridge environments the sessions run on. Rejected: keeping the PR states in the file too, which goes stale the moment someone pushes.

**Needs follows the other scripts.** `ready` is `review.py ready-check`, and a report is what `review.py` calls one, from the `gh` account only. An incomplete review at the head needs another review. A PR that `address.py` would refuse (a fork, or the round cap used up) is not dispatchable. A v1 report counts only for whether the head was reviewed; its verdict is not read.

The file is not locked: one orchestrating session writes it at a time.
