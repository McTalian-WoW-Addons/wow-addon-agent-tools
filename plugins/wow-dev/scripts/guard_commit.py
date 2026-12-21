# /// script
# requires-python = ">=3.12"
# ///
"""PreToolUse hook: block a ``git commit``, ``git push`` or ``gh pr`` command
that would break the build, lie about its release type, open a PR the wrong way
or rewrite published history.

Reads one JSON hook payload from stdin (see docs/contract.md and DESIGN.md
§1.5). Exits 0 (silently) to allow the tool call; exits 2 with a short
message on stderr to block it. Never raises: any problem reading the
payload, parsing the command, resolving the repo or a ref, or loading the
profile is treated as "let it through" — this hook only blocks on its eleven
explicit rules (R1-R11).

Deliberately has no dependency on checks.py: the two tiny pieces it needs from
there and from pr.py (reading the checks record, and deciding whether a set of
files "touches packaged content") are reimplemented here directly on top of
_common.py. The title lint is imported from pr.py so the two cannot disagree.
"""

from __future__ import annotations

import contextlib
import io
import re
import shlex
import sys
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
from _shell import split_chain
from pr import _lint_title

# Fallback for a command that cannot be split (unterminated quoting): enough to
# know a commit is being attempted, so R1, R3 and R4 still apply.
COMMIT_RE = re.compile(r"(?:^|[;&|\n]\s*)git\s+(?:-C\s+\S+\s+)?commit\b")

# Words that can precede `git` without changing which program runs.
_PREFIX_WORDS = ("!", "{", "do", "elif", "else", "if", "then", "time", "until", "while")
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")

# git's global options that take their value as the next word.
_GIT_VALUE_OPTIONS = ("-c", "--config-env", "--git-dir", "--namespace", "--work-tree")

_STAGING_SUBCOMMANDS = ("add", "mv", "rm")

# Programs that run a script given to `-c`.
_SHELLS = ("ash", "bash", "dash", "ksh", "sh", "zsh")
# sudo/doas options that take their value as the next word.
_SUDO_VALUE_OPTIONS = ("-C", "-g", "-h", "-p", "-r", "-t", "-T", "-U", "-u", "-R")
_SUDO_DIR_OPTIONS = ("-D", "--chdir")
# Built-in git commands: an alias cannot shadow them, so none is looked up.
_GIT_BUILTINS = frozenset(
    "add am apply archive bisect blame branch bundle checkout cherry-pick clean clone commit config describe"
    " diff fetch fsck gc grep help init log ls-files ls-remote merge mv notes pull push rebase reflog remote"
    " reset restore rev-list rev-parse revert rm show shortlog stash status submodule switch symbolic-ref"
    " tag update-ref worktree".split()
)
_MAX_WRAPPER_DEPTH = 4
# Text that must not run unjudged inside a script the hook cannot read.
_MENTIONS_RE = re.compile(r"\bgit\b[^;&|\n]*\b(?:push|commit)\b|\bgh\s+pr\s+(?:create|new)\b")

_PROTECTED_BRANCHES = ("main", "master")
_PUBLISHED_REF = "refs/remotes/origin/main"

# The spellings Go's flag parser (and so `gh`) reads as false.
_GO_FALSE = ("0", "f", "F", "false", "FALSE", "False")

# Commands that move the shell; only a plain `cd <literal path>` is followed.
_DIR_COMMANDS = ("cd", "chdir", "popd", "pushd", "pop-location", "push-location", "set-location", "sl")

# `git commit` options under which nothing is committed.
_COMMIT_DRY_RUN_OPTIONS = ("--dry-run", "--long", "--porcelain", "--short")

# `git push` options that take their value as the next word.
_PUSH_VALUE_OPTIONS = ("--exec", "--push-option", "--receive-pack", "--repo")
_PUSH_FORCE_OPTIONS = ("--force", "--force-with-lease", "--force-if-includes")

# `gh pr create` / `gh pr edit` options that take a value; any other is a switch.
_GH_VALUE_OPTIONS = {
    "create": (
        "--assignee", "--base", "--body", "--body-file", "--head", "--label", "--milestone",
        "--project", "--recover", "--repo", "--reviewer", "--template", "--title",
    ),
    "edit": (
        "--add-assignee", "--add-label", "--add-project", "--add-reviewer", "--base", "--body",
        "--body-file", "--milestone", "--remove-assignee", "--remove-label", "--remove-project",
        "--remove-reviewer", "--repo", "--title",
    ),
}
_GH_SHORT_OPTIONS = {
    "create": {
        "a": "--assignee", "B": "--base", "b": "--body", "F": "--body-file", "H": "--head",
        "l": "--label", "m": "--milestone", "p": "--project", "R": "--repo", "r": "--reviewer",
        "T": "--template", "t": "--title", "d": "--draft", "h": "--help", "w": "--web",
    },
    "edit": {
        "B": "--base", "b": "--body", "F": "--body-file", "m": "--milestone", "R": "--repo",
        "t": "--title", "h": "--help",
    },
}


