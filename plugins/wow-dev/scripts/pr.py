# /// script
# requires-python = ">=3.12"
# ///
"""PR mechanics: commit typing, title lint, merge-label read-back, PR creation.

See docs/contract.md for the repo_profile.py schema this depends on, and
docs/agent/decisions.md-style rationale (none lives here on purpose).
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

TITLE_RE = re.compile(
    r"""^(feat|fix|perf|locale|toc|build|chore|ci|docs|refactor|style|test|revert)"""
    r"""(\([a-z0-9._-]+\))?!?: [a-z0-9`'"].*$"""
)

_OK_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
_BLOCKING_MISMATCH = {"unparsable", "publishing-type-without-packaged-change", "fixup-or-wip"}


def _is_packaged_path(path: str, guard_paths: list[str]) -> bool:
    for g in guard_paths:
        if g.endswith("/"):
            if path == g[:-1] or path.startswith(g):
                return True
        elif path == g:
            return True
    return False


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def _changed_files(args, root: Path) -> list[str]:
    if args.range_:
        return _lines(C.git("diff", "--name-only", args.range_, cwd=root))
    if args.files:
        return list(args.files)
    return _lines(C.git("diff", "--cached", "--name-only", cwd=root))


def _classify(files: list[str], guard_paths: list[str]) -> tuple[list[str], list[str]]:
    packaged_files = [f for f in files if _is_packaged_path(f, guard_paths)]
    other_files = [f for f in files if not _is_packaged_path(f, guard_paths)]
    return packaged_files, other_files


def cmd_touches_packaged(args, root: Path) -> int:
    profile = C.load_profile(root)
    guard_paths = profile["guardPaths"]
    files = _changed_files(args, root)
    packaged_files, other_files = _classify(files, guard_paths)

    packaged = None if not guard_paths else bool(packaged_files)
    allowed_types = list(C.ALL_TYPES) if packaged else list(C.DEV_TYPES)

    result = {
        "packaged": packaged,
        "packagedFiles": packaged_files,
        "otherFiles": other_files,
        "allowedTypes": allowed_types,
    }

    def _text(obj: dict) -> None:
        print(f"packaged: {obj['packaged']}")
        for f in obj["packagedFiles"]:
            print(f"  packaged: {f}")
        for f in obj["otherFiles"]:
            print(f"  other: {f}")
        print("allowedTypes: " + ", ".join(obj["allowedTypes"]))

    C.emit(result, args.json, _text)
    return C.OK


def _lint_title(title: str) -> dict:
    if "\n" in title or "\r" in title:
        return {"ok": False, "type": None, "errors": ["multi-line title"]}
    m = TITLE_RE.match(title)
    if not m:
        return {
            "ok": False,
            "type": None,
            "errors": ["does not match required format: type(scope)?: description"],
        }
    errors: list[str] = []
    if len(title) > 72:
        errors.append("warning: title exceeds 72 characters")
    return {"ok": True, "type": m.group(1), "errors": errors}


def cmd_lint_title(args, root: Path) -> int:
    result = _lint_title(args.title)

    def _text(obj: dict) -> None:
        print(f"{'ok' if obj['ok'] else 'FAIL'}: type={obj['type']}")
        for e in obj["errors"]:
            print(f"  {e}")

    C.emit(result, args.json, _text)
    return C.OK if result["ok"] else C.FAIL


def _commit_touches_packaged(sha: str, root: Path, guard_paths: list[str]) -> bool | None:
    if not guard_paths:
        return None
    text = C.git("diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha, cwd=root)
    files = _lines(text)
    return any(_is_packaged_path(f, guard_paths) for f in files)


def cmd_lint_commits(args, root: Path) -> int:
    profile = C.load_profile(root)
    guard_paths = profile["guardPaths"]

    # A commit the base already holds under another SHA (an earlier rebase-merge) is not this PR's.
    base, sep, head = args.range.partition("..")
    if sep and base and head and not head.startswith("."):
        spec = ["--cherry-pick", "--right-only", f"{base}...{head}"]
    else:
        spec = [args.range]
    proc = C.run(["git", "log", "--format=%H%x1f%s", *spec], cwd=root)
    listed = _lines(proc.stdout)
    if spec != [args.range]:
        # Every empty commit has the same patch, so --cherry-pick cannot tell them apart: keep them all.
        every = _lines(C.run(["git", "log", "--format=%H%x1f%s", f"{base}..{head}"], cwd=root).stdout)
        have = {line.partition("\x1f")[0] for line in listed}
        empty = [
            line
            for line in every
            if line.partition("\x1f")[0] not in have
            and not _lines(C.git("diff-tree", "--no-commit-id", "--name-only", "-r", "--root", line.partition("\x1f")[0], cwd=root))
        ]
        listed = [line for line in every if line in listed or line in empty]
    commits = []
    for line in listed:
        sha, _, subject = line.partition("\x1f")
        m = TITLE_RE.match(subject)
        type_ = m.group(1) if m else None
        is_fixup = subject.startswith(("fixup!", "squash!", "wip"))
        packaged = _commit_touches_packaged(sha, root, guard_paths)
        ok = type_ is not None

        mismatch: list[str] = []
        if is_fixup:
            mismatch.append("fixup-or-wip")
        elif not ok:
            mismatch.append("unparsable")
        if ok:
            if type_ in C.PUBLISHING_TYPES and packaged is False:
                mismatch.append("publishing-type-without-packaged-change")
            elif type_ in C.DEV_TYPES and packaged is True:
                mismatch.append("dev-type-with-packaged-change")

        commits.append(
            {
                "sha": sha,
                "subject": subject,
                "type": type_,
                "ok": ok,
                "packaged": packaged,
                "mismatch": mismatch,
            }
        )

    rebase_valid = all(not (_BLOCKING_MISMATCH & set(c["mismatch"])) for c in commits)
    types_present = {c["type"] for c in commits if c["type"]}
    publishes = bool(types_present & set(C.PUBLISHING_TYPES))
    if "feat" in types_present:
        release_type = "minor"
    elif types_present & (set(C.PUBLISHING_TYPES) - {"feat"}):
        release_type = "patch"
    else:
        release_type = "none"

    result = {
        "commits": commits,
        "rebaseValid": rebase_valid,
        "publishes": publishes,
        "releaseType": release_type,
    }

    def _text(obj: dict) -> None:
        for c in obj["commits"]:
            status = "ok" if c["ok"] else "FAIL"
            mismatch = ", ".join(c["mismatch"]) if c["mismatch"] else "-"
            print(
                f"{c['sha'][:7]} {status} type={c['type']} packaged={c['packaged']} "
                f"mismatch={mismatch} {c['subject']}"
            )
        print(f"rebaseValid: {obj['rebaseValid']}")
        print(f"publishes: {obj['publishes']}")
        print(f"releaseType: {obj['releaseType']}")

    C.emit(result, args.json, _text)
    return C.OK if rebase_valid else C.FAIL


def _is_merge_label(name) -> bool:
    return name in ("squash-valid", "rebase-valid") or str(name).startswith("release:")


def _labels_in_use(root: Path, on_pr: set) -> bool:
    """False only when the repo is known to define no merge or release label.
    A label on the PR, or a label list that cannot be read, counts as in use."""
    if any(_is_merge_label(n) for n in on_pr):
        return True
    proc = C.run(["gh", "label", "list", "--json", "name", "--limit", "1000"], cwd=root)
    if proc.returncode != 0:
        return True
    try:
        defined = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return True
    if not isinstance(defined, list):
        return True
    return any(_is_merge_label(d.get("name")) for d in defined if isinstance(d, dict))


def cmd_labels(args, root: Path) -> int:
    proc = C.run(
        ["gh", "pr", "view", str(args.pr_number), "--json", "labels,title,statusCheckRollup"],
        cwd=root,
    )
    if proc.returncode != 0:
        C.die(f"gh pr view failed: {proc.stderr.strip()}", C.FAIL)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        C.die("gh pr view returned invalid JSON", C.FAIL)

    label_names = {label.get("name") for label in data.get("labels", [])}
    in_use = _labels_in_use(root, label_names)
    squash_valid = "squash-valid" in label_names
    rebase_valid = "rebase-valid" in label_names

    release = None
    for name in label_names:
        if name and name.startswith("release:"):
            release = name.split("release:", 1)[1]
            break

    rollup = data.get("statusCheckRollup") or []
    if not rollup:
        checks_passed = None
    else:
        checks_passed = all(entry.get("conclusion") in _OK_CONCLUSIONS for entry in rollup)

    mismatch_suspected = in_use and bool(checks_passed) and not squash_valid and not rebase_valid

    result = {
        "labelsInUse": in_use,
        "squashValid": squash_valid if in_use else None,
        "rebaseValid": rebase_valid if in_use else None,
        "release": release,
        "checksPassed": checks_passed,
        "mismatchSuspected": mismatch_suspected,
    }

    def _text(obj: dict) -> None:
        for key, value in obj.items():
            print(f"{key}: {value}")

    C.emit(result, args.json, _text)
    return C.OK


def cmd_create(args, root: Path) -> int:
    if not args.body_file.is_file():
        C.die(f"body file not found: {args.body_file}", C.USAGE)

    lint = _lint_title(args.title)
    if not lint["ok"]:
        C.die(f"invalid PR title: {'; '.join(lint['errors'])}", C.FAIL)

    create_cmd = [
        "gh",
        "pr",
        "create",
        "--title",
        args.title,
        "--body-file",
        str(args.body_file),
        "--base",
        args.base,
    ]
    if not args.ready:
        create_cmd.append("--draft")
    proc = C.run(create_cmd, cwd=root)
    if proc.returncode != 0:
        C.die(f"gh pr create failed: {proc.stderr.strip()}", C.FAIL)

    view = C.run(["gh", "pr", "view", "--json", "number,title,url"], cwd=root)
    if view.returncode != 0:
        C.die(f"gh pr view failed: {view.stderr.strip()}", C.FAIL)
    try:
        data = json.loads(view.stdout)
    except json.JSONDecodeError:
        C.die("gh pr view returned invalid JSON", C.FAIL)

    if data.get("title") != args.title:
        C.die(
            f"created PR title mismatch: expected {args.title!r}, got {data.get('title')!r}",
            C.FAIL,
        )

    def _text(obj: dict) -> None:
        print(f"PR #{obj.get('number')}: {obj.get('title')}")
        print(obj.get("url", ""))

    C.emit(data, args.json, _text)
    return C.OK


def _guard(command: str, root: Path) -> None:
    """Judge *command* as the PreToolUse hook would; die with its reason when it blocks."""
    payload = json.dumps({"tool_name": "Bash", "cwd": str(root), "tool_input": {"command": command}})
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parent / "guard_commit.py")],
        input=payload,
        capture_output=True,
        text=True,
        cwd=root,
    )
    if proc.returncode == 2:
        C.die(f"blocked by the commit guard: {proc.stderr.strip()}", C.FAIL)


def cmd_commit_push(args, root: Path) -> int:
    """Stage *paths*, commit, push without force. The guard judges the commit and the push."""
    commit = ["git", "commit"]
    for message in args.message:
        commit += ["-m", message]
    push = ["git", "push", "--set-upstream", args.remote, "HEAD"]

    if args.remote.startswith("-"):
        C.die(f"not a remote name: {args.remote}", C.USAGE)
    # Names are files, not pathspecs: no globs, no ':' magic.
    env = dict(os.environ, GIT_LITERAL_PATHSPECS="1")

    def staged(*limit: str) -> set[str]:
        out = C.run(["git", "diff", "--cached", "--name-only", "-z", "--no-renames", *(["--", *limit] if limit else [])], cwd=root, env=env)
        return {f for f in out.stdout.split("\0") if f}

    before = staged()

    def unstage() -> None:
        # Only what this call staged; entries staged before it stay.
        added = sorted(staged() - before)
        if added:
            C.run(["git", "restore", "--staged", "--", *added], cwd=root, env=env)

    proc = C.run(["git", "add", "--", *args.paths], cwd=root, env=env)
    if proc.returncode != 0:
        unstage()
        C.die(f"git add failed: {proc.stderr.strip()}", C.FAIL)
    # The guard judges the whole index, so it must hold only the named paths; git
    # resolves how each path is spelled.
    extra = sorted(staged() - staged(*args.paths))
    if extra:
        unstage()
        C.die(f"other files are already staged: {', '.join(extra)}", C.FAIL)
    for argv in (commit, push):
        # The commit is judged after staging (the checks record is compared with the
        # staged files); the push is judged only once the commit exists.
        try:
            _guard(shlex.join(argv), root)
        except SystemExit:
            unstage()
            raise
        proc = C.run(argv, cwd=root)
        if proc.returncode != 0:
            C.die(f"git {argv[1]} failed: {(proc.stderr or proc.stdout).strip()}", C.FAIL)
    head = C.run(["git", "rev-parse", "--short", "HEAD"], cwd=root).stdout.strip()
    result = {"commit": head, "pushed": True, "paths": list(args.paths)}
    C.emit(result, args.json, lambda obj: print(f"committed {obj['commit']} and pushed"))
    return C.OK


def _common_parser() -> argparse.ArgumentParser:
    """A fresh --root/--json/--text parser, usable as a parent on the top-level
    parser and on every subparser, so ``--root``/``--json`` work whether given
    before or after the subcommand name."""
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--root", type=Path, default=None)
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--text", action="store_true")
    return p


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="pr.py",
        description="Commit typing, title lint, merge labels, PR creation.",
        parents=[_common_parser()],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_tp = sub.add_parser("touches-packaged", parents=[_common_parser()])
    g = p_tp.add_mutually_exclusive_group()
    g.add_argument("--staged", action="store_true")
    g.add_argument("--range", dest="range_", metavar="A..B")
    g.add_argument("--files", nargs="+", metavar="FILE")

    p_lt = sub.add_parser("lint-title", parents=[_common_parser()])
    p_lt.add_argument("title")

    p_lc = sub.add_parser("lint-commits", parents=[_common_parser()])
    p_lc.add_argument("range", metavar="A..B")

    p_lb = sub.add_parser("labels", parents=[_common_parser()])
    p_lb.add_argument("pr_number", type=int)

    p_cr = sub.add_parser("create", parents=[_common_parser()])
    p_cr.add_argument("--title", required=True)
    p_cr.add_argument("--body-file", required=True, type=Path)
    p_cr.add_argument("--base", default="main")
    state = p_cr.add_mutually_exclusive_group()
    state.add_argument("--draft", action="store_true", help="the default; accepted for old callers")
    state.add_argument("--ready", action="store_true", help="open the PR ready for review")

    p_cp = sub.add_parser("commit-push", parents=[_common_parser()])
    p_cp.add_argument("--message", "-m", action="append", required=True, help="one per paragraph")
    p_cp.add_argument("--remote", default="origin")
    p_cp.add_argument("paths", nargs="+", metavar="PATH")

    args = parser.parse_args()
    root = args.root.resolve() if args.root else C.repo_root(Path.cwd())

    if args.command == "touches-packaged":
        return cmd_touches_packaged(args, root)
    if args.command == "lint-title":
        return cmd_lint_title(args, root)
    if args.command == "lint-commits":
        return cmd_lint_commits(args, root)
    if args.command == "labels":
        return cmd_labels(args, root)
    if args.command == "create":
        return cmd_create(args, root)
    if args.command == "commit-push":
        return cmd_commit_push(args, root)
    return C.USAGE  # pragma: no cover - argparse `required=True` prevents this


if __name__ == "__main__":
    sys.exit(main())
