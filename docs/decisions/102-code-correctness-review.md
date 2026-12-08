**102. Add `code-correctness-reviewer`, and name the code nobody reviewed for logic.** No roster reviewer looked for logic bugs: `lua-convention-reviewer` is a checklist, Python had none, and the report could still read as if the code had been reviewed.

The new reviewer takes every changed `.lua` and `.py` file, specs included. A finding needs a reproduction or a line-by-line citation, and the refuter checks it like any other. Its findings stand when the refuter cannot decide, with the flavor and localization ones (amends AA): a missed logic bug ships unnoticed. Sonnet at high effort: tracing callers needs more than the checklist reviewers' effort, and `opus` on every code PR was not judged worth its cost yet.

Reproducing means running code from the PR. The agent runs it from a temporary directory with an emptied environment and a throwaway `HOME`, and cites instead when the code would reach the network or private files. That narrows what a probe sees by accident; it is not a sandbox, as in 107.

The report also names, under Unchecked, changed code in other languages, and the Lua and Python files when the reviewer was skipped. These lines are rebuilt each round from the PR's whole file list, so none goes stale. They do not change the verdict; a reviewer that did not run already makes it Incomplete. Gap: a PR last reviewed before this reviewer existed gets an incremental round, which reads only the new commits.

Rejected: only naming the unreviewed files (the goal is a review); widening `lua-convention-reviewer` (a checklist and a bug hunt dilute each other, and Python would still have none); one reviewer per language (the same procedure twice).
