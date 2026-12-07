# Decisions

One file per decision: the rationale behind this repo's choices.

## Adding one

1. Create `<issue>-<slug>.md` here, where `<issue>` is the number of the issue being worked. With no issue, use the PR number.
2. Start it with `**<issue>. Title — summary.**`, then the rationale and the alternative rejected.
3. Leave earlier entries as written. To change one, add a new file that says `Amends <id>`.

No index and no letters to reserve: a shared list would make every open PR conflict. Files named with letters predate this rule.

Rationale removed from a hot-path file goes here too, under the same naming. Files named `displaced-*` hold the earlier ones.
