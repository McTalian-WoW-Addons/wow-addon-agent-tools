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
- `specDir` must be an existing repo-relative folder (no absolute path, no `..`, no symlink anywhere in the path), and `flavors` a non-empty list of known interface numbers; both fail with `USAGE` rather than yield an `unknown-N` flavor.

**Round 2 amendments.**
- In a repo with no toc addon, `addonDir` in `.claude/repo.json` must name an existing repo-relative folder (the `specDir` checks) and then sets `addonDir`, `guardPaths` and the `addons` entry, so it works for several unnamed candidates and embeds-named folders; otherwise `USAGE`. A repo with a toc keeps its earlier handling of the key.
- The known-flavor check on `flavors` applies to every repo kind, not only libraries; it is not loosened, so a toc-less repo cannot declare an unreleased or unknown band.
- Side effect outside libraries: any repo with a plain `spec/` and a Makefile `test` target, a repo with a toc addon included, now has `has.tests` true where it was false (the rule counts `spec/` as a spec folder). In a repo with no addon folder, `kind` becomes `lib` instead of `unknown`. With a toc addon, `kind`, `specDir` and `checks` are unchanged.

**Round 3 amendments.**
- A short whitelist replaces rule-by-rule path checks. `addonDir` (toc-less lib repo) is one visible top-level folder, exactly as spelled, that exists, is not a symlink and is not `spec` or `*_spec`. `specDir` is a plainly written existing folder, nested allowed (`spec/unit`), with no empty, `.` or `..` segment and no symlink in the path; it is checked in every repo kind. A NUL or non-string value fails before any path call. Every failure is `USAGE` with the key and the value. Rejecting all symlinks closes links into `.git` or another folder; a symlink to a folder inside the repo is rejected too, the cost of the short rule.
- `addonDir` in a repo with a toc addon is not validated, as on main.
- Side effect, corrected: any repo with a plain `spec/` and a Makefile `test` target, a toc repo or a go-tool included, now has `has.tests` true where it was false. A go-tool repo with a plain `spec/` also gets `specDir` `spec` (it was null). `kind` and `checks` do not change there; `kind` lib instead of `unknown` only when there is no addon folder.
