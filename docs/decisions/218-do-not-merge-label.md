**218. do-not-merge label — a PR carrying `do not merge` fails the required `guard` check.**

- Label: `do not merge` (red, already in the repo).
- Hold: add it in the PR sidebar or GitHub mobile app; remove it to release. Each change re-runs `guard`, which reads the labels from the event payload (no API call).
- `release-guard.yml` concurrency cancels an older run of the same PR, so the newest label state decides the check.
- It is a hold, not a lock: org admins and integrations can bypass the ruleset.
- Other repos need the same workflow change.
- Reach: `pull_request` runs the workflow file from the merge ref, so the hold applies to other PRs only once this change is on main. A PR opened before then gets the check after it is updated (a new push, or an edited or reopened event, re-runs `guard` with the merged workflow).
- Known limit: labels come from the event payload, so a manual re-run of an older run replays that event's labels and can go green while the label is on. The newest event's run stays red and is the one to trust. After adding the label, do not re-run older `guard` runs; remove the label to unblock. Permissions are not widened to read labels live.
- Rejected: editing the ruleset (an owner settings change) and a new required check (needs a ruleset edit).
