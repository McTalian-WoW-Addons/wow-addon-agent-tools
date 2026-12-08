**114. A fork PR is reviewed by reading it; none of its code is executed.** The repositories are public, and a review ran the PR head's test and lint targets on the reviewer's machine. Amends 102, AB and 40.

A PR is a fork unless GitHub's `isCrossRepository` is exactly `false`.

**Not only the targets run code.** `.claude/repo.json` in the head can name any shell command as a check. A hooks path inside the tree makes `git checkout` and `git status` run the head's hooks. `uv run`, which starts every plugin script, executes the `.venv/bin/python3` of the directory it is started in, with `--no-config` too, and the interpreter a `.python-version` there names. So `review.py checkout` gives a fork its own repository under `WORK`: shared objects, its own configuration with no hooks and no symlinks, and those uv files left off disk (git still shows them in the diff). Rejected: a linked worktree, which shares the configuration; `gh pr checkout` in the session's tree, which also swaps the session's project files for the fork's; `--no-config` alone.

**Enforced in scripts.** The tree carries a marker in its git dir, where a branch cannot write. `checks.py`, `i18n.py` and `deck.py deploy` refuse there, `report.py scope` refuses a fork head anywhere else, and `report.py mechanical` runs no check. Reviewers, the claim sweep and refuters are also told to read only. That layer is an instruction: they keep `Bash`, so this is not a sandbox.

**A fork review is never Clean.** With no findings it is Incomplete, and the report lists each check as not run and points to CI. Rejected: Clean with a note, whose headline, label and `wow-dev/review` success read as passed. Cost: the next round of a fork PR with no findings is full again.

**`flavor-verify --pr` refuses a fork** instead of asking: building runs its Makefile, and deploying runs its Lua in the game. `review.py build-tree` makes the build tree and refuses. Rejected: keeping the question, which leaves a script that builds fork code. To try a contribution in game, bring it onto a branch of this repository after reading it.

Not covered: same-repository PRs, which run as before, and a checkout someone makes by hand outside these skills.
