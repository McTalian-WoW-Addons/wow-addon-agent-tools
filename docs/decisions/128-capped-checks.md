**128. A review round limits the PR code it runs: `--capped` for `checks.py` and `i18n.py check`, `probe.py` for the rest.** Only the correctness reviewer and its refuter were told to use `probe.py`; the claim sweep and other refuters ran code with no limit. Amends 123.

**Opt-in, for reviews only.** `report.py mechanical` passes `--capped`, and every reviewer, sweep and refuter brief of a non-fork PR says to. Without the flag both scripts run as before: an author's checks, and a consuming repo's, may start daemons or use the user bus. Rejected: limiting every run.

**In the scripts for repository commands.** The command keeps the caller's environment and `HOME`, which tests and linters need, and gets a larger task cap than a probe, because linters run many threads. Rejected: wrapping these two in `probe.py`, whose empty environment and small cap would fail healthy checks.

**No user bus inside.** A nested probe would otherwise open a sibling scope outside the outer cap and kill.

**A limit reached is never a pass.** A command still holding its output at the time limit fails even if it exited 0. In a scope, a refused fork fails it too. With an rlimit a refused fork cannot be counted, so a command that ignores one and exits 0 passes.

**Weaker machines.** With no systemd scope, only the process group is killed: a child that started its own session survives, and a hard kill of the script leaves the time limit to coreutils `timeout` where installed. With no process limit at all (root without a user manager, no `resource` module, or an rlimit under which nothing starts), the command runs under the time limit only, nothing left behind is killed, and the output and report say so. `probe.py` still refuses there. Rejected: refusing, which would leave those reviews with no checks.

**Ad-hoc code is still an instruction.** The fan-out refuses non-fork arguments without the `probe.py` path, but agents keep `Bash`, so this is not a sandbox, as in 114.
