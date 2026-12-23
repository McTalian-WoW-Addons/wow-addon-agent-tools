---
name: resolve-conflicts
description: Resolve the merge conflicts of one open PR when they are only new locale keys in --#region next or ## Interface lines in a TOC; stop on any other conflict. Merges the base into the PR branch, resolves, checks, plain push. Trigger on /wow-dev:resolve-conflicts <pr-number>. Start only when a PR number is given, never on a vague mention of conflicts.
argument-hint: <pr-number>
disable-model-invocation: true
---

# /wow-dev:resolve-conflicts — mechanical conflicts on one PR

No PR number in the request: stop and ask for one. Never guess a PR.

`run <name>.py …` means `uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/<name>.py" …`.

Never force-push, rebase, or resolve a file by hand. A fork PR is refused by the script.

1. Trial, with no working tree change:

   ```bash
   git fetch origin
   run conflicts.py trial --pr <n> --json
   ```

   `clean`: nothing to do; say so and stop. Any `other` file: stop and list those files.

2. Merge the base into the PR branch in a worktree (`EnterWorktree`, then `gh pr checkout <n>`):

   ```bash
   git merge --no-commit --no-ff origin/<baseRef>
   ```

3. Resolve; it refuses, touching nothing, if any file is not a known class:

   ```bash
   run conflicts.py resolve --pr <n>
   ```

4. Run `/wow-dev:run-checks`. A failure: `git merge --abort`, report it, stop.

5. Commit and push without force, as separate calls:

   ```bash
   git commit --no-edit
   ```

   ```bash
   git push
   ```

Rules the script applies, for the report: `locale-next` keeps both sides' keys in order, no
duplicates; `toc-interface` writes the sorted union of interface numbers. The same key with
different text, or a hunk outside `--#region next`, is `other`.
