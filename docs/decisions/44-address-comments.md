**44. Address rounds — a script holds the limits, and an unattended round acts only on what it can trace to the owner or the report.** Amends O.

**Unattended scope.** `must` and `should` findings of the own wow-dev report at the current head, plus the owner's comments that name a concrete change; everything else is replied `needs owner`. Anyone can comment on a public repository, so nobody else's text can cause a commit. The owner is the authenticated `gh` user, and an own comment that starts with a wow-dev marker is the plugin's, not the owner's. `address.py start` sorts the items; whether an owner comment names a concrete change is the model's call. Rejected: trusting every repository member's comment.

**Two rounds.** A round is counted by its own comment, posted before any work, so a round that dies still counts. A comment the owner writes by hand starts the count again. `--unattended` cannot raise the cap. The comment becomes the round's summary, and `comments.py fetch` treats feedback as answered only up to the start of a finished round. Rejected: counting replies, of which one round posts several.

**Forks are refused.** A round runs the PR's checks and pushes to its branch, and 114 forbids running fork code.

**Push and CI are script calls.** `address.py push` pushes `HEAD` to the PR branch with no force option, never to the base branch, and takes the branch name as an argument rather than shell text. A round is done only when CI on the pushed commit is green, which local checks do not show; `review:changes` is removed only then. Red CI is reported, not fixed.

**Delta review with the refuter off.** The review-pr fan-out runs on the new commits with `refute: false`: a wrong `must` costs a push the owner can make, and the next review round refutes properly.

**Model-invocable, like review-pr**, so a spawned session can start it; it needs an explicit PR number.

Not covered: dismissing a finding (104), red CI and merge conflicts. No contract-planner agent exists yet, so the skill writes the contract table itself.
