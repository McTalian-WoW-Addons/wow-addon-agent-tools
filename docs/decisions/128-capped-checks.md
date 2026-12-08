**128. A review round limits the PR code it runs: `--capped` for `checks.py` and `i18n.py check`, `probe.py` for the rest.** Only the correctness reviewer and its refuter were told to use `probe.py`; the claim sweep and other refuters ran code with no limit. Amends 123.

**Opt-in, for reviews only.** `report.py mechanical` passes `--capped`, and every reviewer, sweep and refuter brief of a non-fork PR says to. Without the flag both scripts run as before: an author's checks, and a consuming repo's, may start daemons or use the user bus. Rejected: limiting every run.

**In the scripts for repository commands.** The command keeps the caller's environment, user bus variables aside, and `HOME`, which tests and linters need. Its task cap, where there is one, is larger than a probe's, because linters run many threads. Rejected: wrapping these two in `probe.py`, whose empty environment and small cap would fail healthy checks.

**No user bus inside, on every capped path.** A nested probe would otherwise open a sibling scope outside the outer cap and kill.

**Reaching a limit fails, where it can be seen.** A command still holding its output at the time limit fails even if it exited 0. In a scope, a fork refused before the command's own shell exits fails it too. Gaps: a fork refused later, in a background job, is not counted, and with an rlimit no refused fork is, so such a command can pass.

**No scope, with an rlimit.** Only the command's process group is killed: a child in its own process group (under a nested `timeout`, say) or its own session survives. If the script is hard-killed while the command's shell is still running, coreutils `timeout`, where installed, kills that group five seconds after the time limit; what the shell leaves behind after exiting is then not killed.

**No process limit** (for example root without a user manager, no `resource` module, or an rlimit under which nothing starts). The command runs under the time limit only, and the output and report say so. `probe.py` still refuses for root without a user manager; under such an rlimit it starts a command that then cannot fork, and without `resource` it fails to start (exit 1). Rejected: refusing, which would leave those reviews with no checks.

- With coreutils `timeout`: while the command's shell is still running, it kills the process group at the limit, also after the script is killed or interrupted, so an interrupted command runs on until then. A child in its own process group or session survives, as does one left behind by a shell that exited first.
- Without it (Windows included): only the shell is killed at the limit, what it started can run on, and an interrupted or hard-killed script leaves no limit on it.

**The group is killed by what `timeout` runs, not by `timeout -s KILL`.** In uutils, the default on recent Ubuntu, that option kills only the direct child. `timeout` sends its default signal and a small wrapper kills the group.

**Ad-hoc code is still an instruction.** The fan-out refuses non-fork arguments without the `probe.py` path, but agents keep `Bash`, so this is not a sandbox, as in 114.
