# /// script
# requires-python = ">=3.12"
# ///
"""PR mechanics: commit typing, title lint, merge-label read-back, PR creation.

See docs/contract.md for the repo_profile.py schema this depends on, and
docs/agent/decisions.md-style rationale (none lives here on purpose).
"""

import argparse
import json
import re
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
    # A merge commit is not retyped, and a rebase drops it: it gets no mismatch.
    merges = set(_lines(C.run(["git", "log", "--merges", "--format=%H", args.range], cwd=root).stdout))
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
        is_merge = sha in merges
        ok = type_ is not None or is_merge

        mismatch: list[str] = []
        if is_merge:
            pass
        elif is_fixup:
            mismatch.append("fixup-or-wip")
        elif not ok:
            mismatch.append("unparsable")
        if ok and not is_merge:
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
                "merge": is_merge,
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


def _repo_settings(root: Path) -> dict | None:
    """The repo's merge settings from one read-only call, or None when unreadable."""
    try:
        proc = C.run(["gh", "api", "repos/{owner}/{repo}"], cwd=root)
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


_METHODS = {"squash": "allow_squash_merge", "rebase": "allow_rebase_merge", "merge": "allow_merge_commit"}


def _pages(text: str) -> list | None:
    """The rows of every page ``gh api --paginate`` printed, or None."""
    decoder, rows, pos = json.JSONDecoder(), [], 0
    text = text.strip()
    if not text:
        return None
    while pos < len(text):
        try:
            page, pos = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            return None
        if not isinstance(page, list):
            return None
        rows += page
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return rows


def _rule_methods(rule: dict) -> set[str] | None | bool:
    """The methods one rule allows, None when it restricts none, False when malformed."""
    kind = rule.get("type")
    if kind == "required_linear_history":
        return set(_METHODS) - {"merge"}
    if kind not in ("pull_request", "merge_queue"):
        return None
    params = rule.get("parameters")
    if not isinstance(params, dict):
        return False
    if kind == "merge_queue":
        method = params.get("merge_method")
        methods = [method.lower()] if isinstance(method, str) else False
    else:
        methods = params.get("allowed_merge_methods")
        if methods is None:
            return None
    if not isinstance(methods, list) or not all(isinstance(m, str) and m in _METHODS for m in methods):
        return False
    return set(methods)


def _ruleset_methods(root: Path, branch: str) -> list[str] | None | bool:
    """Merge methods the branch's ruleset rules allow: a list, None for no
    restriction, False when unreadable or malformed."""
    try:
        proc = C.run(["gh", "api", "--paginate", f"repos/{{owner}}/{{repo}}/rules/branches/{branch}"], cwd=root)
    except OSError:
        return False
    if proc.returncode != 0:
        return False
    rules = _pages(proc.stdout)
    if rules is None or not all(isinstance(r, dict) for r in rules):
        return False
    allowed = None
    for rule in rules:
        methods = _rule_methods(rule)
        if methods is False:
            return False
        if methods is not None:
            allowed = methods if allowed is None else allowed & methods
    return None if allowed is None else sorted(allowed)


def merge_methods(root: Path, branch: str = "main") -> dict:
    """The merge methods a PR into *branch* can use: the repo settings
    intersected with what the branch's ruleset rules allow (read only).
    ``known`` is false when either answer is unreadable, malformed or leaves no
    method; ``methods`` is then empty."""
    out = {"known": False, "methods": [], "settings": [], "ruleset": None}
    data = _repo_settings(root)
    if data is None:
        return out
    flags = {m: data.get(key) for m, key in _METHODS.items()}
    if not all(isinstance(v, bool) for v in flags.values()):
        return out
    out["settings"] = [m for m, on in flags.items() if on]
    ruleset = _ruleset_methods(root, branch)
    if ruleset is False:
        return out
    out["ruleset"] = ruleset
    methods = out["settings"] if ruleset is None else [m for m in out["settings"] if m in ruleset]
    out["methods"], out["known"] = methods, bool(methods)
    return out


def commit_type_severity(methods: dict) -> str:
    """How hard per-commit type findings count: ``none`` when only squash is
    possible (the PR title is judged), ``info`` when rebase or a merge commit is
    possible beside squash or the methods are unknown, else ``full``."""
    if not methods.get("known"):
        return "info"
    possible = set(methods["methods"])
    if possible == {"squash"}:
        return "none"
    return "info" if "squash" in possible else "full"