class _Blocked(Exception):
    """A rule matched; the arguments are the lines to show."""


def _program_name(word: str) -> str:
    return word.rsplit("/", 1)[-1]


# `env` options (GNU coreutils; `-P` is BSD's). Short ones may be combined (`-iu X`);
# a value is attached (`-uX`) or the next word. Long ones may be shortened to a unique prefix.
_ENV_SHORT_FLAGS = "iv0"
_ENV_SHORT_VALUES = "aCSuP"
_ENV_LONG_FLAGS = ("debug", "help", "ignore-environment", "list-signal-handling", "null", "version")
_ENV_LONG_VALUES = ("argv0", "chdir", "env0-from", "split-string", "unset")
_ENV_LONG_OPTIONAL = ("block-signal", "default-signal", "ignore-signal")  # value only as `=SIG`
_ENV_LONG_SHORT = {"argv0": "a", "chdir": "C", "split-string": "S", "unset": "u"}


def _parse_env(words: list[str], i: int) -> tuple[int, str | None, str | None, bool]:
    """Parse the options after `env` at words[i:].

    Returns (index after the options, last `-C` directory, `-S` string, readable).
    Stops at the `-S` string (the rest is its words). Not readable: an option
    `env` does not have, or one missing its value.
    """
    chdir = split = None
    while i < len(words) and words[i].startswith("-") and words[i] != "--":
        word = words[i]
        i += 1
        if word == "-":  # a lone `-` implies -i
            continue
        if word.startswith("--"):
            name, eq, value = word[2:].partition("=")
            names = _ENV_LONG_FLAGS + _ENV_LONG_VALUES + _ENV_LONG_OPTIONAL
            hits = [n for n in names if n == name] or [n for n in names if n.startswith(name)]
            if len(hits) != 1:
                return len(words), chdir, split, False
            name = hits[0]
            if name in _ENV_LONG_VALUES:
                if not eq:
                    if i >= len(words):
                        return len(words), chdir, split, False
                    value, i = words[i], i + 1
                key = _ENV_LONG_SHORT.get(name)
            elif eq and name in _ENV_LONG_FLAGS:
                return len(words), chdir, split, False
            else:
                key = None
        else:
            key, value = None, ""
            for j, ch in enumerate(word[1:], 1):
                if ch in _ENV_SHORT_VALUES:
                    value = word[j + 1 :]
                    if not value:
                        if i >= len(words):
                            return len(words), chdir, split, False
                        value, i = words[i], i + 1
                    key = ch
                    break
                if ch not in _ENV_SHORT_FLAGS:
                    return len(words), chdir, split, False
        if key == "C":
            chdir = value
        elif key == "S":
            return i, chdir, value, True
    return i, chdir, split, True


def _skip_env_options(words: list[str], i: int) -> int:
    """Return the index after `env`'s options, or the end when they move the
    command elsewhere (`-C`), hide it in a string (`-S`) or are not readable."""
    end, chdir, split, readable = _parse_env(words, i)
    if chdir is not None or split is not None or not readable:
        return len(words)
    return end + (end < len(words) and words[end] == "--")


def _program_args(words: list[str], program: str) -> list[str] | None:
    """Return the arguments of *words* when it runs *program*, else None."""
    i = 0
    while i < len(words):
        if words[i] in _PREFIX_WORDS or _ASSIGNMENT_RE.match(words[i]):
            i += 1
        elif _program_name(words[i]) == "env":
            i = _skip_env_options(words, i + 1)
        elif _program_name(words[i]) == "command":
            i += 1
            while i < len(words) and words[i] in ("-p", "--"):
                i += 1
        else:
            break
    if i >= len(words) or _program_name(words[i]) != program:
        return None
    return words[i + 1 :]


