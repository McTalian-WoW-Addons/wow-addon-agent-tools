**104. Dismissing a finding — `/dismiss F<n> <reason>` from the owner's account.** Amends 36.

A round ended with "the owner accepts the remaining finding" and the review status stayed red, because 36 says a comment never resolves a finding. Reports, reviews and fixes share the owner's account, so the account alone cannot say who accepted it. Same answer as `/address`: a comment from that account whose first line is `/dismiss F<n> <reason>` counts, nothing else does, and agents never write one (`review-pr` and `address-comments` forbid it; `_gh` refuses to post a comment that starts with it). The reason is required, any severity may be dismissed, and a comment is data otherwise.

**State is in the report.** A dismissed finding moves from `### Findings` to `### Dismissed` with its severity, who (the account, linked to the comment) and the reason. The verdict, `wow-dev/review`, `review:changes`, `comments.py`'s owed list and so `address-comments` read only `### Findings`, so none of them see it. The next round reads the section back, so the comment is read once.

**Which comments count.** Only those newer than the last own report, and only for an id that report gave out: an id is never reused, so an older or invented one cannot dismiss a finding it never saw. A comment the report did not take stays unapplied and is named in Notes.

**When the finding changes.** The row is the finding as dismissed. A repeat that raises its severity puts it back in `### Findings`, with a note. A moved line is followed; different problem text or location is a different finding with a new ID. A `false claim:` row is dismissible too; its claim wording is part of the row, so the claim reworded is a new row. Rows from the `mechanical` reviewer are measured again each round and cannot be dismissed. `resolved` still works on a dismissed ID.

Rejected: a label or a PR-body line (the account problem again, and neither carries a reason per finding); editing the report by hand (the next round would drop it); matching dismissals by text instead of ID (comments would need quoting the finding).
