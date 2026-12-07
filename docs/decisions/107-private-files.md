**107. Review probes stay out of private files — an instruction, plus redaction at render.**

The report is public, and a claim sweep read the user's settings and a transcript to prove claims. Every review agent and the fan-out prompt state the limit; what needs a private file is `unproven`. Instructions are not a guarantee, so `report.py render` also withholds any row citing a home-directory path, and any claim whose probe names a transcript, run record, settings file or credentials: the leaked rows mostly named those without a path. Only the probe is searched, so an `unproven` row can still say what the owner has to check.

Withholding the whole row, not just the path: the other cells hold what was read there. Refusing to render was rejected: the orchestrator writes `fanout-<n>.json` whole and may not edit it, so the round could only abort. The cost is a withheld row when reviewed code itself names such a path or file.

Only free-text cells are ever rewritten, never a verdict, severity, ID, name or the plan's tags and cases, so a matching bug can lose text but cannot change what a report decides. A withheld `false` claim stays `false`, so it still gates. A withheld finding carries a short hash of its original text, so two never merge. A `resolved` reason that would be withheld resolves nothing.

Path and source matching is a backstop to the agents' read limit. It does not catch every form, and no list of the gaps is complete. Examples of what it leaves uncaught:

| Left | Why |
| --- | --- |
| Content quoted with neither a path nor a named source | nothing to match |
| Relative private paths (`.ssh/…`, `.claude/projects/…`, `$XDG_CONFIG_HOME/…`, a single `../name`) | they look like ordinary repo paths |
| Commands that print secrets (`printenv`, `gh auth token`) | an open-ended list; the agents' limit covers them |
| Quoting tricks such as `<tree>/".."/x` | nobody writes this by accident |
| The `claim` cell and the plan: only the path is replaced | the claim quotes the PR's own public text |
| A path with a space is replaced up to the space | no reliable end to match |

Still over-withheld: `$HOME` or a settings file named by reviewed code itself, and an XML `/root` node. Only text is lost, not severity or gating.

Permission-level sandboxing is out of scope.