def _parse_git(words: list[str]) -> tuple[str, list[str], list[str]] | None:
    """Return (subcommand, args, -C paths) when *words* is a git invocation."""
    rest = _program_args(words, "git")
    if rest is None:
        return None
    i = 0
    cpaths: list[str] = []
    while i < len(rest) and rest[i].startswith("-"):
        if rest[i] == "-C":
            cpaths += rest[i + 1 : i + 2]
            i += 2
        elif rest[i] in _GIT_VALUE_OPTIONS:
            i += 2
        else:
            i += 1
    if i >= len(rest):
        return None
    return rest[i], rest[i + 1 :], cpaths


def _parse_gh_pr(words: list[str]) -> tuple[str, list[str]] | None:
    """Return ("create" | "edit", args) when *words* is one of those `gh pr` calls."""
    rest = _program_args(words, "gh")
    if rest is None:
        return None
    path: list[str] = []
    i = 0
    while i < len(rest) and len(path) < 2:
        if rest[i] in ("-R", "--repo"):
            i += 2
            continue
        if not rest[i].startswith("-"):
            path.append(rest[i])
        i += 1
    if len(path) < 2 or path[0] != "pr":
        return None
    action = "create" if path[1] == "new" else path[1]
    if action not in _GH_VALUE_OPTIONS:
        return None
    return action, rest[i:]


def _parse_gh_options(action: str, args: list[str]) -> dict[str, str | None]:
    """Return the long name of each option in *args* with its value (None for a
    switch given without `=value`). The last occurrence wins."""
    takes_value = _GH_VALUE_OPTIONS[action]
    short = _GH_SHORT_OPTIONS[action]
    found: dict[str, str | None] = {}
    words = iter(args)
    for tok in words:
        if tok == "--":
            break
        if tok.startswith("--"):
            name, eq, value = tok.partition("=")
            if eq:
                found[name] = value
            else:
                found[name] = next(words, None) if name in takes_value else None
        elif tok.startswith("-"):
            for j in range(1, len(tok)):
                name = short.get(tok[j], f"-{tok[j]}")
                attached = tok[j + 1 :]
                if name in takes_value:
                    found[name] = attached.removeprefix("=") if attached else next(words, None)
                    break
                if attached.startswith("="):
                    found[name] = attached[1:]
                    break
                found[name] = None
    return found


def _split(command: str, tool_name: str) -> list[tuple[list[str], str | None]] | None:
    """Return (argv, join) for each command, or None when it cannot be read."""
    powershell = tool_name == "PowerShell"
    if powershell:
        command = re.sub(r"(?<!`)`\r?\n", " ", command)  # line continuation
    try:
        return split_chain(command, backslash_escapes=not powershell)
    except (ValueError, RecursionError):
        return None


def _operator(join: str) -> str:
    """Return the shell operator in *join*: "&&", "||", "|", "&", ";" or ""."""
    return re.sub(r"[\n()]", "", join)


def _is_dynamic(word: str) -> bool:
    """True when the shell would expand *word*, so its value cannot be read here."""
    return "$" in word or "`" in word


def _change_dir(words: list[str], here: Path | None) -> Path | None:
    """Return where *words*, a directory command, leaves the shell, or None when
    that is not a plain `cd` to a literal, existing directory."""
    if words[0] != "cd":
        return None
    args = [w for w in words[1:] if w not in ("-L", "-P", "--")]
    if len(args) != 1 or args[0] == "-" or _is_dynamic(args[0]):
        return None
    target = Path(args[0]).expanduser()
    if not target.is_absolute():
        if here is None:
            return None
        target = here / target
    return target if target.is_dir() else None


def _move(here: Path | None, path: str) -> Path | None:
    """Return *here* moved by the literal *path*, or None when that is unknown."""
    if _is_dynamic(path):
        return None
    target = Path(path).expanduser()
    if target.is_absolute():
        return target
    return None if here is None else here / target


