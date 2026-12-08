**123. A review probe runs through `probe.py`, under a hard limit on processes and time.** A probe with `HOME` moved to a temp directory made a Volta `node` shim re-run itself until the machine had no processes left. Amends 102.

**A limit, not only the right variables.** `probe.py` keeps the variables shims need, but the next shim or runaway script is unknown, so the cap is what holds. Rejected: keeping `VOLTA_HOME` alone; telling the agent in prose to add a limit.

**A systemd user scope, else `RLIMIT_NPROC`.** The scope caps its own tasks and kills every descendant, including one that starts its own session. Without a usable user manager, the rlimit is set to what the user already runs plus the cap, and the process group is killed. There a descendant that left the group survives, still under the rlimit, and other processes starting at the same time use up the same headroom. Root ignores the rlimit, so there `probe.py` runs nothing.

**The test resolves `node` once, capped.** `test_workflows.py` asks the shim for `process.execPath` through `probe.py` and then runs that binary, so no later call goes through the shim. Where it does not start, the tests skip with the reason.
