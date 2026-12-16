**168. Judge per-commit type findings by the merge methods that are possible — `pr.py merge-methods` reads settings and the base branch ruleset.** Amends 174, which left this to #168.

On a squash merge the commits are discarded and only the PR title reaches the release notes, so per-commit type findings cannot change what ships. wow-build-tools#428 spent three rounds on old `ci`/`chore` commits under a correct `feat(locale):` title. `ships` could not help the addon repos, which allow squash and rebase.

`pr.py merge-methods [--base BRANCH]` intersects the repo's `allow_squash_merge`, `allow_rebase_merge` and `allow_merge_commit` with the branch's ruleset rules (`gh api --paginate repos/{owner}/{repo}/rules/branches/{branch}`, a GET only): `allowed_merge_methods` of `pull_request` rules, `merge_method` of `merge_queue` rules, and no `merge` under `required_linear_history`. Unreadable, malformed or an empty intersection is `known: false`. `ships` reads the same settings and keeps its output.

| Possible methods | Per-commit type findings |
|---|---|
| squash only | none; the PR title is judged against the whole range |
| squash plus rebase or merge commit | info, "only matters if you rebase-merge" |
| rebase or merge commit only | full severity |
| unknown | as squash plus rebase (info) |

The review's mechanical stage applies the table to the commits `lint-commits` flags; `commit-type-reviewer` applies it to its own findings. A commit may get a row from both, which is accepted over hiding one. Merge commits are not retyped and a rebase drops them, so `lint-commits` gives them no mismatch. The `Co-Authored-By` trailer stays decided by `ships`. Info findings never hold `review:changes`.

The owner rebase-merges only on RLF; stacked PRs are the planned replacement, so rebase stays supported but not special. Rejected: a `.claude/repo.json` override, until a repo needs one.