def _peel(words: list[str], here: Path | None, text: str = "") -> tuple[int, Path | None, str | None, bool]:
    """Skip what precedes the program in *words*.

    Returns (index of the program, directory after `env -C` / `sudo -D`, the
    `env -S` string if any, whether `env` or `sudo` was skipped).
    """
    i = 0
    script: str | None = None
    wrapped = False
    while i < len(words):
        word, name = words[i], _program_name(words[i])
        if word in _PREFIX_WORDS or _ASSIGNMENT_RE.match(word):
            i += 1
        elif name == "command":
            i += 1
            while i < len(words) and words[i] in ("-p", "--"):
                i += 1
        elif name in ("env", "sudo", "doas"):
            wrapped = True
            i += 1
            if name == "env":
                i, chdir, script, readable = _parse_env(words, i)
                if not readable:
                    if _MENTIONS_RE.search(text):
                        _block(
                            "R11 blocked: an env option the hook cannot read comes before a command that mentions git push, git commit or gh pr create",
                            "run the plain command itself, or use only options env documents (-i -0 -v -u -C -S -a)",
                        )
                    return len(words), here, None, wrapped
                if chdir is not None:
                    here = _move(here, chdir)
                if script is not None:
                    return i, here, script, wrapped
            else:
                while i < len(words) and words[i].startswith("-") and words[i] != "--":
                    opt = words[i]
                    value = words[i + 1] if i + 1 < len(words) else ""
                    if opt in _SUDO_DIR_OPTIONS or opt.startswith("--chdir="):
                        here = _move(here, opt.partition("=")[2] or value)
                        i += 1 if "=" in opt else 2
                    else:
                        i += 2 if opt in _SUDO_VALUE_OPTIONS else 1
            if i < len(words) and words[i] == "--":
                i += 1
        else:
            break
    return i, here, script, wrapped


def _shell_script(args: list[str]) -> str | None:
    """Return the script given to a shell's `-c` option, if *args* has one."""
    i = 0
    while i < len(args) and args[i][:1] in ("-", "+"):
        opt = args[i]
        if opt == "--":
            break
        if opt in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            i += 2
            continue
        if not opt.startswith("--") and opt.startswith("-") and "c" in opt[1:]:
            return args[i + 1] if i + 1 < len(args) else None
        i += 1
    return None


def _script_commands(script: str, extra: list[str], here: Path | None, text: str, depth: int, env_split: bool = False):
    """Return the located commands of a shell *script* (with *extra* words
    appended to its last command). Blocks one the hook cannot read that the
    whole command says commits, pushes or opens a PR."""
    try:
        chain = split_chain(script)
    except (ValueError, RecursionError):
        chain = None
    if chain is not None and extra:
        # An empty script leaves only the words after it (`env -S '' git push`).
        chain = [(extra, "")] if not chain else chain[:-1] + [(chain[-1][0] + extra, chain[-1][1])]
    if env_split and chain and chain[0][0][0].startswith("-"):
        # `env -S` words are env's own arguments, so options and `--` come first.
        chain[0] = (["env"] + chain[0][0], chain[0][1])
    if chain == []:
        return None
    if chain is None or _is_dynamic(chain[0][0][0]):
        if _MENTIONS_RE.search(text):
            _block(
                "R11 blocked: a wrapped command that cannot be read mentions git push, git commit or gh pr create",
                "run the plain command itself, without bash -c, env -S or a variable holding the command",
            )
        return None
    if depth >= _MAX_WRAPPER_DEPTH:
        return None
    return _locate(chain, here, text, depth + 1)


def _alias_commands(words: list[str], index: int, here: Path | None, text: str, depth: int):
    """Return the commands a git alias at words[index] stands for, or None when
    it is no alias or cannot be resolved (unknown directory, alias of alias)."""
    call = _parse_git(words)
    if call is None or call[0] in _GIT_BUILTINS or here is None:
        return None
    where = _directory(call[2], here)
    value = _query(where, "config", "--get", f"alias.{call[0]}")
    if not value:
        return None
    if value.startswith("!"):
        top = _query(where, "rev-parse", "--show-toplevel")
        # git appends the alias's arguments to the script.
        return _script_commands(value[1:], words[index + 1 :], Path(top) if top else where, text, depth)
    try:
        expansion = shlex.split(value)
    except ValueError:
        return None
    if not expansion:
        return None
    return [(words[:index] + expansion + words[index + 1 :], "", here)]


def _git_index(words: list[str]) -> int | None:
    """Return the index of the git subcommand in *words*."""
    rest = _program_args(words, "git")
    if rest is None:
        return None
    base = len(words) - len(rest)
    i = 0
    while i < len(rest) and rest[i].startswith("-"):
        i += 2 if rest[i] == "-C" or rest[i] in _GIT_VALUE_OPTIONS else 1
    return base + i if i < len(rest) else None


