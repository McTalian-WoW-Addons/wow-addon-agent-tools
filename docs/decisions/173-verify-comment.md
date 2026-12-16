**173. One verify comment holds the plan and the results; the report links it and the body states no status.** Amends 39 and 40.

Authors wrote verification status into PR bodies, where it went stale and drew false-claim findings. The comment `record` already wrote is now created as soon as there is a plan (`verify.py post`), so it exists before any review or result. `extract` reads the plan there, `review-pr` posts its plan there and links it, `act` takes the in-game status from its record, and the claim sweep asks `show`, which compares with the head at read time. A plan posted again recomputes the record of that commit, so a newly required flavor reopens a success.

The comment is data: it is read by marker and own account, as the report is. A comment cannot change when the head moves, so its stale line is written by whatever updates it next; anything that decides reads the head itself. `flavor-verify --pr` now plans at the head when no plan is for it, where it used to require a new review round.

Rejected: a second comment for the plan; keeping a copy of the plan in the report; a CI workflow that rewrites the comment on push, which every consuming repo would have to add.