def cmd_merge_methods(args, root: Path) -> int:
    def _text(obj: dict) -> None:
        print(f"methods: {', '.join(obj['methods']) if obj['known'] else 'unknown'}")

    C.emit(merge_methods(root, args.base), args.json, _text)
    return C.OK


def ships(root: Path) -> dict:
    """Which text a squash merge puts on the base branch, from the repo's merge
    settings (read only). ``unknown`` (unreadable, squash off, rebase or merge
    commits also allowed, or a title/message pair that is neither pr-body nor
    commit-list) is treated as the commit list. Any title with
    COMMIT_MESSAGES is ``commit-list``."""
    out = {"ships": "unknown", "bodyShips": False, "squashTitle": None, "squashMessage": None}
    data = _repo_settings(root)
    if data is None or data.get("allow_squash_merge") is False:
        return out
    squash_only = data.get("allow_rebase_merge") is False and data.get("allow_merge_commit") is False
    title, message = data.get("squash_merge_commit_title"), data.get("squash_merge_commit_message")
    out["squashTitle"], out["squashMessage"] = title, message
    if title == "PR_TITLE" and message == "PR_BODY" and squash_only:
        out["ships"], out["bodyShips"] = "pr-body", True
    elif message == "COMMIT_MESSAGES":
        out["ships"] = "commit-list"
    return out


def cmd_ships(args, root: Path) -> int:
    def _text(obj: dict) -> None:
        print(f"ships: {obj['ships']}")

    C.emit(ships(root), args.json, _text)
    return C.OK


_FENCE_RE = re.compile(
    r"^[ \t]*(?:(`{3,})[^`\n]*|(~{3,})(?!~)[^\n]*)\n.*?(?:^[ \t]*(?:\1`*|\2~*)[ \t\r]*$|\Z)", re.S | re.M
)
_INLINE_RE = re.compile(r"`[^`\n]*`")
# Each alternative starts with a different character and none crosses a newline,
# so matching stays linear.
_PLACEHOLDER_RE = re.compile(
    r"^(?:[^\S\n]|[>#*_+-]|\d+[.)]|\[[ xX]\])*replace this with\b", re.I | re.M
)


def lint_body(body: str) -> dict:
    """Template leftovers in a PR body: the placeholder sentence and HTML comments."""
    text = _INLINE_RE.sub("", _FENCE_RE.sub("", body or ""))
    errors = []
    if _PLACEHOLDER_RE.search(text):
        errors.append("the template placeholder sentence 'Replace this with' is still in the body")
    if re.search(r"<!--", text):
        errors.append("an HTML comment is still in the body")
    return {"ok": not errors, "errors": errors}


def cmd_lint_body(args, root: Path) -> int:
    try:
        body = args.body_file.read_text(encoding="utf-8")
    except OSError as exc:
        C.die(f"cannot read {args.body_file}: {exc}", C.USAGE)
    result = lint_body(body)

    def _text(obj: dict) -> None:
        print("ok" if obj["ok"] else "; ".join(obj["errors"]))

    C.emit(result, args.json, _text)
    return C.OK if result["ok"] else C.FAIL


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

    sub.add_parser("ships", parents=[_common_parser()])

    p_mm = sub.add_parser("merge-methods", parents=[_common_parser()])
    p_mm.add_argument("--base", default="main", help="the PR's base branch")

    p_lbd = sub.add_parser("lint-body", parents=[_common_parser()])
    p_lbd.add_argument("--body-file", required=True, type=Path)

    p_cr = sub.add_parser("create", parents=[_common_parser()])
    p_cr.add_argument("--title", required=True)
    p_cr.add_argument("--body-file", required=True, type=Path)
    p_cr.add_argument("--base", default="main")
    state = p_cr.add_mutually_exclusive_group()
    state.add_argument("--draft", action="store_true", help="the default; accepted for old callers")
    state.add_argument("--ready", action="store_true", help="open the PR ready for review")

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
    if args.command == "ships":
        return cmd_ships(args, root)
    if args.command == "merge-methods":
        return cmd_merge_methods(args, root)
    if args.command == "lint-body":
        return cmd_lint_body(args, root)
    if args.command == "create":
        return cmd_create(args, root)
    return C.USAGE  # pragma: no cover - argparse `required=True` prevents this


if __name__ == "__main__":
    sys.exit(main())