def _expand(words: list[str], here: Path | None, text: str, depth: int):
    """Return (argv, join, directory) for each command *words* really runs:
    unwrapped from sudo/env, a `-c` script or a git alias, with the directory
    of `env -C`. Joins are "" for the first command (the caller's applies)."""
    index, here, script, wrapped = _peel(words, here, text)
    if script is not None:
        inner = _script_commands(script, words[index:], here, text, depth, env_split=True)
        return inner or [(words, "", here)]
    if index >= len(words):
        return [(words, "", here)]
    program = _program_name(words[index])
    if program in _SHELLS:
        script = _shell_script(words[index + 1 :])
        if script is not None:
            inner = _script_commands(script, [], here, text, depth)
            return inner or [(words, "", here)]
    if wrapped:
        words = [w for w in words[:index] if w in _PREFIX_WORDS] + words[index:]
    if program == "git":
        position = _git_index(words)
        resolved = _alias_commands(words, position, here, text, depth) if position is not None else None
        if resolved:
            return resolved
    return [(words, "", here)]


def _locate(
    chain: list[tuple[list[str], str | None]], start: Path | None, text: str = "", depth: int = 0
) -> list[tuple[list[str], str | None, Path | None]]:
    """Return (argv, join, directory) for each command *chain* runs, looking
    into wrappers and git aliases (see `_expand`).

    A literal `cd` is followed. The directory becomes None (unknown, so rules
    that need it allow) after any other directory command: a dynamic or missing
    path, `pushd`, one in a subshell, pipeline, background job, `||` branch,
    conditional block or `$( ... )`.
    """
    subshell = any(join and ("(" in join or ")" in join) for _, join in chain)
    here = start
    moved_inside = False
    located = []
    for index, (words, join) in enumerate(chain):
        where = None if join is None and moved_inside else here
        for n, (inner, inner_join, inner_dir) in enumerate(_expand(words, where, text, depth)):
            located.append((inner, join if n == 0 else inner_join, inner_dir))
        name = next((w for w in words if w not in _PREFIX_WORDS), "")
        if name.lower() not in _DIR_COMMANDS:
            continue
        if join is None:
            moved_inside = True
            continue
        after = next((j for _, j in chain[index + 1 :] if j is not None), "")
        plain = not subshell and all(_operator(j) in ("", "&&", ";") for j in (join, after))
        here = _change_dir(words, here) if plain else None
    return located


def _directory(cpaths: list[str], here: Path | None) -> Path | None:
    """Return *here* moved by each `-C <path>`; an absolute one makes it known."""
    for cpath in cpaths:
        if Path(cpath).is_absolute():
            here = Path(cpath)
        elif here is not None:
            here = here / cpath
    return here


def _git_calls(
    command: str, located: list[tuple[list[str], str | None, Path | None]] | None, cwd: Path
) -> list[tuple[str, list[str], Path | None]]:
    """Return (subcommand, args, directory) for every git invocation, in the
    order they appear. The directory is None when it cannot be known."""
    if located is None:
        return [("commit", [], cwd)] if COMMIT_RE.search(command) else []
    calls = []
    for words, _join, here in located:
        if call := _parse_git(words):
            calls.append((call[0], call[1], _directory(call[2], here)))
    return calls


def _parse_commit_flags(args: list[str]) -> dict:
    """Parse commit argv tokens into the flags this hook cares about.

    Returns {"no_verify": bool, "all": bool, "amend": bool, "dry_run": bool,
    "message": str | None}.
    The value of `-m`/`--message` (in any spelling) is taken verbatim as a
    single opaque token and never itself scanned for flags, matching the
    "not inside -m text" requirement for R2.
    """
    no_verify = False
    all_flag = False
    amend = False
    dry_run = False
    message: str | None = None
    skip_next = False
    for tok in args:
        if skip_next:
            message = tok
            skip_next = False
            continue
        if tok == "--":
            continue
        if tok == "--no-verify":
            no_verify = True
        elif tok == "--all":
            all_flag = True
        elif tok.startswith("--am") and "--amend".startswith(tok):
            amend = True
        elif tok in _COMMIT_DRY_RUN_OPTIONS:
            dry_run = True
        elif tok in ("-m", "--message"):
            skip_next = True
        elif tok.startswith("--message="):
            message = tok[len("--message=") :]
        elif tok.startswith("--"):
            pass
        elif tok.startswith("-") and len(tok) > 1:
            body = tok[1:]
            j = 0
            while j < len(body):
                ch = body[j]
                if ch == "n":
                    no_verify = True
                elif ch == "a":
                    all_flag = True
                elif ch == "m":
                    rest = body[j + 1 :]
                    if rest:
                        message = rest
                    else:
                        skip_next = True
                    break
                j += 1
    return {"no_verify": no_verify, "all": all_flag, "amend": amend, "dry_run": dry_run, "message": message}


