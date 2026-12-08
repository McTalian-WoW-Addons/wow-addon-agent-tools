**128. `checks.py` and `i18n.py` limit what they run, and every review brief names `probe.py` for the rest.** Only the correctness reviewer and its refuter were told to use `probe.py`; the claim sweep and other refuters ran code with no limit. Amends 123.

**In the scripts for repository commands.** Whoever calls them, the command gets the process and time limit and what it leaves running is killed, with no brief to obey. It keeps the caller's environment and `HOME`, which tests and linters need. Rejected: wrapping these two in `probe.py`, whose empty environment and small task cap would fail healthy checks.

**A larger task cap than a probe's.** Linters run many threads at once; the cap only has to stop a chain long before the machine does.

**No process limit, no refusal.** Where neither a systemd scope nor `RLIMIT_NPROC` works (root without a user manager), the check runs under the time limit only and says so. `probe.py` still refuses there. Rejected: refusing, which would stop the checks a commit needs.

**Ad-hoc code is still an instruction.** Every reviewer, sweep and refuter brief of a non-fork PR names `probe.py`, and the fan-out refuses arguments without its path. Agents keep `Bash`, so this is not a sandbox, as in 114.
