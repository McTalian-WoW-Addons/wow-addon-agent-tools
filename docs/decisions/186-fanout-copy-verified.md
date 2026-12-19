**186. The fan-out script is still passed inline; a hash check catches a copy that differs.** Amends 105. Issue 152 asked to run the fan-out without re-typing `fanout.workflow.js`. Probed with the real `Workflow` tool:

- `scriptPath` to a file outside the working directory, including the installed plugin file, is refused: it must be a path the tool returned earlier or a file the session can already read (the working directory or an added one).
- `name` resolves only the tool's built-in workflows; neither a plugin nor a `.claude/workflows/` file in the working directory was found by name.
- `scriptPath` to a file inside the working directory runs. That needs a copy in the consuming repo, which `review-pr`'s `WORK` directory (outside the tree) does not satisfy, and which leaves an untracked file in a repo the skill does not own.

So the re-type stays. `review.py fanout-verify --script-file <path>` compares the sha256 of the script the tool persisted for the run (the `Script file:` line of the launch result; unconfirmed, see Assumptions) with the shipped file; line endings and trailing blank space at the end do not count.

**Assumptions, unconfirmed.** The probe saw the `Script file:` line only on a `scriptPath` launch, not on an inline one, and no run showed that the persisted copy is byte-for-byte the text the session passed. Both are assumed. A real fan-out run was not authorized, so neither was tested.

**Result.** `match` exits 0. `mismatch` exits 1: the skill discards the run, re-runs once, and a second mismatch is reported and never used (`review-pr` aborts; `address-comments` counts a failed run). `unverified` exits 0 with a `warning`: no path was given (the launch result has no `Script file:` line), or it cannot be read. The run is used, because a launch line the tool words differently must not stop every review, and it is never a silent pass: the skill adds one fixed line, `fan-out copy not verified`, to the review report (an `orchestrator.json` note) or the `address-comments` summary, so a run that never verifies shows. Every run is verified, the stage 4 re-run included; a mismatching run's result is discarded and never written to `fanoutResult`.

**Cost.** One script call per run. The check is only as good as the persisted copy being the text the session passed.

Rejected: copying the script into the working directory and passing `scriptPath` (untracked file in the consumer's repo; fails when the working directory is not the reviewed tree).
