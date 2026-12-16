**183. Stacked PR trial with `gh stack` — a squash merge of the whole stack put one commit per PR on `main`, bottom first; checks on upper and restacked PRs are still unknown.**

Trial of 2026-12-16 with `github/gh-stack` v0.3.0 and `gh` 2.107.0 on the private repo `McTalian-WoW-Addons/stack-trial`: squash only, `PR_TITLE` with `PR_BODY`, no branch protection on `main`. Three PRs: #1 `feat` (base `main`), #2 `fix` (base `stack/alpha`), #3 `feat` (base `stack/bravo`). Two workflows on `pull_request`: `any-base` (no branch filter) and `main-only` (`branches: [main]`). This records observations and takes no design decision.

**Creating.** The first `gh stack submit --auto --open` opened the three PRs, printed `Failed to create stack on GitHub:` with no reason, and exited 0. Running it again, with `GH_DEBUG=api`, created stack #4. The cause is unknown. Each PR title was its commit subject. Each PR body was its commit body, trailer included, plus a "Stack created with GitHub Stacks CLI" footer.

**Restacking.** After a new commit on the bottom branch, `gh stack rebase` then `gh stack push` rebased all three and force-pushed the upper two without conflicts. Bases did not change, and each upper PR still listed only its own commit and file.

**Merging.** The owner ran `gh stack merge 4 --squash`, and reported that they kept every default of the interactive wizard and saw no errors or warnings. The wizard screens were not captured.

- `main` gained three commits, one per PR, in the order #1, #2, #3, merged one second apart.
- Each subject was the PR title plus ` (#n)`. Each body was the PR body, re-wrapped, so the stack footer landed in all three.
- Each commit had the `Co-Authored-By` trailer from the PR body and a second `Co-authored-by` line at the end. #1, the only PR with two commits, also had a `---------` line before the second one.
- All three PRs read merged and the stack read closed. The upper PRs kept their stack branches as base, and all three head branches remained (the repo does not delete branches on merge).

**Checks.**

| When | #1 | #2 | #3 |
| --- | --- | --- | --- |
| PRs opened | both ran | `any-base` only, base `stack/alpha` | none |
| Stack created | no new run | `main-only` ran 6s later, base `main` | none |
| After the restack | none | none | none |

No run appeared for any restacked head before or after the merge, and all three PRs showed mergeability `UNKNOWN` before it. The three commits on `main` had no check runs, as expected with `pull_request` triggers only. A Renovate PR against `main`, outside the stack and opened as the stack was created, had no runs either. githubstatus.com reported no incident. So the missing runs cannot be put down to stacking.

**Rulesets.** Not tested: the API answered that rulesets on a private repo need GitHub Pro or a public repo. Required checks on a stack are unknown.

**Open for the design.** Repeat the check observations where Actions is known to be firing, and test required checks on a public repo. Decide how the footer is kept out of release commit bodies, since the PR body ships.
