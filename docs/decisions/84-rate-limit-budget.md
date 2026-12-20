**84. A rate limit is one named error, and dispatch checks quota before it spawns.** Refs #84.

**One error.** `_gh.RateLimitError` (a `GhError`) is raised for four failures: GraphQL primary (`GraphQL: API rate limit … exceeded`), REST primary (HTTP 403 `API rate limit exceeded`), secondary (HTTP 403 `secondary rate limit`, older `abuse detection`) and HTTP 429. It carries `kind`, `reset` and `reset_at`. `gh` prints no reset header, so a primary limit reads it from `gh api rate_limit`, which GitHub does not count; a secondary limit has none and the message says to wait a few minutes. A `Retry-After` line in `gh`'s output sets the reset on any kind. Handlers print `str(exc)`; the two that rebuilt the message from stderr (`issues.py`, `address.py`) now keep it. Rejected: a second subclass per kind, since callers only ever stop.

**Skills stop.** On `rate limit hit`, review-pr, address-comments, git-workflow, file-issue and stack-pr stop and report the reset time. None retries or writes through `gh api`: the owner denies it, and it spends the quota REST writes do not need. Not changed: flavor-verify, whose file has no room under its byte budget; its errors reach the same scripts.

**Floor.** `org.py quota --live N` fails unless GraphQL remaining ≥ 300 × (N + 1) + 500, and `org-review` runs it before each `create_session`. The 300 is provisional: about 5000 calls an hour over the 16 sessions of the 2026-12-05 incident. Rejected: measuring now, because each measured round costs the quota it measures.

**Not done.** Calls per review and per address round are not measured, so the constants stay a guess to replace with those numbers. `status` was not changed to batch its reads. Preferring REST for bulk reads was not tried.
