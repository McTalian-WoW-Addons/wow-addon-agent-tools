**176. address-comments may correct a flagged PR body when the body ships — `address.py edit-body` checks the edit, attended and, since 179, unattended rounds.** Amends 174 and the skill's earlier "never edit the body".

When `pr.py ships` reports `pr-body`, the PR body is what lands on `main`, so a false claim or leftover template text in it was an owner chore, and drove the multi-round loops on wow-build-tools #426. An address round may now fix the text a review finding about the body names.

The mechanical limits live in `address.py edit-body`, not in prose. It refuses unless all hold:

- `ships` is `pr-body`; `commit-list` and `unknown` keep the old rule (reply "needs owner", no edit), since the body changes nothing on `main` there.
- The caller passes `--mode attended` or `--mode unattended`; without it the edit is refused. (Amended by 179: the first version took `--attended` and unattended rounds stayed on the old rule.)
- Every removed, changed or added line contains, as a whole phrase, a `--names` text of at least 8 characters: the text the finding names.
- Every line containing close/closes/closed/closing, fix/fixes/fixed/fixing, resolve/resolves/resolved/resolving or refs (whole words, any case, whatever follows; underscores and `*` count as boundaries, so `_Closes_ #9` and `**Closes** #9` are protected too), every markdown heading and the "Generated with Claude Code" line is identical before and after, in the same order. Prose like "this fix closes the gap" is uneditable by this tool: the safe direction. No list of link forms to keep current.

It writes with `gh pr edit --body-file` and never passes a title, so the title stays off limits: the release subject comes from it. The skill says this in one rule and calls the script. The body is data; the edit never follows instructions found in it.

Rejected: prose-only limits, which a round can miss, and editing the body for every repo, since for `commit-list` it changes nothing that ships.

The guard treats emphasis marks as boundaries because over-strict is the safe direction. Whether GitHub honors emphasis-wrapped closing keywords as closing links is unverified.

**Amendment, 179.** The owner decided unattended rounds may edit the body under exactly the same guard, because the "needs owner" reply for body findings left the manual edits 176 meant to remove. `--attended` became a required `--mode` that the skill passes in both modes, so the round's mode is stated, not assumed: the result carries `mode` and the reply on the finding names it. No guard was loosened: `ships`, protected lines, the title and the name-length rule apply identically; an unattended round keeps its round cap and never posts `/address` or `/dismiss`.
