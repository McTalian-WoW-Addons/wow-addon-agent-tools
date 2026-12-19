**118. Every onboarded repo gets a conventions file — the headings vary, the file does not.**

`CLAUDE.md` must end its Conventions section with a pointer to `docs/agent/conventions.md`, so skipping the file for a repo without Lua left a dangling pointer, and a non-Lua repo (this one, #116) still has rules worth writing down. Onboarding now always writes it. `Structure`, `Testing` and `Packaging` are universal; `WoW API` and `Strings` mean nothing without Lua and are dropped there. Other headings are free, so a repo's own rules (`Scripts`) fit without a template change.

Bullets come from what the repo already enforces (decision docs, lint rules, CI, README), because `has.*` only says which tools exist, not which rules the team keeps. Onboarding asks the owner whether consumers rely on a contract; the answer is the owner's, so it is asked, not guessed.

Rejected: keeping the skip and dropping the `CLAUDE.md` pointer for non-Lua repos. That leaves the repo's rules in no file the agents read. Reviewers for non-Lua conventions stay out of scope (#66).

The file is required for every repo because `CLAUDE.md` always points to it. All three universal headings are always written; one with nothing sourced holds the line `Nothing recorded yet.`, so the file's shape does not depend on a repo's maturity. `WoW API` and `Strings` are the only headings tied to Lua source. A test parses the skill step and the contract row and compares the heading sets, so a reworded rule fails instead of passing on heading names alone.
