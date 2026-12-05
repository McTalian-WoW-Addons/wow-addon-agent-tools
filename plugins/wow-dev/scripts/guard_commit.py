# /// script
# requires-python = ">=3.12"
# ///
"""PreToolUse hook: block a ``git commit`` that would break the build or lie
about its release type.

Reads one JSON hook payload from stdin (see docs/contract.md and DESIGN.md
§1.5). Exits 0 (silently) to allow the tool call; exits 2 with a short
message on stderr to block it. Never raises: any problem reading the
payload, resolving the repo, or loading the profile is treated as "let the
commit through" — this hook only blocks on its six explicit rules (R1-R6).

Deliberately has no dependency on checks.py or pr.py: the two tiny pieces it
needs from them (reading the checks record, and deciding whether a set of
files "touches packaged content") are reimplemented here directly on top of
_common.py.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
from _shell import split_commands

# Fallback for a command that cannot be split (unterminated quoting): enough to
# know a commit is being attempted, so R1, R3 and R4 still apply.
COMMIT_RE = re.compile(r"(?:^|[;&|\n]\s*)git\s+(?:-C\s+\S+\s+)?commit\b")

# Words that can precede `git` without changing which program runs.
_PREFIX_WORDS = ("!", "{", "do", "elif", "else", "if", "then", "time", "until", "while")
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")

# git's global options that take their value as the next word.
_GIT_VALUE_OPTIONS = ("-c", "--config-env", "--git-dir", "--namespace", "--work-tree")

_STAGING_SUBCOMMANDS = ("add", "mv", "rm")


def _parse_git(words: list[str]) -> tuple[str, list[str], list[str]] | None:
    """Return (subcommand, args, -C paths) when *words* is a git invocation."""
    i = 0
    while i < len(words) and (words[i] in _PREFIX_WORDS or _ASSIGNMENT_RE.match(words[i])):
        i += 1
    if i >= len(words) or words[i] != "git":
        return None
    i += 1
    cpaths: list[str] = []
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C":
            cpaths += words[i + 1 : i + 2]
            i += 2
        elif words[i] in _GIT_VALUE_OPTIONS:
            i += 2
        else:
            i += 1
    if i >= len(words):
        return None
    return words[i], words[i + 1 :], cpaths


def _git_calls(command: str, tool_name: str) -> list[tuple[str, list[str], list[str]]]:
    """Return every git invocation in *command*, in the order they appear."""
    try:
        commands = split_commands(command, backslash_escapes=tool_name != "PowerShell")
    except (ValueError, RecursionError):
        return [("commit", [], [])] if COMMIT_RE.search(command) else []
    return [call for words in commands if (call := _parse_git(words))]


def _parse_commit_flags(args: list[str]) -> dict:
    """Parse commit argv tokens into the flags this hook cares about.

    Returns {"no_verify": bool, "all": bool, "message": str | None}.
    The value of `-m`/`--message` (in any spelling) is taken verbatim as a
    single opaque token and never itself scanned for flags, matching the
    "not inside -m text" requirement for R2.
    """
    no_verify = False
    all_flag = False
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
    return {"no_verify": no_verify, "all": all_flag, "message": message}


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


def _block(*lines: str) -> None:
    for line in lines:
        print(line, file=sys.stderr)
    sys.exit(2)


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
    if not isinstance(command, str) or "commit" not in command:
        return C.OK

    cwd_raw = payload.get("cwd")
    if not isinstance(cwd_raw, str) or not cwd_raw:
        return C.OK

    try:
        calls = _git_calls(command, tool_name)
        cpaths = next((c for subcommand, _, c in calls if subcommand == "commit"), None)
        if cpaths is None:
            return C.OK
        start = _resolve_start(cpaths, cwd_raw)
        root = C.repo_root(start)
    except SystemExit:
        return C.OK
    except Exception:
        return C.OK

    try:
        profile = C.load_profile(root)
    except SystemExit:
        return C.OK
    except Exception:
        return C.OK

    try:
        _check_rules(calls, cwd_raw, root, profile)
    except SystemExit as exc:
        # Only our own _block() raises SystemExit(2) inside _check_rules;
        # propagate that (and only that) as the hook's real exit code.
        return exc.code if isinstance(exc.code, int) else C.FAIL
    except Exception:
        # Any unexpected failure while evaluating the rules (e.g. a git
        # command misbehaving) must never block a commit.
        return C.OK

    return C.OK


if __name__ == "__main__":
    sys.exit(main())
