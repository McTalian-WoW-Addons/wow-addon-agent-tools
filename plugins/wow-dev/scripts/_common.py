# /// script
# requires-python = ">=3.12"
# ///
"""Shared helpers for wow-dev plugin scripts.

Stdlib only. Imported by every other script in this directory; never run
directly. See docs/contract.md for the schema this module underpins.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Callable, NoReturn

OK: int = 0
FAIL: int = 1
USAGE: int = 2

PUBLISHING_TYPES: tuple[str, ...] = ("feat", "fix", "perf", "locale", "toc")
DEV_TYPES: tuple[str, ...] = ("build", "chore", "ci", "docs", "refactor", "style", "test")
ALL_TYPES: tuple[str, ...] = PUBLISHING_TYPES + DEV_TYPES + ("revert",)

RECORD_REL: str = ".claude/.last-checks.json"
PROFILE_REL: str = ".claude/repo.json"
# In the git dir of a tree that holds a fork PR's code; a branch cannot write there.
FORK_MARKER: str = "wow-dev-fork-tree"
# Beside it, when the owner said yes to building that tree.
BUILD_APPROVAL: str = "wow-dev-build-approved"


def run(
    cmd: list[str] | str,
    cwd: Path,
    check: bool = False,
    timeout: int = 600,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command and return the completed process with text stdout/stderr.

    A list is executed directly (no shell). A string is executed through the
    shell (``shell=True``) so that pipes, ``&&`` and globs work; callers that
    interpolate untrusted text must pass a list.

    stdout and stderr are captured separately, decoded as UTF-8 with
    ``errors="replace"``, and never inherited from the parent.

    Args:
        cmd: argv list, or a shell command string.
        cwd: working directory; must exist.
        check: when True, raise CalledProcessError on a non-zero return code.
        timeout: seconds before the child is killed; on expiry a
            CompletedProcess with returncode 124 and stderr
            "timeout after {timeout}s" is returned (never an exception).
        env: full environment for the child; None inherits os.environ.

    Returns:
        subprocess.CompletedProcess[str] with .returncode, .stdout, .stderr.
    """
    is_shell = isinstance(cmd, str)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            shell=is_shell,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=cmd, returncode=124, stdout="", stderr=f"timeout after {timeout}s"
        )
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(
            proc.returncode, cmd, output=proc.stdout, stderr=proc.stderr
        )
    return proc


# Linters run many threads at once, far more than a review probe needs.
CHECK_MAX_TASKS: int = 1000


