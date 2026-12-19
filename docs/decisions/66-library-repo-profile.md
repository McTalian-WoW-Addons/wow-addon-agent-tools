**66. A toc-less library folder is the addon dir; flavors are declared.** Fixes #66: LibGameTest-1.0 profiled as `kind=lib` with no `addonDir`, `specDir` or flavors, so `lua-convention-reviewer` and `flavor-compat-reviewer` were skipped.

**Detection.** In a `lib` repo, a top-level `<Name>/` holding `<Name>.lua` or `lib.xml` and no toc becomes `addonDir`, one `addons` entry and the `guardPaths`. `addons` is what review globs expand `<AddonDir>` and `<SpecDir>` from, so setting `addonDir` alone would not run the reviewers. A plain `spec/` is also a spec dir.

**Overrides.** `specDir` and `flavors` join `.claude/repo.json`. A library has no `## Interface:` line to derive flavors from, and guessing from README text is fragile. Rejected: parsing flavors from a README or `.pkgmeta`.

**Effect.** `report.py` `inGame` turns on for such a repo, as it does for any repo with an addon dir or flavors.

**What LibGameTest-1.0 needs** (a separate PR in that repo):

```json
{"flavors": [11509, 20506, 50504, 120100]}
```

`docs/agent/conventions.md` outline: structure (`LibGameTest-1.0/` holds `LibGameTest-1.0.lua` and `lib.xml`; embedded through LibStub and the include chain, no toc), module style (no namespace header, no `L` locale table, no `print`/logging convention beyond the library's own), flavor guards (the library must load on every declared flavor), testing (busted specs in `spec/`, `make test`), packaging (`.pkgmeta` ignores `spec`).
