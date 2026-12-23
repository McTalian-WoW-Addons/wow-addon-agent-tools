**223. `org.py status` shows the quota left — one more key, the same read.** Amends 84.

`status` adds `quota` — `graphql` and `rest`, each `{remaining, limit, resetAt}` — from the same uncounted `gh api rate_limit` read as `quota`, so it costs no counted call. REST is the `core` resource. When that read fails `quota` is `null` and the rest of the output is unchanged, so a quota failure never costs the owner the phase view. Rejected: failing `status` on an unreadable quota, which would lose the phases for a figure that is only informational.
