# /// script
# requires-python = ">=3.12"
# ///
"""Sweep stale linked worktrees and local branches.

``sweep`` classifies every linked worktree and every local branch no worktree
holds as removable, keep or report. It is a dry run unless ``--apply``, which
writes a recovery file first, never forces a worktree removal and never touches
a remote branch. Rules: skills/git-workflow/REFERENCE.md, worktree-sweep.
Exit codes: 0 ok, 1 fail (nothing was removed), 2 usage.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh

BASE = "origin/main"
BASE_REF = "refs/remotes/origin/main"
DEFAULT_IDLE_DAYS = 3
STATE_REL = ".claude/worktrees/.state"
PROC = Path("/proc")
PRUNABLE_REASON = "prunable: run git worktree prune"
_PROTECTED = ("main", "master")
# Ignored files that may exist nowhere else, and the tool-made directories not searched.
_ENV_PREFIX = ".env"
_REBUILT_DIRS = {"node_modules", ".venv", "venv", ".trunk", ".release"}
_NO_DEFAULT = "no-default: origin/HEAD unreadable"
_ACTIONS = ("removable", "keep", "report")
# Files in a git dir that mean an operation is half done, even with a clean status.
_IN_PROGRESS = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
)


class GitError(Exception):
    """A git call whose answer could not be read."""


class RecoveryError(Exception):
    """The recovery file could not be written, so nothing may be removed."""


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # No optional locks: `git status` must not rewrite an index during a dry run.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        return C.run(["git", *args], cwd=cwd, env=env)
    except OSError as exc:
        return subprocess.CompletedProcess(["git", *args], 127, "", str(exc))


def _git(cwd: Path, *args: str) -> str:
    proc = _run_git(cwd, *args)
    if proc.returncode != 0:
        raise GitError(_first_line(proc.stderr) or f"git {args[0]} failed")
    return proc.stdout.rstrip("\n")


def _first_line(text: str) -> str:
    return text.strip().split("\n")[0]


def _is_ancestor(cwd: Path, ancestor: str, descendant: str) -> bool:
    proc = _run_git(cwd, "merge-base", "--is-ancestor", ancestor, descendant)
    if proc.returncode not in (0, 1):
        raise GitError(_first_line(proc.stderr))
    return proc.returncode == 0


def _has_commit(cwd: Path, sha: str) -> bool:
    return _run_git(cwd, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


# --------------------------------------------------------------------------
# probes
# --------------------------------------------------------------------------


def list_worktrees(cwd: Path) -> list[dict]:
    """Parse ``git worktree list --porcelain``; the first entry is the main checkout."""
    out: list[dict] = []
    for field in _git(cwd, "worktree", "list", "--porcelain", "-z").split("\0"):
        key, _, value = field.partition(" ")
        if key == "worktree":
            out.append(
                {"path": value, "head": None, "branch": None, "locked": False, "prunable": False}
            )
        elif not out:
            continue
        elif key == "HEAD":
            out[-1]["head"] = value
        elif key == "branch":
            out[-1]["branch"] = value.removeprefix("refs/heads/")
        elif key in ("locked", "prunable"):
            out[-1][key] = True
    return out


def local_branches(cwd: Path) -> list[tuple[str, str]]:
    text = _git(cwd, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")
    pairs = (line.split(" ") for line in text.splitlines() if line)
    return [(ref.removeprefix("refs/heads/"), sha) for ref, sha in pairs]


def fetch_origin(main: Path) -> bool:
    """Refresh and prune ``refs/remotes/origin``, and nothing else.

    The refspec is explicit and the rest switched off so that no configuration
    makes the fetch prune tags or local refs, or start git maintenance, which
    prunes worktrees.
    """
    argv = ["-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch", "--prune"]
    argv += ["--no-prune-tags", "--no-tags", "--no-recurse-submodules", "--refmap="]
    argv += ["origin", "+refs/heads/*:refs/remotes/origin/*"]
    return _run_git(main, *argv).returncode == 0


def default_branches(main: Path) -> tuple[str | None, set[str]]:
    """Return (the default branch of origin, every name that must never be deleted).

    The remote is asked first; the local ``origin/HEAD`` answers when it cannot,
    and its branch stays protected either way. The default is None when neither
    can be read.
    """
    prefix = "refs/remotes/origin/"
    ref = _run_git(main, "symbolic-ref", "--quiet", f"{prefix}HEAD").stdout.strip()
    local = ref.removeprefix(prefix) if ref.startswith(prefix) else None
    remote = None
    for line in _run_git(main, "ls-remote", "--symref", "origin", "HEAD").stdout.splitlines():
        if line.startswith("ref: refs/heads/"):
            remote = line.removeprefix("ref: refs/heads/").split("\t")[0]
    default = remote or local
    return default, {*_PROTECTED, *(n for n in (local, remote) if n)}


def _branches_in_operations(main: Path) -> set[str]:
    """Branches that a half-done rebase or bisect in any worktree will return to.

    Such a worktree lists as detached, so ``git worktree list`` does not name them.
    """
    common = Path(_git(main, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    held: set[str] = set()
    for git_dir in (common, *common.glob("worktrees/*")):
        for name in ("rebase-merge/head-name", "rebase-apply/head-name", "BISECT_START"):
            held.update(_lines(git_dir / name))
        held.update(_lines(git_dir / "rebase-merge" / "update-refs"))
    return {line.removeprefix("refs/heads/") for line in held}


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise GitError(str(exc)) from exc


def _inside(path: str | Path, parent: str | Path) -> bool:
    child, top = os.path.realpath(path), os.path.realpath(parent)
    return child == top or child.startswith(top.rstrip(os.sep) + os.sep)


def process_cwds() -> list[str] | None:
    """Every readable ``/proc/<pid>/cwd``; None when ``/proc`` itself is unreadable.

    Another user's process, or one that exits mid-scan, has no readable cwd and
    is skipped.
    """
    try:
        os.readlink(PROC / "self" / "cwd")
        names = os.listdir(PROC)
    except OSError:
        return None
    cwds = []
    for name in names:
        if not name.isdigit():
            continue
        try:
            cwds.append(os.readlink(PROC / name / "cwd"))
        except OSError:
            continue
    return cwds


def _in_use(path: str, cwds: list[str] | None) -> bool:
    return cwds is None or any(_inside(cwd, path) for cwd in cwds)


def _disposable_only(path: Path) -> tuple[bool, bool]:
    """Return (clean, has_check_record) for the worktree at *path*.

    The untracked check record that ``checks.py`` writes does not make a
    worktree dirty. Anything else, a half-done git operation, or a git failure
    does.
    """
    try:
        status = _git(
            path, "status", "--porcelain", "-z", "--untracked-files=all", "--ignore-submodules=none"
        )
        git_dir = Path(_git(path, "rev-parse", "--absolute-git-dir"))
    except GitError:
        return False, False
    entries = [e for e in status.split("\0") if e]
    record = f"?? {C.RECORD_REL}"
    if any(e != record for e in entries):
        return False, False
    if any((git_dir / name).exists() for name in _IN_PROGRESS):
        return False, False
    return True, record in entries


def _env_named(path: Path, name: str) -> bool:
    """True when *name*, or a directory above it, is named ``.env*``.

    A virtualenv of that name is tool output and does not count for what is in it.
    """
    parts = Path(name).parts
    for depth, part in enumerate(parts[:-1], start=1):
        venv = path.joinpath(*parts[:depth]) / "pyvenv.cfg"
        if part.startswith(_ENV_PREFIX) and not venv.is_file():
            return True
    return parts[-1].startswith(_ENV_PREFIX)


def _local_only(path: Path, main: Path) -> list[str]:
    """Ignored files in *path* that may be lost with it.

    Those are ``.env*`` files, by their own name or a directory's, that the main
    checkout has no identical copy of outside *path*, and nested repositories
    (listed as ``dir/``). ``git status`` hides them and ``git worktree remove``
    deletes them. Contents are compared, never returned.
    """
    # Names are filtered here: GIT_LITERAL_PATHSPECS would turn a pathspec off.
    listed = _git(path, "ls-files", "-z", "--others", "--ignored", "--exclude-standard")
    found = []
    for name in sorted(filter(None, listed.split("\0"))):
        if _REBUILT_DIRS.intersection(Path(name).parts[:-1]):
            continue
        nested_repo = name.endswith("/")
        if not nested_repo and not _env_named(path, name):
            continue
        here, there = path / name, main / name
        copied = (
            here.is_file()
            and there.is_file()
            and not _inside(there, path)
            and here.read_bytes() == there.read_bytes()
        )
        if not copied:
            found.append(name)
    return found


def _upstream(main: Path, branch: str) -> str | None:
    """The remote-tracking upstream of *branch*, or None.

    A gone upstream, a local one, and the base itself (set by branching off
    ``origin/main``) are not where the branch gets pushed.
    """
    ref = _git(main, "for-each-ref", "--format=%(upstream)", f"refs/heads/{branch}")
    if not ref.startswith("refs/remotes/") or ref == BASE_REF:
        return None
    if _run_git(main, "rev-parse", "--verify", "--quiet", ref).returncode != 0:
        return None
    return ref


def _on_origin(main: Path, sha: str) -> bool:
    return bool(_git(main, "for-each-ref", "--contains", sha, "refs/remotes/origin"))


def _unpushed(main: Path, branch: str | None, sha: str, prs: list[dict]) -> bool:
    upstream = _upstream(main, branch) if branch else None
    if upstream:
        return _git(main, "rev-list", "--count", f"{upstream}..{sha}") != "0"
    if _is_ancestor(main, sha, BASE_REF):
        return False
    if branch is None:
        return not _on_origin(main, sha)
    for pr in prs:
        head = pr["headRefOid"]
        if head == sha or (_has_commit(main, head) and _is_ancestor(main, sha, head)):
            return False
    return True


def _on_base_line(main: Path, sha: str) -> bool:
    """True when *sha* is on the first-parent history of the base."""
    return sha in _git(main, "rev-list", "--first-parent", BASE_REF).split("\n")


# --------------------------------------------------------------------------
# classify
# --------------------------------------------------------------------------


def _row(kind: str, name: str, path: str | None, branch: str | None, sha: str | None) -> dict:
    return {
        "kind": kind,
        "name": name,
        "path": path,
        "branch": branch,
        "sha": sha,
        "action": "keep",
        "reason": "",
        "pr": None,
    }


def _set(row: dict, action: str, reason: str, pr: dict | None = None) -> dict:
    row["action"], row["reason"] = action, reason
    if pr:
        row["pr"] = {"number": pr["number"], "state": pr["state"], "headSha": pr["headRefOid"]}
    return row


def _gate(row: dict, main: Path, ctx: dict) -> dict:
    """The commit, PR and age rules shared by worktree and branch rows."""
    branch, sha = row["branch"], row["sha"]
    try:
        prs = _gh.prs_for_head(branch) if branch else []
        looked_up = False

        def with_tip_prs() -> None:
            # A PR opened from another branch name has this tip as its head.
            nonlocal prs, looked_up
            if not looked_up:
                looked_up = True
                known = {p["number"] for p in prs}
                prs += [p for p in _gh.prs_for_commit(sha) if p["number"] not in known]

        def ordered() -> tuple[dict | None, dict | None]:
            """The newest PR, and the newest one whose head is this tip."""
            ranked = sorted(prs, key=lambda p: p["number"], reverse=True)
            return (ranked[0] if ranked else None), next(
                (p for p in ranked if p["headRefOid"] == sha), None
            )

        newest, tip = ordered()
        unpushed = _unpushed(main, branch, sha, prs)
        if unpushed and not tip:
            with_tip_prs()
            newest, tip = ordered()
            unpushed = _unpushed(main, branch, sha, prs)
        if unpushed:
            return _set(row, "report", "unpushed", newest)
        opened = next((p for p in prs if p["state"] == "OPEN"), None)
        if opened:
            return _set(row, "keep", "open-pr", opened)
        touched = int(_git(main, "log", "-1", "--format=%ct", sha, "--"))
        if row["path"]:
            touched = max(touched, os.stat(row["path"]).st_mtime)
        if ctx["now"] - touched < ctx["idle_days"] * 86400:
            return _set(row, "keep", "recent", newest)
        if _is_ancestor(main, sha, BASE_REF):
            reason = "no-commits" if _on_base_line(main, sha) else "merged"
            return _set(row, "removable", reason, newest)
        if not tip:
            with_tip_prs()
            newest, tip = ordered()
        if tip:
            if tip["state"] == "MERGED":
                into = tip["baseRefName"]
                if into != ctx["default"] and not _on_origin(main, sha):
                    why = f"pr-merged-elsewhere: into {into}, commit on no origin ref"
                    return _set(row, "report", why, tip)
                return _set(row, "removable", "pr-merged", tip)
            if tip["state"] == "CLOSED":
                return _set(row, "report", "pr-closed", tip)
        return _set(row, "report", "unclassified", newest)
    except _gh.GhError:
        return _set(row, "keep", "gh-failed")
    except (GitError, OSError, KeyError, TypeError, ValueError):
        return _set(row, "keep", "unreadable")


def _classify_worktree(wt: dict, main: Path, others: list[str], ctx: dict) -> dict:
    path = wt["path"]
    row = _row("worktree", Path(path).name, path, wt["branch"], wt["head"])
    if wt["locked"]:
        return _set(row, "keep", "locked")
    if wt["prunable"] or not os.path.isdir(path):
        return _set(row, "report", PRUNABLE_REASON)
    if _inside(ctx["cwd"], path):
        return _set(row, "keep", "current")
    if _in_use(path, ctx["cwds"]):
        return _set(row, "keep", "in-use")
    # Removing this tree would take a worktree nested in it along.
    if any(_inside(other, path) for other in others):
        return _set(row, "report", "unclassified: contains another worktree")
    if not _disposable_only(Path(path))[0]:
        return _set(row, "report", "dirty")
    if wt["branch"] in ctx["protected"]:
        return _set(row, "report", "protected-branch")
    _gate(row, main, ctx)
    if row["action"] != "removable":
        return row
    try:
        found = _local_only(Path(path), main)
    except (GitError, OSError, ValueError):
        return _set(row, "keep", "unreadable")
    return _set(row, "report", f"local-only: {', '.join(found)}") if found else row


def plan(cwd: Path, idle_days: int = DEFAULT_IDLE_DAYS, now: float | None = None) -> dict:
    """Fetch, then classify. Returns ``{"main", "rows"}``."""
    worktrees = list_worktrees(cwd)
    main = Path(worktrees[0]["path"])
    linked = worktrees[1:]
    held = {wt["branch"] for wt in worktrees if wt["branch"]} | _branches_in_operations(main)

    blocked = None
    if not fetch_origin(main):
        blocked = "fetch-failed"
    elif _run_git(main, "rev-parse", "--verify", "--quiet", BASE_REF).returncode != 0:
        blocked = f"no-base: {BASE} not found"
    default, protected = default_branches(main)
    if not blocked and default is None:
        blocked = _NO_DEFAULT
    loose = [(n, s) for n, s in local_branches(main) if n not in held and n not in protected]

    ctx = {
        "default": default,
        "protected": protected,
        "cwd": cwd,
        "idle_days": idle_days,
        "now": time.time() if now is None else now,
        "cwds": process_cwds(),
    }
    rows = []
    for wt in linked:
        if blocked:
            row = _row("worktree", Path(wt["path"]).name, wt["path"], wt["branch"], wt["head"])
            rows.append(_set(row, "keep", blocked))
        else:
            others = [o["path"] for o in linked if o is not wt]
            rows.append(_classify_worktree(wt, main, others, ctx))
    for name, sha in loose:
        row = _row("branch", name, None, name, sha)
        rows.append(_set(row, "keep", blocked) if blocked else _gate(row, main, ctx))
    return {"main": main, "rows": rows}


# --------------------------------------------------------------------------
# apply
# --------------------------------------------------------------------------


def _removal(row: dict) -> dict:
    path, branch, sha = row["path"], row["branch"], row["sha"]
    restore = []
    if branch:
        restore.append(f"git branch {shlex.quote(branch)} {sha}")
    if path and branch:
        restore.append(f"git worktree add {shlex.quote(path)} {shlex.quote(branch)}")
    elif path:
        restore.append(f"git worktree add --detach {shlex.quote(path)} {sha}")
    number = row["pr"]["number"] if row["pr"] else None
    return {"path": path, "branch": branch, "sha": sha, "pr": number, "restore": restore}


def write_recovery(main: Path, rows: list[dict], now: dt.datetime) -> Path:
    """Write the restore commands for *rows* to a new file; never overwrites one."""
    state = main / STATE_REL
    state.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    body = {"main": str(main), "writtenAt": stamp, "removals": [_removal(r) for r in rows]}
    text = json.dumps(body, indent=2) + "\n"
    suffix = 1
    while True:
        tail = "" if suffix == 1 else f"-{suffix}"
        target = state / f"sweep-recovery-{stamp}{tail}.json"
        try:
            with target.open("x", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            return target
        except FileExistsError:
            suffix += 1


def _remove_worktree(row: dict, main: Path) -> str | None:
    """Remove one planned worktree; return why not, or None on success."""
    path = Path(row["path"])
    clean, has_record = _disposable_only(path)
    if not clean:
        return "became dirty"
    if _in_use(row["path"], process_cwds()):
        return "became in-use"
    head = _run_git(path, "rev-parse", "HEAD").stdout.strip()
    if head != row["sha"]:
        return "HEAD moved"
    try:
        found = _local_only(path, main)
    except (GitError, OSError, ValueError) as exc:
        return str(exc)
    if found:
        return f"became local-only: {', '.join(found)}"
    record = path / C.RECORD_REL
    saved = None
    try:
        if has_record:
            saved = record.read_bytes()
            record.unlink()
    except OSError as exc:
        return str(exc)
    proc = _run_git(main, "worktree", "remove", str(path))
    if proc.returncode == 0:
        return None
    if saved is not None and path.is_dir():
        with contextlib.suppress(OSError):
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_bytes(saved)
    return _first_line(proc.stderr)


def _delete_branch(row: dict, main: Path) -> str | None:
    """Delete one planned branch; return why not, or None on success."""
    branch, sha = row["branch"], row["sha"]
    if branch in _PROTECTED:
        return "protected branch"
    tip = _run_git(main, "rev-parse", "--verify", f"refs/heads/{branch}").stdout.strip()
    if tip != sha:
        return "tip moved"
    if row["reason"] == "pr-merged":
        if tip != row["pr"]["headSha"]:
            return "tip differs from the merged PR head"
        proc = _run_git(main, "branch", "-D", branch)
    else:
        proc = _run_git(main, "branch", "-d", branch)
        if proc.returncode != 0:
            proc = _delete_against_base(main, branch, sha) or proc
    return None if proc.returncode == 0 else _first_line(proc.stderr)


def _delete_against_base(
    main: Path, branch: str, sha: str
) -> subprocess.CompletedProcess[str] | None:
    """``git branch -d`` judged against the base instead of a stale local HEAD.

    ``-d`` compares with the upstream, else with the main checkout's HEAD, which
    may lag ``origin/main``. Returns None when the base does not contain *sha*.
    """
    if _run_git(main, "merge-base", "--is-ancestor", sha, BASE_REF).returncode != 0:
        return None
    keys = (f"branch.{branch}.remote", f"branch.{branch}.merge")
    saved = {key: _run_git(main, "config", "--local", "--get-all", key).stdout for key in keys}
    if _run_git(main, "branch", f"--set-upstream-to={BASE}", branch).returncode != 0:
        return None
    proc = _run_git(main, "branch", "-d", branch)
    if proc.returncode != 0:
        for key, values in saved.items():
            _run_git(main, "config", "--local", "--unset-all", key)
            for value in values.splitlines():
                _run_git(main, "config", "--local", "--add", key, value)
    return proc


def apply(planned: dict, now: dt.datetime | None = None) -> Path | None:
    """Remove the removable rows. The recovery file is written before anything goes.

    A row that cannot be removed turns into a report row; a removed one gains
    ``"removed": true``. Returns the recovery file, or None with nothing to do.
    Raises RecoveryError, having removed nothing, when that file cannot be written.
    """
    main = planned["main"]
    targets = [r for r in planned["rows"] if r["action"] == "removable"]
    if not targets:
        return None
    try:
        recovery = write_recovery(main, targets, now or dt.datetime.now(dt.UTC))
    except OSError as exc:
        raise RecoveryError(str(exc)) from exc
    for row in targets:
        if row["kind"] == "worktree":
            error = _remove_worktree(row, main)
            if error:
                _set(row, "report", f"remove-failed: {error}")
                continue
            row["removed"] = True
        if row["branch"]:
            error = _delete_branch(row, main)
            if error:
                _set(row, "report", f"branch-delete-failed: {error}")
                continue
        row["removed"] = True
    return recovery


def sweep(
    cwd: Path,
    do_apply: bool = False,
    idle_days: int = DEFAULT_IDLE_DAYS,
    now: float | None = None,
) -> dict:
    planned = plan(cwd, idle_days, now)
    recovery = apply(planned) if do_apply else None
    rows = planned["rows"]
    return {
        "rows": rows,
        "count": {a: sum(r["action"] == a for r in rows) for a in _ACTIONS},
        "recoveryFile": str(recovery) if recovery else None,
    }


def _print_text(result: dict) -> None:
    for row in result["rows"]:
        action = "removed" if row.get("removed") and row["action"] == "removable" else row["action"]
        pr = f"  PR #{row['pr']['number']} {row['pr']['state']}" if row["pr"] else ""
        print(f"{action:<9}  {row['kind']:<8}  {row['name']}  {row['reason']}{pr}")
    count = result["count"]
    print(", ".join(f"{count[a]} {a}" for a in _ACTIONS))
    if result["recoveryFile"]:
        print(f"recovery file: {result['recoveryFile']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="worktrees.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("sweep", help="classify stale worktrees and branches (dry run)")
    cmd.add_argument("--apply", action="store_true", help="remove the removable rows")
    cmd.add_argument("--idle-days", type=int, default=DEFAULT_IDLE_DAYS, metavar="N")
    cmd.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.idle_days < 0:
        parser.error("--idle-days must be 0 or more")
    C.repo_root()  # exits with the shared "not inside a git repository" message
    try:
        result = sweep(Path.cwd().resolve(), args.apply, args.idle_days)
    except GitError as exc:
        C.die(f"git failed: {exc}", C.FAIL)
    except RecoveryError as exc:
        C.die(f"nothing removed, recovery file not written: {exc}", C.FAIL)
    C.emit(result, args.json, _print_text)
    return C.OK


if __name__ == "__main__":
    sys.exit(main())
