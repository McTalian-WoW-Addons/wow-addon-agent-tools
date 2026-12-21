**75. Commit guard follows `cd`, wrappers and git aliases — judge the plain command, or block with a message that says to run it.** Amends G.

- **`cd` before a commit.** R1–R6 take the directory of the commit call from the same `cd` tracking R9/R10 use (a literal, existing path), plus `-C` and `env -C`. They no longer read `cwd` alone. When the directory is unknown (dynamic or missing path, `pushd`, subshell, pipeline, `||`, `$( … )`) only R2, which needs no directory, applies; R1 and R3–R6 allow rather than judge the wrong tree. A false allow there matches how R9/R10 already fail open.
- **Wrappers.** `sudo`/`doas` options (and `-D`/`--chdir`), `env` options (`-C`/`--chdir` is followed like `cd`, `-S` string is parsed, its words and the ones after it taking `env`'s own options, `--` and assignments first) and `bash|sh|zsh|dash|ksh|ash -c '<script>'` are looked into: the script is parsed as a command chain, starting in the directory the wrapper runs in, and a `cd` inside it does not leak out. Nesting stops at four levels (then allows).
- **`env` options.** One table-driven parser reads them for every rule: flags `-i -0 -v` and a lone `-`, value options `-u -C -S -a` (and BSD's `-P`), combined short options (`-iu X`, `-iuX`), the long forms with a value as `=VALUE` or the next word, and long names shortened to a unique prefix, as GNU `env` accepts. An option it does not know, or one missing its value, is unreadable and is handled like an unreadable script (R11, below). The table was checked against GNU coreutils 9.12, which has no `-P`; it is kept because the issue named it and the cost is one skipped word.
- **R11.** A `-c` or `env -S` script the hook cannot read (unparseable, or its first word is a variable or substitution), or an `env` option it cannot read, blocks when the whole command text mentions `git … push|commit` or `gh pr create`; the message says to run the plain command. A string variable such as `CMD="git push -f"; bash -c "$CMD"` is caught this way. Blocking was chosen over allowing because the mention makes a bypass likely, while the cost of a false block is one retry of the plain command.
- **Aliases.** A git subcommand that is not a built-in is looked up with `git config --get alias.<name>` in the target directory and judged as its expansion. A `!` alias is parsed like `bash -c`, run from the repo top level with the call's arguments appended, as git does.

**Not attempted (the guard allows these):**

| Form | Why |
|---|---|
| Alias of an alias | one level only, as the issue specified |
| Alias when the directory is unknown | no repo to read `config` from |
| `git -c alias.x=… x`, `GIT_CONFIG_*` aliases | config injected by the command itself |
| `gh` aliases and extensions | not resolvable without `gh` |
| `eval`, `xargs`, `ssh`, `watch`, `nohup`, `timeout`, `nice`, `exec` | other wrappers; not in the issue |
| Script files (`bash run.sh`), `source` | content not in the command |
| A wrapped script nested more than four deep | bounded recursion |
| A command that cannot be split at all (unterminated quote) | existing rule: unparseable is allowed, except R1–R4 via `COMMIT_RE` |
| Dynamic `-c` scripts that do not mention a guarded command | nothing to judge |

Rejected: resolving aliases and wrappers in separate passes per rule. One expansion step feeds every rule so they cannot disagree about which command ran where.
