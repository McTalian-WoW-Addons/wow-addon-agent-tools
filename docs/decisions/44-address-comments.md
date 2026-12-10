**44. Address rounds — a script holds the limits, and an unattended round acts only on the report and on `/address` comments.** Amends O.

**Unattended scope.** `must` and `should` findings of the own wow-dev report at the current head, plus comments from the authenticated `gh` user that start with `/address` and name a concrete change; everything else is replied `needs owner`. Agent sessions post with that same account, and quote other people's text, so the author alone does not show that the owner asked. The prefix is an opt-in, not proof: wow-dev's comment writes refuse a body that starts with it and the skill tells the agent never to write it, but nothing stops another tool using the account. `address.py start` sorts the items; whether a comment names a concrete change is the model's call. Rejected: trusting every unmarked comment of the account, or of every repository member.

**Two rounds.** A round is counted by its own comment, posted before any work, so a round that dies still counts. Every round comment on the PR counts and no comment restarts the count. `--unattended` cannot raise the cap; an attended run can, with `--max-rounds`. Rejected: restarting the count at the owner's next comment, which an agent's comment on the shared account also did; counting replies, of which one round posts several.

**Only a finished round answers feedback.** The round comment becomes the summary, marked `done=yes` only by `finish --done`, and `comments.py fetch` treats feedback as answered only up to the start of such a round. A round that stopped leaves its feedback owed; replies posted before the first round comment still answer. `start` reads the feedback again after posting the round comment, so what arrived in between is in the round, and deletes the comment if that read fails.

**Forks are refused.** A round runs the PR's checks and pushes to its branch, and 114 forbids running fork code.

**Push and CI are script calls.** `address.py push` pushes `HEAD` to the PR branch with no force option, never to the base branch, and takes the branch name as an argument rather than shell text. A round is done only when CI on the pushed commit is green, which local checks do not show; `review:changes` is removed only then. `push` removes `review:clean`, which spoke for the old head. Red CI is reported, not fixed.

**Delta review with the refuter off.** The review-pr fan-out runs on the new commits with `refute: false`: a wrong `must` costs a push the owner can make, and the next review round refutes properly.

**Model-invocable, like review-pr**, so a spawned session can start it; it needs an explicit PR number.

Not covered: dismissing a finding (104), red CI and merge conflicts. No contract-planner agent exists yet, so the skill writes the contract table itself.
