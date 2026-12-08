**114. A fork PR is reviewed by reading it; none of its code is executed.** The repositories are public, and a review ran the PR head's test and lint targets on the reviewer's machine. Amends 102, AB and 40.

A PR is a fork unless GitHub's `isCrossRepository` is exactly `false`.

**Not only the targets run code.** `.claude/repo.json` in the head can name any shell command as a check. A hooks path inside the tree makes `git checkout` and `git status` run the head's hooks. `uv run`, which starts every plugin script, executes the `.venv/bin/python3` of the directory it is started in, with `--no-config` too, and the interpreter a `.python-version` there names. So `review.py checkout` gives a fork its own repository under `WORK`: shared objects, its own configuration with no hooks and no symlinks, and those uv files left off disk (git still shows them in the diff). Rejected: a linked worktree, which shares the configuration; `gh pr checkout` in the session's tree, which also swaps the session's project files for the fork's; `--no-config` alone.

**Enforced in scripts.** The tree carries a marker in its git dir, where a branch cannot write. `checks.py`, `i18n.py` and `deck.py deploy` refuse there, `report.py scope` refuses a fork head anywhere else, and `report.py mechanical` runs no check. Reviewers, the claim sweep and refuters are also told to read only. That layer is an instruction: they keep `Bash`, so this is not a sandbox.

**A fork review is never Clean.** With no findings it is Incomplete, and the report lists each check as not run and points to CI. Rejected: Clean with a note, whose headline, label and `wow-dev/review` success read as passed. Cost: the next round of a fork PR with no findings is full again.

**`flavor-verify --pr` asks before building a fork.** Reviewing never runs fork code; testing a contribution in game is a deliberate act, so the owner decides each time (the owner's decision on PR 121). The question says that building runs the fork's code on this machine, and only an explicit yes goes on. `review.py build-tree` refuses a fork without `--approved-fork`. The approved tree keeps the fork tree's protections, and its approval opens only `deck.py deploy`, at the approved commit: `checks.py` and `i18n.py` still refuse. It has its own objects rather than shared ones, and takes its device settings from the main checkout's `.env`. The flag records the skill's word that the user said yes; a script cannot check that. Rejected: refusing forks outright, which leaves no supported way to test a contribution.

Once approved, the build runs with the user's own permissions and environment. Nothing contains it.

Not covered: same-repository PRs, which run as before, and a checkout someone makes by hand outside these skills.
