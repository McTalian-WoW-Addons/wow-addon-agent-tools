**54. Org review dispatches address rounds — same pick, caps and tracking as reviews.** Amends 52 and 53.

**No limits of its own.** The spawned session runs `address-comments --unattended`, which already holds the scope, the two-round cap and the plain push. Org review only chooses the PR. Every round still follows an owner's pick; nothing chains a review into a fix or back.

**A blocked address session is finished when its round has ended.** The review test does not carry over: the report the round is fixing is already on the PR, so it would call the session finished before it did anything, freeing its slot and offering it for archiving. `org.py needs` reports the newest round as `lastRound`, and `address.py finish` now marks a stopped round `done=no`, so ended is distinct from still working. Only `done=yes` answers feedback, as before. Rejected: the head having moved, which happens before the round waits for CI, and never for a round that changes nothing.

**An unanswered `/address` comment on a clean PR needs `address`.** Amends 52. An unattended round would act on it, so `org.py` asks `address.py`, which counts the `gh` account's comments only. A stale or missing review still comes first.

**No address session during a review.** The push would move the head under it.

**`--local` stays review only.** An address round run here would change this session's checkout, and `/wow-dev:address-comments <n>` already does it attended.
