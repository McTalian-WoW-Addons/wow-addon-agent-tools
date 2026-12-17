**183. Second stacked PR trial: required checks — with a ruleset on `main`, both required checks ran and passed on every PR of a stack, before and after a restack, and one squash merge landed the whole stack.**

Amends 183 (`183-stacked-pr-trial.md`), which left required checks and checks on upper and restacked PRs unknown.

Trial of 2026-12-16 with `github/gh-stack` v0.3.0 and `gh` 2.107.0 on the public repo `McTalian-WoW-Addons/stack-trial-public`: squash only, `PR_TITLE` with `PR_BODY`, head branches not deleted on merge. This records observations and takes no design decision.

**Setup.** Two workflows on `pull_request`: `any-base` (no branch filter) and `main-only` (`branches: [main]`). A plain draft PR ran both first. The owner added an active ruleset on the default branch: required checks `any-base` and `main-only` (up-to-date not required), restrict deletions, block force pushes, no bypass actors.

**Stack.** #3 `feat` (base `main`), #4 `fix` (base `stack/alpha`), #5 `feat` (base `stack/bravo`). The first `gh stack submit --auto` created the three draft PRs and stack #6. They were later marked ready.

**Checks and mergeability.**

| When | Checks | `gh pr view` |
| --- | --- | --- |
| Opened as drafts | both ran on all three; #5 had two `main-only` runs | all `MERGEABLE`, `CLEAN` |
| Marked ready | no new run | all `MERGEABLE`, `CLEAN` |
| Right after the restack push | none yet on the new heads of #4 and #5; #3 still showed its old head | #4 and #5 `UNKNOWN` |
| Results read about 1 to 6 minutes after | both had passed on all three new heads; #4 had two runs of each | all `MERGEABLE`, `CLEAN` |

The restack was a new commit on the bottom branch, then `gh stack rebase` and `gh stack push`, with no conflicts. The push ended at 03:59:11 UTC on 2026-12-17; the runs on the new heads were created at 03:59:15 to 03:59:16 and were last updated, as successes, by 03:59:24. `gh pr checks --required` listed both checks on all three PRs. `gh pr view` reported nothing blocking and no review decision. A failing or missing required check was not tried.

**Merging.** The owner reported merging. What they showed of the GitHub mobile app is their report: two screenshots taken on #5 before the merge.

- The first screenshot showed "Able to merge as a stack", each PR "Able to merge", and one button: "Squash and merge 3 pull requests".
- The second showed a confirmation sheet with one commit message, #5's, marked "Default", with an edit control. The owner was asked to leave it as is, and reported that they did not edit it. Editing it was not tried.
- `main` gained three commits, one per PR, in the order #3, #4, #5, merged one second apart.
- Each subject was the PR title plus ` (#n)`. Each body was the PR body, re-wrapped, with the stack footer.
- Each commit had the `Co-Authored-By` trailer from the PR body and a second `Co-authored-by` line at the end. #3, the only PR with two commits, also had a `---------` line before the second one.
- All three PRs read merged and the stack read closed. #4 and #5 kept their stack branches as base, and all three head branches remained.
- The three commits on `main` had no check runs, as expected with `pull_request` triggers only.

**Compared with the first trial.** There, no run appeared for #3 of that stack or for any restacked head. Here every head had both checks. There, the first stack creation also failed once, and all three PRs showed mergeability `UNKNOWN` before the merge. Here the first creation succeeded, and `UNKNOWN` was seen only on #4 and #5 right after the restack push. The trials differ in repo visibility and the ruleset, among other things, and the causes of these differences are unknown.

**Open for the design.** What a stack does with a failing or missing required check. Whether the confirmation sheet's edit control can change the lower PRs' messages. How the footer is kept out of release commit bodies.