def _commit_type(message: str | None) -> str | None:
    """Return the lowercase conventional-commit type from *message*'s first
    line, or None when it does not look like `type(scope)?: ...`."""
    if not message:
        return None
    first_line = message.splitlines()[0] if message else ""
    m = re.match(r"^([A-Za-z]+)(?:\([^)]*\))?!?:", first_line)
    if not m:
        return None
    return m.group(1).lower()


def _staged_before_commit(calls: list[tuple[str, list[str], Path | None]]) -> str | None:
    """Return the first staging subcommand that runs before a commit in the same
    directory, or None."""
    staged: dict[Path, str] = {}
    for subcommand, _args, where in calls:
        if where is None:
            continue
        where = where.resolve()
        if subcommand in _STAGING_SUBCOMMANDS:
            staged.setdefault(where, subcommand)
        elif subcommand == "commit" and where in staged:
            return staged[where]
    return None


def _matches_guard(path: str, guard_paths: list[str]) -> bool:
    for g in guard_paths:
        if g.endswith("/"):
            if path == g.rstrip("/") or path.startswith(g):
                return True
        elif path == g:
            return True
    return False


def _intersects_guard(paths: list[str], guard_paths: list[str]) -> bool:
    return any(_matches_guard(p, guard_paths) for p in paths)


def _staged_files(root: Path) -> list[str]:
    out = C.git("diff", "--cached", "--name-only", cwd=root)
    return [line for line in out.splitlines() if line]


def _modified_tracked_files(root: Path) -> list[str]:
    out = C.git("diff", "--name-only", cwd=root)
    return [line for line in out.splitlines() if line]


def _untracked_under(root: Path, guard_paths: list[str]) -> list[str]:
    proc = C.run(["git", "ls-files", "--others", "--exclude-standard", "--", *guard_paths], cwd=root)
    if proc.returncode != 0:
        return []
    return [line for line in proc.stdout.splitlines() if line]


def _block(*lines: str) -> NoReturn:
    raise _Blocked(*lines)


def _check_rules(calls: list[tuple[str, list[str], Path | None]], root: Path, profile: dict) -> None:
    kind = profile.get("kind")
    guard_paths = profile.get("guardPaths") or []

    commits = [_parse_commit_flags(args) for subcommand, args, _ in calls if subcommand == "commit"]
    flags = commits[0]

    # R1: current branch is main/master.
    branch = C.git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    if branch in ("main", "master"):
        _block(
            f"R1 blocked: commit on protected branch '{branch}'",
            "create a feature branch first: /wow-dev:git-workflow",
        )

    _check_no_verify(commits)

    if kind == "unknown" or not guard_paths:
        return

    # R6: the hook runs before the command, so staging done by the same command
    # is invisible to R3 to R5. Checked first: their messages would mislead.
    staging = _staged_before_commit(calls)
    if staging:
        _block(
            f"R6 blocked: 'git {staging}' and 'git commit' in one command, so staged files can't be checked",
            f"run 'git {staging}' by itself, then 'git commit' as a separate command",
        )

    # R3: untracked files under the packaged dir(s) break the in-game build.
    untracked = _untracked_under(root, guard_paths)
    if untracked:
        shown = ", ".join(untracked[:5])
        _block(
            "R3 blocked: untracked files under packaged dir would break the build",
            f"files: {shown}",
            "git add them or add to .gitignore",
        )

    staged = _staged_files(root)
    effective = set(staged)
    if any(c["all"] for c in commits):
        effective |= set(_modified_tracked_files(root))
    effective_list = sorted(effective)

    # R4: staged packaged changes must be covered by a passing checks run.
    if _intersects_guard(effective_list, guard_paths):
        record = C.read_json(root / C.RECORD_REL)
        stale = (
            record is None
            or record.get("ok") is not True
            or record.get("indexHash") != C.index_hash(root, guard_paths)
        )
        if stale:
            _block(
                "R4 blocked: staged packaged changes aren't covered by a passing check run",
                "run /wow-dev:run-checks then retry",
            )

    # R5: a publishing type requires a packaged file in the commit.
    commit_type = _commit_type(flags["message"])
    if commit_type in C.PUBLISHING_TYPES and not _intersects_guard(effective_list, guard_paths):
        _block(
            f"R5 blocked: publishing type '{commit_type}' used but no packaged file staged",
            f"allowed dev-only types: {' '.join(C.DEV_TYPES)}",
        )


def _check_no_verify(commits: list[dict]) -> None:
    """R2: --no-verify / -n bypasses commit hooks."""
    if any(c["no_verify"] for c in commits):
        _block(
            "R2 blocked: --no-verify/-n bypasses commit hooks",
            "remove the flag and commit normally",
        )


