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
profile is treated as "let it through" — this hook only blocks on its ten
explicit rules (R1-R10).

Deliberately has no dependency on checks.py: the two tiny pieces it needs from
there and from pr.py (reading the checks record, and deciding whether a set of
files "touches packaged content") are reimplemented here directly on top of
_common.py. The title lint is imported from pr.py so the two cannot disagree.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
from _shell import split_commands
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

_PROTECTED_BRANCHES = ("main", "master")
_PUBLISHED_REF = "refs/remotes/origin/main"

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
        "T": "--template", "t": "--title", "d": "--draft", "h": "--help",
    },
    "edit": {
        "B": "--base", "b": "--body", "F": "--body-file", "m": "--milestone", "R": "--repo",
        "t": "--title", "h": "--help",
    },
}


class _Blocked(Exception):
    """A rule matched; the arguments are the lines to show."""


def _program_args(words: list[str], program: str) -> list[str] | None:
    """Return the arguments of *words* when it runs *program*, else None."""
    i = 0
    while i < len(words) and (words[i] in _PREFIX_WORDS or _ASSIGNMENT_RE.match(words[i])):
        i += 1
    if i >= len(words) or words[i] != program:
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


def _split(command: str, tool_name: str) -> list[list[str]] | None:
    """Return the argv of each command in *command*, or None when it cannot be read."""
    try:
        return split_commands(command, backslash_escapes=tool_name != "PowerShell")
    except (ValueError, RecursionError):
        return None


def _git_calls(command: str, commands: list[list[str]] | None) -> list[tuple[str, list[str], list[str]]]:
    """Return every git invocation in *commands*, in the order they appear."""
    if commands is None:
        return [("commit", [], [])] if COMMIT_RE.search(command) else []
    return [call for words in commands if (call := _parse_git(words))]


def _parse_commit_flags(args: list[str]) -> dict:
    """Parse commit argv tokens into the flags this hook cares about.

    Returns {"no_verify": bool, "all": bool, "amend": bool, "message": str | None}.
    The value of `-m`/`--message` (in any spelling) is taken verbatim as a
    single opaque token and never itself scanned for flags, matching the
    "not inside -m text" requirement for R2.
    """
    no_verify = False
    all_flag = False
    amend = False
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
        elif tok == "--amend":
            amend = True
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
    return {"no_verify": no_verify, "all": all_flag, "amend": amend, "message": message}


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


def _resolve_start(cpaths: list[str], cwd_raw: str) -> Path:
    """Return the directory a git call runs in: *cwd_raw*, moved by each of its
    `-C <path>` options in turn."""
    start = Path(cwd_raw)
    for cpath in cpaths:
        start = start / cpath
    return start


def _staged_before_commit(calls: list[tuple[str, list[str], list[str]]], cwd_raw: str) -> str | None:
    """Return the first staging subcommand that runs before a commit in the same
    directory, or None."""
    staged: dict[Path, str] = {}
    for subcommand, _args, cpaths in calls:
        where = _resolve_start(cpaths, cwd_raw).resolve()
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


def _check_rules(calls: list[tuple[str, list[str], list[str]]], cwd_raw: str, root: Path, profile: dict) -> None:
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

    # R2: --no-verify / -n bypasses commit hooks.
    if any(c["no_verify"] for c in commits):
        _block(
            "R2 blocked: --no-verify/-n bypasses commit hooks",
            "remove the flag and commit normally",
        )

    if kind == "unknown" or not guard_paths:
        return

    # R6: the hook runs before the command, so staging done by the same command
    # is invisible to R3 to R5. Checked first: their messages would mislead.
    staging = _staged_before_commit(calls, cwd_raw)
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


def _check_commits(calls: list[tuple[str, list[str], list[str]]], cwd_raw: str) -> None:
    cpaths = next((c for subcommand, _, c in calls if subcommand == "commit"), None)
    if cpaths is None:
        return
    root = C.repo_root(_resolve_start(cpaths, cwd_raw))
    _check_rules(calls, cwd_raw, root, C.load_profile(root))


def _query(where: Path, *args: str) -> str | None:
    """Return the output of a git query in *where*, or None when it fails."""
    proc = C.run(["git", *args], cwd=where)
    return proc.stdout.strip() if proc.returncode == 0 else None


def _is_published(where: Path, ref: str) -> bool:
    """True only when *ref* and origin/main both exist and *ref* is its ancestor."""
    return _query(where, "merge-base", "--is-ancestor", ref, _PUBLISHED_REF) is not None


def _check_amend(calls: list[tuple[str, list[str], list[str]]], cwd_raw: str) -> None:
    """R9: amending a commit that is already on origin/main."""
    committed: set[Path] = set()
    for subcommand, args, cpaths in calls:
        if subcommand != "commit":
            continue
        where = _resolve_start(cpaths, cwd_raw).resolve()
        # After an earlier commit in this command, HEAD is a new, unpublished one.
        if where not in committed and _parse_commit_flags(args)["amend"] and _is_published(where, "HEAD"):
            _block("R9 blocked: amend of a published commit", "HEAD is published; make a new commit")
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
            elif name in _PUSH_FORCE_OPTIONS:
                push["force"] = True
            elif name == "--dry-run":
                push["dry_run"] = True
            elif name in ("--all", "--branches", "--mirror"):
                push["all"] = True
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


def _is_dynamic(word: str) -> bool:
    """True when the shell would expand *word*, so its value cannot be read here."""
    return "$" in word or "`" in word


def _default_target(where: Path, remote: str | None) -> tuple[str, str | None] | None:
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


def _forced_targets(push: dict, where: Path) -> list[tuple[str, str | None]]:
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


def _check_pushes(calls: list[tuple[str, list[str], list[str]]], cwd_raw: str) -> None:
    """R10: a force push that rewrites published history."""
    for subcommand, args, cpaths in calls:
        if subcommand != "push":
            continue
        push = _parse_push(args)
        if push["dry_run"]:
            continue
        if push["all"] and push["force"]:
            _block("R10 blocked: force push of all branches", "never rewrite published history")
        where = _resolve_start(cpaths, cwd_raw)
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
        if action == "create" and ("--draft" not in options or options["--draft"] in ("false", "0")):
            _block("R7 blocked: 'gh pr create' without --draft", "open PRs as drafts: add --draft")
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
    if not isinstance(command, str) or not any(w in command for w in ("commit", "push", "pr")):
        return C.OK

    cwd_raw = payload.get("cwd")
    if not isinstance(cwd_raw, str) or not cwd_raw:
        return C.OK

    try:
        commands = _split(command, tool_name)
        calls = _git_calls(command, commands)
    except Exception:
        return C.OK

    checks = (
        lambda: _check_commits(calls, cwd_raw),
        lambda: _check_amend(calls, cwd_raw),
        lambda: _check_pushes(calls, cwd_raw),
        lambda: _check_gh(commands or []),
    )
    for check in checks:
        try:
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
