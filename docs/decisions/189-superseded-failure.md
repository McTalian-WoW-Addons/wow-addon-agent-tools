**189. A failure a plan replaced stands until every current scenario with its check passes — Amends 173.**

When a new plan on the same commit drops a failed scenario (new id or title, with identical checks on the flavor so no one-to-one match), 173 kept the failure so a plan cannot erase it. It then stayed after every scenario in the new plan passed, because nothing could clear it.

The rule: a failure that no current scenario continues is carried only while some current scenario with the same check is not passing. Once the plan has scenarios with that check on the flavor and all of them pass, the failure is superseded: it moves to `held`, unshown and uncounted, exactly as a dropped pass does. A held failure returns only when a current scenario continues it by the matching 173 describes (same check, id and title, or the same check alone when one scenario on each side has it); otherwise it stays held, unshown and uncounted, so a rename cannot turn a success back into a failure. Only a failure in the live scenarios of the stored record is carried. A check the plan no longer covers at all keeps its failure.

The never-upgrade rule is unchanged: matching is not widened, an ambiguous match stays unanswered, and no pass or failure is copied to a scenario it was not observed for. The pass that clears the failure is each current scenario's own observed answer.

Rejected: matching identical checks by position or by order, which would copy a result to a scenario it was not observed for; an owner command to clear a failure, which adds a path that can hide one.
