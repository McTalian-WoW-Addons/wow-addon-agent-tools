**174. Guide authors and reviewers by which text a squash merge ships — `pr.py ships` reads the repo's squash settings; when the PR body ships, commit messages are free-form and the body and title are what is judged.** Amends 156 for those repos.

Org repos now squash with `squash_merge_commit_title=PR_TITLE` and `squash_merge_commit_message=PR_BODY` (McTalian-WoW-Addons/.github#2), so the squash commit is the PR title and body and no commit message reaches `main`. `release.py` reads only subjects. Per-commit wording findings and the `Co-Authored-By` trailer therefore cannot change what ships; the owner decided attribution is the body's "Generated with Claude Code" line.

`pr.py ships` reports `pr-body` only for `PR_TITLE` with `PR_BODY` while rebase and merge commits are both disabled, `commit-list` for `COMMIT_MESSAGES` with any title, and `unknown` for anything else: BLANK, a title/body mix, a body setting that still allows rebase or merge commits, no squash, or an unreadable answer. `unknown` is treated as the commit list, the cautious reading. It makes one read-only `gh api` call. git-workflow owns the rule; review-pr and the reviewers apply it in their own words.

A body that still has the template placeholder sentence or an HTML comment is junk in `git log`. `pr.py lint-body` finds both outside code, and the review's mechanical stage raises it: `should` when the body ships, `info` otherwise. Rejected: judging it in prose, which a reviewer can miss.

Left to #168: choosing the possible merge methods from rulesets and settings, `.claude/repo.json` overrides, excluding commits already in the base, and `review:changes` for moot findings. #168 may reuse `ships` for the squash-only case. Rejected: reading rulesets here, which is #168's scope.
