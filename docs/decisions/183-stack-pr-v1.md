**183. `stack-pr` v1: the script builds and pushes the branches itself, opens the PRs, and uses `gh stack link` only to stack them — so nothing it ships depends on what `gh stack` writes.**

Amends 183 (`183-stacked-pr-trial.md`), which left the footer open.

**Unit rule** (owner): one PR per player-visible note; units are whole commits; a commit mixing two notes goes to the owner. The model proposes, the owner confirms. The script only checks that every commit sits in exactly one unit.

**`link`, not `init` + `submit`.** The trials showed `submit --auto` fills each body from the commit, appends a footer, and once failed to create the stack with exit 0. So:

- `git push --atomic` without any force flag, only for refs absent from the remote;
- `gh pr create --draft` with the final title and body, then `gh stack link <numbers>`;
- the stack is read from `GET repos/{owner}/{repo}/stacks?pull_request=N`, and each title, body, base, head and draft state is read back.

`link` also keeps no local tracking and switches no branch. Rejected: `submit` followed by body rewrites, which leaves a window where the wrong body ships and force-pushes with lease. `link` has not been run against GitHub here (tests fake `gh`), and the stacks endpoint is the one the extension calls, seen to answer on the trial repo.

**The source must contain the latest base.** The tree check then means the merged stack leaves exactly the source's files. Rejected: building on the fork point, where the check would not speak for the merge result. The owner rebases; the script never does.

**A conflict stops the build.** Reordering commits into units can make a cherry-pick fail; the script names the commits it probably depends on and creates nothing. A unit that applies cleanly but does not work without a higher one is not detected; per-PR CI is the check.

**Not in v1:** whole-stack review, and fixes that belong in a lower PR.
