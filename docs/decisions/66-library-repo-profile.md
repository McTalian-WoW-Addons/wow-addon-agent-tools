**66. A toc-less library folder is the addon dir; flavors are declared.** Fixes #66: LibGameTest-1.0 profiled as `kind=lib` with no `addonDir`, `specDir` or flavors, so `lua-convention-reviewer` and `flavor-compat-reviewer` were skipped.

**Detection.** In a `lib` repo, a top-level `<Name>/` holding `<Name>.lua` or `lib.xml` and no toc becomes `addonDir`, one `addons` entry and the `guardPaths`. `addons` is what review globs expand `<AddonDir>` and `<SpecDir>` from, so setting `addonDir` alone would not run the reviewers. A plain `spec/` is also a spec dir.

**Overrides.** `specDir` and `flavors` join `.claude/repo.json`. A library has no `## Interface:` line to derive flavors from, and guessing from README text is fragile. Rejected: parsing flavors from a README or `.pkgmeta`.

**Effect.** `report.py` `inGame` turns on for such a repo, as it does for any repo with an addon dir or flavors.

**What LibGameTest-1.0 needs** (a separate PR in that repo):

```json
{"flavors": [11509, 20506, 50504, 120100]}
```

`docs/agent/conventions.md` outline: structure (`LibGameTest-1.0/` holds `LibGameTest-1.0.lua` and `lib.xml`; embedded through LibStub and the include chain, no toc), module style (no namespace header, no `L` locale table, no `print`/logging convention beyond the library's own), flavor guards (the library must load on every declared flavor), testing (busted specs in `spec/`, `make test`), packaging (`.pkgmeta` ignores `spec`).

**Round 1 amendments.**
- A `kind: lib` override runs the same detection as a detected `lib`; a repo with a toc is never re-read as a library.
- The library folder is the one named like the repo directory or the `.pkgmeta` `package-as`, else the only candidate; embeds-style names (`Libs`, `lib`, `tools`, `vendor` and the like) never qualify, and several unnamed candidates give no `addonDir`. Remaining limit: a library whose folder matches neither the repo name nor `package-as` and sits beside another candidate needs `addonDir` in `.claude/repo.json`; an embeds-named library folder needs it too.
- `specDir` must be an existing repo-relative folder (no absolute path, no `..`, no symlink out of the repo), and `flavors` a non-empty list of known interface numbers; both fail with `USAGE` rather than yield an `unknown-N` flavor.