def run_capped(cmd: str, cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    """``run`` for a command that executes the repo's own code: it also gets a
    limit on processes, and what it leaves running is killed.

    Where no process limit can be enforced, only the time limit applies.
    """
    import probe

    def stop(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    # The command has its own session, so a signal to ours does not reach it.
    previous = {signum: signal.signal(signum, stop) for signum in (signal.SIGTERM, signal.SIGHUP)}
    try:
        argv = ["sh", "-c", 'cd "$0" && exec sh -c "$1"', str(cwd), cmd]
        proc = probe.run(argv, timeout=timeout, max_tasks=CHECK_MAX_TASKS, capture=True)
    except probe.LimitError as err:
        print(f"no process limit here, time limit only: {err}", file=sys.stderr)
        return run(cmd, cwd=cwd, timeout=timeout)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    if proc.returncode == probe.TIMEOUT_EXIT:
        proc.stderr = f"{proc.stderr or ''}\ntimeout after {timeout}s"
    return proc


def git(*args: str, cwd: Path) -> str:
    """Run ``git <args>`` in *cwd* and return stdout stripped of a trailing newline.

    Never raises on a non-zero exit: a failed git command returns the empty
    string. Callers that must distinguish "empty result" from "command
    failed" use ``run(["git", ...], cwd)`` directly.
    """
    proc = run(["git", *args], cwd=cwd)
    if proc.returncode != 0:
        return ""
    return proc.stdout.rstrip("\n")


def repo_root(start: Path | None = None) -> Path:
    """Return the absolute git top level containing *start* (default: cwd).

    Resolves symlinks. Raises SystemExit(USAGE) with
    "not inside a git repository: <path>" when ``git rev-parse --show-toplevel``
    fails, so every script inherits the same error text.
    """
    if start is None:
        start = Path.cwd()
    start = start.resolve()
    proc = run(["git", "rev-parse", "--show-toplevel"], cwd=start)
    if proc.returncode != 0:
        die(f"not inside a git repository: {start}", USAGE)
    return Path(proc.stdout.strip()).resolve()


def is_fork_tree(root: Path) -> bool:
    """Whether *root* is a tree ``review.py checkout`` made for a fork PR."""
    git_dir = git("rev-parse", "--absolute-git-dir", cwd=root)
    return bool(git_dir) and (Path(git_dir) / FORK_MARKER).exists()


def refuse_in_fork_tree(root: Path, what: str) -> None:
    """Exit FAIL before anything from a fork PR's tree is run, and also from a
    repository git cannot describe: it could be one."""
    root = Path(root).resolve()
    unreadable = not git("rev-parse", "--absolute-git-dir", cwd=root) and any(
        (folder / ".git").exists() for folder in (root, *root.parents)
    )
    if unreadable:
        die(f"{what} not run: git cannot read {root}, and a fork PR's code is never executed", FAIL)
    if is_fork_tree(root):
        die(f"{what} not run: {root} holds a fork PR's code, which is never executed", FAIL)


def build_approval(root: Path) -> dict | None:
    """``{sha,main}`` when the owner approved building the fork tree *root* at the
    commit it holds now, else None."""
    git_dir = git("rev-parse", "--absolute-git-dir", cwd=root)
    data = read_json(Path(git_dir) / BUILD_APPROVAL) if git_dir else None
    if not data or data.get("sha") != git("rev-parse", "HEAD", cwd=root):
        return None
    return data


def _band(lo: int, hi: int) -> Callable[[int], bool]:
    return lambda i, lo=lo, hi=hi: lo <= i < hi


# ``folder`` is the game install directory a client keeps under the WoW root
# (``_retail_``, ``_classic_era_`` ...), where Interface/ and WTF/ live.
# First match wins: forever (16xxx) must precede classic_era (1xxxx).
# forever's product is provisional: Blizzard serves it on wow_classic_beta
# until it gets its own product ID.
FLAVORS: list[dict] = [
    {
        "band": "16xxx",
        "name": "forever",
        "folder": "_forever_",
        "ref": "origin/forever",
        "product": "wow_classic_beta",
        "match": _band(16000, 17000),
    },
    {
        "band": "1xxxx",
        "name": "classic_era",
        "folder": "_classic_era_",
        "ref": "classic_era",
        "product": "wow_classic_era",
        "match": _band(10000, 20000),
    },
    {
        "band": "2xxxx",
        "name": "tbc_anniversary",
        "folder": "_anniversary_",
        "ref": "origin/classic_anniversary",
        "product": "wow_anniversary",
        "match": _band(20000, 30000),
    },
    {
        "band": "5xxxx",
        "name": "mop_classic",
        "folder": "_classic_",
        "ref": "classic",
        "product": "wow_classic",
        "match": _band(50000, 60000),
    },
    {
        "band": "11xxxx|12xxxx",
        "name": "retail",
        "folder": "_retail_",
        "ref": "live",
        "product": "wow",
        "match": _band(110000, 130000),
    },
]


def flavor_for(interface: int) -> dict:
    """Return the FLAVORS entry whose ``match`` accepts *interface*.

    For an interface in no known band, returns a fresh dict
    ``{"band": None, "name": f"unknown-{interface}", "ref": None,
       "product": None, "match": <always False>}``.
    The returned dict is a copy; mutating it never affects FLAVORS.
    """
    for entry in FLAVORS:
        if entry["match"](interface):
            return dict(entry)
    return {
        "band": None,
        "name": f"unknown-{interface}",
        "ref": None,
        "product": None,
        "match": lambda i: False,
    }


def load_profile(root: Path) -> dict:
    """Return the repo_profile.py schema dict for the repo at *root*.

    Implemented by importing ``repo_profile`` from this directory and calling
    ``repo_profile.build_profile(root)`` in-process — never as a subprocess.
    The import is done inside the function body so that ``repo_profile`` can
    import ``_common`` at module level without a cycle.

    Raises SystemExit(USAGE) when ``.claude/repo.json`` contains an unknown key,
    with the message "unknown key in .claude/repo.json: <key>".
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import repo_profile

    return repo_profile.build_profile(root)


def index_hash(root: Path, paths: list[str]) -> str:
    """Return sha256 hex of ``git ls-files -s -- <paths>`` stdout, run in *root*.

    The digest covers mode, blob sha and stage for every tracked file under
    *paths*, so it changes when packaged content changes and does not change
    when an untracked or ignored file appears. An empty *paths* list yields the
    digest of the empty string (64 hex chars, never "").
    """
    if not paths:
        out = ""
    else:
        proc = run(["git", "ls-files", "-s", "--", *paths], cwd=root)
        out = proc.stdout
    return hashlib.sha256(out.encode("utf-8")).hexdigest()


def write_json(path: Path, obj: dict) -> None:
    """Write *obj* to *path* as UTF-8 JSON, creating parent directories.

    Two-space indent, ``sort_keys=False`` (declaration order is meaningful),
    ``ensure_ascii=False``, trailing newline. Writes to ``<path>.tmp`` and
    ``os.replace``s it into position so a reader never sees a partial file.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(obj, indent=2, sort_keys=False, ensure_ascii=False) + "\n"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    """Return the parsed object at *path*, or None.

    None on: missing file, unreadable file, invalid JSON, or a top-level value
    that is not an object. Never raises.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    return obj


def emit(obj: dict, as_json: bool, text_fn: Callable[[dict], None]) -> None:
    """Print *obj* as one JSON object, or hand it to *text_fn* for prose.

    When *as_json* is True, prints ``json.dumps(obj, indent=2,
    ensure_ascii=False)`` followed by a newline to stdout and returns.
    Otherwise calls ``text_fn(obj)``, which is responsible for all printing.
    Never exits; the caller chooses the exit code.
    """
    if as_json:
        print(json.dumps(obj, indent=2, ensure_ascii=False))
        return
    text_fn(obj)


def die(msg: str, code: int = USAGE) -> NoReturn:
    """Print *msg* to stderr (no trailing period added) and ``sys.exit(code)``."""
    print(msg, file=sys.stderr)
    sys.exit(code)


def hook_input() -> dict:
    """Read one JSON object from stdin and return it; return {} on any problem.

    Reads stdin to EOF. Returns {} when stdin is a TTY, is empty, does not
    parse, or parses to something other than an object. Never raises and never
    blocks longer than the harness hook timeout, because the harness closes the
    pipe. A hook that gets {} must exit OK — an unreadable hook payload is
    never a reason to block a tool call.
    """
    try:
        if sys.stdin.isatty():
            return {}
        data = sys.stdin.read()
    except Exception:
        return {}
    if not data:
        return {}
    try:
        obj = json.loads(data)
    except json.JSONDecodeError:
        return {}
    if not isinstance(obj, dict):
        return {}
    return obj
