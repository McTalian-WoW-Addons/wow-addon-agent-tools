**128. A review round limits the PR code it runs: `--capped` for `checks.py` and `i18n.py check`, `probe.py` for the rest.** Only the correctness reviewer and its refuter were told to use `probe.py`; the claim sweep and other refuters ran code with no limit. Amends 123.

**Opt-in, for reviews only.** `report.py mechanical` passes `--capped`, and every reviewer, sweep and refuter brief of a non-fork PR says to. Without the flag both scripts run as before: an author's checks, and a consuming repo's, may start daemons or use the user bus. Rejected: limiting every run.

**In the scripts for repository commands.** The command keeps the caller's environment, user bus variables aside, and `HOME`, which tests and linters need. Its task cap, where there is one, is larger than a probe's, because linters run many threads. Rejected: wrapping these two in `probe.py`, whose empty environment and small cap would fail healthy checks.

**No user bus inside, on every capped path.** A nested probe would otherwise open a sibling scope outside the outer cap and kill.

**Reaching a limit fails, where it can be seen.** A command still holding its output at the time limit fails even if it exited 0. In a scope, a fork refused before the command's own shell exits fails it too. Gaps: a fork refused later, in a background job, is not counted, and with an rlimit no refused fork is, so such a command can pass.

**No scope: a time limit and a process group, nothing more.** The time limit is Python's own, and on POSIX the command runs in a session of its own whose process group is killed; an rlimit caps processes where one can be set. A child that leaves the group is not covered, and no time limit survives a hard kill of the script. Rejected: an outside supervisor to outlive the script, which has to signal a group it did not create and depends on what the machine installed.

**No process limit** (for example root without a user manager, no `resource` module, or an rlimit under which nothing starts). The command runs under the time limit only, and the output and report say so. Its process group is killed at the limit, not when it ends by itself; on Windows only the shell is killed. `probe.py` still refuses for root without a user manager; under such an rlimit it starts a command that then cannot fork, and without `resource` it fails to start (exit 1). Rejected: refusing, which would leave those reviews with no checks.

**Ad-hoc code is still an instruction.** The fan-out refuses non-fork arguments without the `probe.py` path, but agents keep `Bash`, so this is not a sandbox, as in 114.