def _check_commits(calls: list[tuple[str, list[str], Path | None]]) -> None:
    """R1-R6, judged in the directory of the first commit. When that directory
    is unknown only R2, which needs none, applies."""
    commits = [(args, where) for subcommand, args, where in calls if subcommand == "commit"]
    if not commits:
        return
    where = commits[0][1]
    if where is None:
        _check_no_verify([_parse_commit_flags(args) for args, _ in commits])
        return
    root = C.repo_root(where)
    _check_rules(calls, root, C.load_profile(root))


def _query(where: Path | None, *args: str) -> str | None:
    """Return the output of a git query in *where*, or None when it fails or
    the directory is unknown or missing."""
    if where is None:
        return None
    try:
        proc = C.run(["git", *args], cwd=where)
    except OSError:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _is_published(where: Path | None, ref: str) -> bool:
    """True only when *ref* and origin/main both exist and *ref* is its ancestor."""
    return _query(where, "merge-base", "--is-ancestor", ref, _PUBLISHED_REF) is not None


def _check_amend(located: list[tuple[list[str], str | None, Path | None]]) -> None:
    """R9: amending a commit that is already on origin/main."""
    # Directories where an earlier commit must have succeeded for the shell to
    # get this far (joined by `&&` only), so HEAD there is a new, local commit.
    committed: set[Path] = set()
    for words, join, here in located:
        if join is not None and _operator(join) != "&&":
            committed.clear()
        call = _parse_git(words)
        if call is None or call[0] != "commit":
            continue
        where = _directory(call[2], here)
        if where is None:
            continue
        where = where.resolve()
        flags = _parse_commit_flags(call[1])
        exempt = join is not None and where in committed
        if flags["amend"] and not exempt and _is_published(where, "HEAD"):
            _block("R9 blocked: amend of a published commit", "HEAD is published; make a new commit")
        if join is not None and words[0] != "!" and not flags["dry_run"]:
            committed.add(where)


def _parse_push(args: list[str]) -> dict:
    """Return {"force", "dry_run", "all", "tags", "remote", "refspecs"} for `git push` *args*."""
    push = {"force": False, "dry_run": False, "all": False, "tags": False}
    positional: list[str] = []
    repo: str | None = None
    words = iter(args)
    for tok in words:
        if tok == "--":
            positional += words
        elif tok.startswith("--"):
            name, eq, value = tok.partition("=")
            if name in _PUSH_VALUE_OPTIONS and not eq:
                value = next(words, "")
            if name == "--repo":
                repo = value
            elif name.startswith("--forc") and any(o.startswith(name) for o in _PUSH_FORCE_OPTIONS):
                push["force"] = True  # git accepts abbreviated long options
            elif name == "--dry-run":
                push["dry_run"] = True
            elif name in ("--all", "--branches"):
                push["all"] = True
            elif name.startswith("--m") and "--mirror".startswith(name):
                push["all"] = push["force"] = True
            elif name == "--tags":
                push["tags"] = True
        elif tok.startswith("-") and len(tok) > 1:
            for j in range(1, len(tok)):
                if tok[j] == "f":
                    push["force"] = True
                elif tok[j] == "n":
                    push["dry_run"] = True
                elif tok[j] == "o":
                    if j == len(tok) - 1:
                        next(words, None)
                    break
        else:
            positional.append(tok)
    push["remote"] = positional[0] if positional else repo
    push["refspecs"] = positional[1:]
    return push


def _default_target(where: Path | None, remote: str | None) -> tuple[str, str | None] | None:
    """Return (branch, remote-tracking ref) that a push without a refspec updates."""
    current = _query(where, "symbolic-ref", "--quiet", "--short", "HEAD")
    if current is None:
        return None
    ref = _query(where, "rev-parse", "--symbolic-full-name", "@{push}")
    if ref and (remote is None or ref.startswith(f"refs/remotes/{remote}/")):
        short = ref.removeprefix("refs/remotes/")
        branch = short.removeprefix(f"{remote}/") if remote else short.partition("/")[2]
        return branch, ref
    return current, f"refs/remotes/{remote}/{current}" if remote else None


