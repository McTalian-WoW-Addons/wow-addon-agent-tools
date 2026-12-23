**49. fix-ci re-runs a flake once per head, recorded in a PR comment — no step ledger.**

`ci.py classify` reads the required checks from the base branch rules, takes each failed Actions job's failed log, and names a kind. A log with a real signature is `real` even when it also shows a flake line; a log with neither is `unknown`, never a flake. A `guard` job whose only failed step is the hold-label step is `held` (see 218) and does not count. A required check with no Actions log (another app) is `unknown`.

`ci.py rerun` refuses unless the verdict is `flake` and no own comment at line 1 reads `<!-- wow-dev:fix-ci sha=<head> -->`. It posts that comment first, then runs `gh run rerun --failed`, and deletes the comment if the rerun fails, so a rerun cannot repeat for one head and a failed one can be retried. Only the authenticated user's comments count (see R). A new push is a new head, so one more rerun is allowed.

The signature patterns were written from the tools' documented output, not from logs of failed runs in RPGLootFeed or wow-build-tools; the fixtures under `tests/fixtures/ci/` are synthetic. Refine the patterns against real logs as `unknown` verdicts show up.

Rejected: a step ledger of what fix-ci tried (the PR comments and commits already say); unattended dispatch (out of scope); reading logs through `gh pr checks` (it exits non-zero while checks fail or run, so the check-run list that `review.py` already reads is used).
