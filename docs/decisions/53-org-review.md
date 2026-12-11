**53. Org review — one local session per picked PR, capped, archived only on the owner's word.** Amends O: `org-review` is also `disable-model-invocation: true`.

**Local bridge sessions.** A session on the repo's bridge environment runs on the owner's machine with its `gh`, toolchain and wow-ui-source checkout. Rejected: cloud sessions, which have none of those.

**Plain-words prompt.** `create_session` refuses a prompt that starts with `/`, so the prompt names the skill and the PR number, which is what lets `review-pr` start.

**Three running sessions, one per PR.** They share one machine and the owner has to read what they post. A session counts as running unless its bucket says it finished or a newer session has taken over its PR, so an unknown bucket holds a slot instead of freeing one. A `blocked` session counts as finished once its report is posted and no review is in progress: a review often ends by asking the owner for something, which would otherwise hold the slot and keep the session out of `archive`. `org.py needs` also marks a PR with a review in progress as not dispatchable, which covers reviews this file does not track.

**A new session for every round.** An archived session rejects `send_message`, and a finished one has left its in-place branch, so nothing is gained by reusing it.

**Archiving is confirmed.** A finished session may still hold a question or something the owner wants to read. Rejected: archiving on completion. A superseded session's row is kept as `done` until it is archived, so it is not forgotten.

**No scheduled or automatic dispatch.** The skill is model-invocation disabled: every spawn follows a pick.
