**185. The rlimit's headroom is not fixed, and the chain test does not depend on it.** `RLIMIT_NPROC` is compared with all of the user's tasks, so without a scope a probe gets more than its cap when other tasks exit after they were counted, as well as less when others start. Amends 123.

**The limit stays.** It is still a hard ceiling: the count at start plus the cap. Rejected: lowering the margin, which other tasks exiting would still widen and healthy probes would hit.

**The test fixes the outcome.** Its rlimit case counts 0 tasks with a cap of 1, so the first fork is refused; separate tests check that the command's limit is the count plus the cap, and that the count is at most what `ps` lists plus 500, so a larger over-count fails. Rejected: a longer chain or retries, which only make the failure rarer.