def _forced_targets(push: dict, where: Path | None) -> list[tuple[str, str | None]]:
    """Return (branch, remote-tracking ref) for each branch *push* would force."""
    remote = push["remote"]
    if not push["refspecs"]:
        if not push["force"] or push["tags"] or (remote and _is_dynamic(remote)):
            return []
        target = _default_target(where, remote)
        return [target] if target else []
    targets: list[tuple[str, str | None]] = []
    for refspec in push["refspecs"]:
        if not (push["force"] or refspec.startswith("+")):
            continue
        source, colon, destination = refspec.removeprefix("+").partition(":")
        branch = destination if colon else source
        if not colon and branch in ("HEAD", "@"):
            branch = _query(where, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
        branch = branch.removeprefix("refs/heads/").removeprefix("heads/")
        if branch and not _is_dynamic(branch):
            targets.append((branch, f"refs/remotes/{remote or 'origin'}/{branch}"))
    return targets


def _forces_every_branch(push: dict, where: Path | None) -> bool:
    """True when *push* force-updates branches without naming them, main included."""
    if push["force"] and push["all"]:
        return True
    if push["force"] and not push["refspecs"] and not push["tags"]:
        return _query(where, "config", "--get", "push.default") == "matching"
    for refspec in push["refspecs"]:
        if not (push["force"] or refspec.startswith("+")):
            continue
        refspec = refspec.removeprefix("+")
        if refspec == ":":
            return True
        destination = refspec.rpartition(":")[2]
        if "*" in destination and (
            not destination.startswith("refs/") or destination.startswith(("refs/heads/", "refs/*"))
        ):
            return True
    return False


def _check_pushes(located: list[tuple[list[str], str | None, Path | None]]) -> None:
    """R10: a force push that rewrites published history."""
    for words, _join, here in located:
        call = _parse_git(words)
        if call is None or call[0] != "push":
            continue
        push = _parse_push(call[1])
        if push["dry_run"]:
            continue
        # An unknown directory still lets a push that names main be judged.
        where = _directory(call[2], here)
        if _forces_every_branch(push, where):
            _block("R10 blocked: force push of all branches", "never rewrite published history")
        for branch, ref in _forced_targets(push, where):
            if branch in _PROTECTED_BRANCHES or (ref and _is_published(where, ref)):
                _block(f"R10 blocked: force push to '{branch}'", "never rewrite published history")


def _check_gh(commands: list[list[str]]) -> None:
    """R7: PRs open as drafts. R8: a literal PR title must pass the title lint."""
    for words in commands:
        call = _parse_gh_pr(words)
        if call is None:
            continue
        action, args = call
        options = _parse_gh_options(action, args)
        if "--help" in options:
            continue
        if action == "create" and ("--draft" not in options or options["--draft"] in _GO_FALSE):
            fix = "open PRs as drafts: add --draft"
            if "--web" in options:
                fix = "gh rejects --draft with --web: drop --web and pass --draft with --title and --body-file"
            _block("R7 blocked: 'gh pr create' without --draft", fix)
        title = options.get("--title")
        if title is None or _is_dynamic(title):
            continue
        lint = _lint_title(title)
        if not lint["ok"]:
            _block(f"R8 blocked: invalid PR title: {'; '.join(lint['errors'])}", "see /wow-dev:git-workflow")


def main() -> int:
    payload = C.hook_input()
    if not payload:
        return C.OK

    tool_name = payload.get("tool_name")
    if tool_name not in ("Bash", "PowerShell"):
        return C.OK

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return C.OK

    command = tool_input.get("command")
    if not isinstance(command, str) or not any(w in command for w in ("commit", "push", "pr", "git")):
        return C.OK

    cwd_raw = payload.get("cwd")
    if not isinstance(cwd_raw, str) or not cwd_raw:
        return C.OK

    try:
        chain = _split(command, tool_name)
        located = None if chain is None else _locate(chain, Path(cwd_raw), command)
        calls = _git_calls(command, located, Path(cwd_raw))
    except _Blocked as blocked:
        print(*blocked.args, sep="\n", file=sys.stderr)
        return 2
    except Exception:
        return C.OK

    commands = [words for words, _join, _here in located or []]
    checks = (
        lambda: _check_commits(calls),
        lambda: _check_amend(located or []),
        lambda: _check_pushes(located or []),
        lambda: _check_gh(commands),
    )
    for check in checks:
        try:
            # C.die() prints before raising; a skipped rule must not add its
            # error text to a later rule's block message.
            with contextlib.redirect_stderr(io.StringIO()):
                check()
        except _Blocked as blocked:
            print(*blocked.args, sep="\n", file=sys.stderr)
            return 2
        except (Exception, SystemExit):
            # A repo, profile or git problem must never block a command; it
            # only skips the rules that needed it.
            continue

    return C.OK


if __name__ == "__main__":
    sys.exit(main())
