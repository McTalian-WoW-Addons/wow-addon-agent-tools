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

**Round 2 amendments.**
- In a repo with no toc addon, `addonDir` in `.claude/repo.json` must name an existing repo-relative folder (the `specDir` checks) and then sets `addonDir`, `guardPaths` and the `addons` entry, so it works for several unnamed candidates and embeds-named folders; otherwise `USAGE`. A repo with a toc keeps its earlier handling of the key.
- The known-flavor check on `flavors` applies to every repo kind, not only libraries; it is not loosened, so a toc-less repo cannot declare an unreleased or unknown band.
- Side effect outside libraries: a repo with no addon folder, a plain `spec/` and a Makefile `test` target now has `has.tests` true and `kind` `lib` instead of `unknown`, because `spec/` counts as a spec folder.
