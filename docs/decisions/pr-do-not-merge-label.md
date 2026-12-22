**do-not-merge label. A PR carrying `do not merge` fails the required `guard` check.**

- Label: `do not merge` (red, already in the repo).
- Hold: add it in the PR sidebar or GitHub mobile app; remove it to release. Each change re-runs `guard`, which reads the labels from the event payload (no API call).
- `release-guard.yml` concurrency cancels an older run of the same PR, so the newest label state decides the check.
- It is a hold, not a lock: org admins and integrations can bypass the ruleset.
- Other repos need the same workflow change.
- Rejected: editing the ruleset (an owner settings change) and a new required check (needs a ruleset edit).
