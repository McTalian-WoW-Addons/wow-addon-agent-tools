# /// script
# requires-python = ">=3.12"
# ///
"""PR review facts (intake, prior, head, ranges, hunks, env) and report posting.

``start``, ``finish`` and ``abort`` write to the PR: a placeholder comment, the
report that replaces it, and the ``wow-dev:reviewing`` label. They edit or delete
only comments authored by the authenticated user. Everything else is read-only,
and nothing changes the checkout.
Exit codes: 0 ok, 1 fail (``head``: the PR head moved; ``finish``: not exactly one
live report), 2 usage (``finish``: unreadable or invalid report body).
"""

import argparse
import contextlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import deck
import wow_api

SPAWNED_BRANCH_PREFIX = "worktree-bridge-cse_"
REVIEWING_LABEL = "wow-dev:reviewing"
REVIEWING_COLOR = "fbca04"
_REVIEWING_DESC = "A wow-dev review is in progress"
# GitHub rejects a longer comment body.
_COMMENT_CAP = 65536
_TRUNCATED = "\n\n_(truncated)_"
_WRAPPER_OPEN = "<details><summary>Superseded by "
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_HUNK_RE = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")
_VERDICT_RE = re.compile(r"^>\s*\*\*(Changes needed|Clean — needs in-game check|Clean)\*\*", re.M)
_FENCE_RE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})(.*)")
_C_ESCAPE_RE = re.compile(rb"\\([0-7]{3}|.)", re.DOTALL)
_C_ESCAPES = {b"a": b"\a", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"v": b"\v", b"f": b"\f", b"r": b"\r"}
_VERDICTS = {
    "Changes needed": "changes",
    "Clean": "clean",
    "Clean — needs in-game check": "clean-needs-ingame",
}
_VERDICT_TEXT = {code: text for text, code in _VERDICTS.items()}


def _git(root: Path, *args: str) -> str:
    """Run git in *root* and return stdout; exit FAIL with git's message on error.

    Output is read as bytes: text mode would turn a bare CR in file content into
    a line break, letting that content pose as diff headers.
    """
    proc = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        C.die(f"git {' '.join(args)} failed: {stderr}", C.FAIL)
    return proc.stdout.decode("utf-8", "replace")


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    proc = C.run(["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=root)
    return proc.returncode == 0


def _changed(root: Path, old: str, new: str) -> list[str]:
    return [p for p in _git(root, "diff", "--name-only", "-z", old, new, "--").split("\0") if p]


# --------------------------------------------------------------------------
# intake, prior, head
# --------------------------------------------------------------------------


def intake(number: int) -> dict:
    data = _gh.pr(number)
    me = _gh.whoami()
    return {
        "number": data["number"],
        "title": data["title"],
        "body": data["body"],
        "author": data["author"],
        "me": me,
        "ownPr": data["author"] == me,
        "isDraft": data["isDraft"],
        "headRef": data["headRef"],
        "headSha": data["headSha"],
        "baseRef": data["baseRef"],
        "url": data["url"],
        "files": data["files"],
        "labels": data["labels"],
        "mergeable": data["mergeable"],
        "mergeStateStatus": data["mergeStateStatus"],
    }


def _unfenced_lines(text: str) -> list[str]:
    """Lines of markdown *text* outside fenced code blocks."""
    out: list[str] = []
    fence = ""
    for line in text.splitlines():
        match = _FENCE_RE.fullmatch(line)
        if fence:
            # Only a bare run of the same character, at least as long, closes it.
            if match and match.group(1).startswith(fence) and not match.group(2).strip():
                fence = ""
        elif match:
            fence = match.group(1)
        else:
            out.append(line)
    return out


def live_report(comment: dict) -> dict | None:
    """Return ``{id,url,reviewedSha,verdict}`` for a live review report, else None."""
    body = comment["body"]
    if not _markers.first_line_is(body, "review-pr"):
        return None
    # State sits above the first section; text below it may quote a marker or a box.
    preamble = body.split("\n### ", 1)[0]
    digest = next(
        (
            _markers.parse(line, "reviewed")
            for line in _unfenced_lines(preamble)
            # An indented line is a code block or a quote, never state.
            if line.startswith("<!--") and _markers.first_line_is(line, "reviewed")
        ),
        None,
    )
    if digest is None or not _SHA_RE.fullmatch(digest.get("sha", "")):
        return None
    if digest.get("mode") not in ("full", "incremental"):
        return None
    since = digest.get("since", "")
    if since != "-" and not _SHA_RE.fullmatch(since):
        return None
    box = _VERDICT_RE.search(preamble)
    return {
        "id": comment["id"],
        "url": comment["url"],
        "reviewedSha": digest["sha"],
        "verdict": _VERDICTS[box.group(1)] if box else None,
    }


def report_findings(body: str) -> list[dict]:
    """Rows of the table under ``### Findings``, keyed by lower-cased column name."""
    rows: list[list[str]] = []
    in_section = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            if in_section:
                break
            in_section = stripped == "### Findings"
        elif in_section and stripped.startswith("|"):
            cells = re.split(r"(?<!\\)\|", stripped.removesuffix("|")[1:])
            rows.append([c.strip().replace("\\|", "|") for c in cells])
        elif rows:
            break
    if len(rows) < 2:
        return []
    keys = [k.lower() for k in rows[0]]
    return [dict(zip(keys, row)) for row in rows[2:]]


def prior(number: int) -> dict:
    """Only reports authored by the authenticated user count; anyone else's
    comment is untrusted text, whatever its first line says."""
    me = _gh.whoami()
    comments = sorted(_gh.issue_comments(number), key=lambda c: (c["createdAt"], c["id"]))
    own = [(c, r) for c in comments if c["login"] == me and (r := live_report(c)) is not None]
    report, context = None, None
    if own:
        last, report = own[-1]
        context = {"login": last["login"], "findings": report_findings(last["body"])}
    return {
        "me": me,
        "ownLastReport": report,
        "priorContext": context,
        "mode": "incremental-eligible" if own else "full",
    }


def head(number: int, expect: str) -> dict:
    current = _gh.pr(number)["headSha"]
    return {"moved": current != expect, "head": current}


# --------------------------------------------------------------------------
# start, finish, abort
# --------------------------------------------------------------------------


def _own_comments(number: int, me: str) -> list[dict]:
    """Comments authored by *me*, oldest first; the only ones ever written to."""
    own = [c for c in _gh.issue_comments(number) if c["login"] == me]
    return sorted(own, key=_age)


def _age(comment: dict) -> tuple[str, int]:
    """Sort key: creation order."""
    return comment["createdAt"], comment["id"]


def _placeholders(comments: list[dict]) -> list[dict]:
    return [c for c in comments if _markers.first_line_is(c["body"], "review-pr:in-progress")]


def _live_reports(comments: list[dict]) -> list[tuple[dict, dict]]:
    return [(c, r) for c in comments if (r := live_report(c)) is not None]


def _gone(exc: _gh.GhError) -> bool:
    return "HTTP 404" in exc.stderr


def _write_over(number: int, target: dict | None, body: str) -> tuple[dict, bool]:
    """Write *body* into *target*, or into a new comment when there is no target
    or it has been deleted. Return ``(comment, created)``."""
    if target is not None:
        try:
            return _gh.update_comment(target["id"], body), False
        except _gh.GhError as exc:
            if not _gone(exc):
                raise
    return _gh.create_comment(number, body), True


def _delete(comment_id: int) -> None:
    try:
        _gh.delete_comment(comment_id)
    except _gh.GhError as exc:
        if not _gone(exc):
            raise


def _drop_reviewing_label(number: int) -> bool:
    """Remove the label when the PR carries it; return whether it did."""
    if REVIEWING_LABEL not in _gh.pr(number)["labels"]:
        return False
    _gh.remove_label(number, REVIEWING_LABEL)
    return True


def start(number: int, sha: str) -> dict:
    me = _gh.whoami()
    existing = _placeholders(_own_comments(number, me))
    marker = _markers.render("review-pr:in-progress", sha=sha)
    body = f"{marker}\nwow-dev review in progress for {sha[:7]}…\n"
    comment, created = _write_over(number, existing[-1] if existing else None, body)
    label_created = _gh.ensure_label(REVIEWING_LABEL, REVIEWING_COLOR, _REVIEWING_DESC)
    _gh.add_labels(number, [REVIEWING_LABEL])
    return {
        "commentId": comment["id"],
        "commentUrl": comment["url"],
        "label": REVIEWING_LABEL,
        "labelCreated": label_created,
        "resumed": not created,
    }


def _without_wrapper(body: str) -> str:
    """Drop an earlier superseded ``<details>`` wrapper, keeping what it holds.

    A report's own collapsed sections are content and stay.
    """
    lines = body.replace("\r\n", "\n").split("\n")
    while True:
        end = next((i for i, line in enumerate(lines) if line.startswith("### ")), len(lines))
        opening = next((i for i in range(end) if lines[i].startswith(_WRAPPER_OPEN)), None)
        if opening is None:
            return "\n".join(lines)
        for closing in range(len(lines) - 1, opening, -1):
            if lines[closing].strip() == "</details>":
                del lines[closing]
                break
        del lines[opening]


def superseded_body(old_body: str, report: dict, new_url: str) -> str:
    """The collapsed stub that replaces a live report once *new_url* exists."""
    verdict = _VERDICT_TEXT.get(report["verdict"], "not stated")
    head_lines = (
        f"{_markers.render('review-pr:superseded')}\n"
        f"*Earlier verdict: {verdict}*\n\n"
        f"{_WRAPPER_OPEN}{new_url} (reviewed {report['reviewedSha'][:7]})</summary>\n\n"
    )
    tail = "\n\n</details>\n"
    inner = _without_wrapper(old_body).strip("\n")
    room = _COMMENT_CAP - len(head_lines) - len(tail)
    if len(inner) > room:
        inner = inner[: room - len(_TRUNCATED)] + _TRUNCATED
    return f"{head_lines}{inner}{tail}"


def _same_text(a: str, b: str) -> bool:
    return a.replace("\r\n", "\n").rstrip() == b.replace("\r\n", "\n").rstrip()


def finish(number: int, body: str) -> dict:
    """Publish *body* as the one live report. Safe to run again after a failure."""
    me = _gh.whoami()
    own = _own_comments(number, me)
    placeholders = _placeholders(own)
    # An earlier run of this call may have published these exact words already.
    # A placeholder newer than that report belongs to a new round instead.
    posted = next(
        (c for c, _ in reversed(_live_reports(own)) if _same_text(c["body"], body)), None
    )
    if posted is not None and placeholders and _age(placeholders[-1]) > _age(posted):
        posted = None
    reposted = False
    if posted is None:
        target = placeholders.pop() if placeholders else None
        posted, reposted = _write_over(number, target, body)
    superseded = []
    for comment, report in _live_reports(own):
        if comment["id"] == posted["id"]:
            continue
        _gh.update_comment(comment["id"], superseded_body(comment["body"], report, posted["url"]))
        superseded.append({"id": comment["id"], "url": comment["url"]})
    for orphan in placeholders:
        _delete(orphan["id"])
    label_removed = _drop_reviewing_label(number)
    live = [c["id"] for c, _ in _live_reports(_own_comments(number, me))]
    return {
        "reportUrl": posted["url"],
        "commentId": posted["id"],
        "reposted": reposted,
        "superseded": superseded,
        "orphanedPlaceholders": [c["id"] for c in placeholders],
        "labelRemoved": label_removed,
        "verify": {"ownLiveReports": live, "exactlyOne": len(live) == 1},
    }


def abort(number: int) -> dict:
    deleted = []
    for comment in _placeholders(_own_comments(number, _gh.whoami())):
        _delete(comment["id"])
        deleted.append(comment["id"])
    return {"deleted": deleted, "labelRemoved": _drop_reviewing_label(number)}


def read_report(path: Path) -> str:
    """Read a report body; exit USAGE when it would not count as a live report."""
    try:
        body = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        C.die(f"cannot read --body {path}: {exc}", C.USAGE)
    if not _markers.first_line_is(body, "review-pr"):
        C.die("--body line 1 must be <!-- wow-dev:review-pr -->", C.USAGE)
    if live_report({"id": 0, "url": "", "body": body}) is None:
        C.die(
            "--body needs a valid <!-- wow-dev:reviewed sha=… mode=… since=… --> digest "
            "on its own line above the first ### section",
            C.USAGE,
        )
    if len(body) > _COMMENT_CAP:
        C.die(f"--body is longer than {_COMMENT_CAP} characters", C.USAGE)
    return body


# --------------------------------------------------------------------------
# ranges, hunks
# --------------------------------------------------------------------------


def ranges(root: Path, base: str, since: str | None = None) -> dict:
    bases = _git(root, "merge-base", "--all", base, "HEAD").split()
    merge_base = bases[0]
    result = {
        "mergeBaseSha": merge_base,
        "mergeBaseRange": f"{merge_base}..HEAD",
        "incrementalRange": None,
        "incrementalSkipped": None,
        "files": _changed(root, merge_base, "HEAD"),
        "incrementalFiles": [],
    }
    if since is None:
        return result
    # An unknown commit (rewritten and never fetched) is no ancestor either.
    if since.startswith("-") or not _is_ancestor(root, since, "HEAD"):
        result["incrementalSkipped"] = "not-an-ancestor"
        return result
    merges = _git(root, "rev-list", "--merges", f"{since}..HEAD").split()
    if merges and any(not _is_ancestor(root, b, since) for b in bases):
        result["incrementalSkipped"] = "merged-base"
        return result
    files = _changed(root, since, "HEAD")
    if not files:
        result["incrementalSkipped"] = "no-change"
        return result
    result["incrementalRange"] = f"{since}..HEAD"
    result["incrementalFiles"] = files
    return result


def _unquote(path: str) -> str:
    """Undo git's C-style quoting; a path without surrounding quotes is returned as is."""
    if len(path) < 2 or not (path.startswith('"') and path.endswith('"')):
        return path

    def decode(match: re.Match[bytes]) -> bytes:
        code = match.group(1)
        return bytes([int(code, 8)]) if len(code) == 3 else _C_ESCAPES.get(code, code)

    return _C_ESCAPE_RE.sub(decode, path[1:-1].encode("utf-8")).decode("utf-8", "replace")


def parse_hunks(diff: str) -> dict[str, list[list[int]]]:
    """New-side line ranges per path from ``git diff -U0`` output."""
    out: dict[str, list[list[int]]] = {}
    path: str | None = None
    in_header = False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, in_header = None, True
        elif in_header and line.startswith("+++ "):
            target = _unquote(line[4:].rstrip("\t"))
            path = target[2:] if target.startswith("b/") else None
        elif line.startswith("@@ "):
            in_header = False
            match = _HUNK_RE.match(line)
            if match is None or path is None:
                continue
            start = int(match.group(1))
            count = 1 if match.group(2) is None else int(match.group(2))
            if count:
                out.setdefault(path, []).append([start, start + count - 1])
    return out


def hunks(root: Path, range_: str) -> dict:
    if range_.startswith("-") or ".." not in range_:
        C.die(f"--range must look like A..B: {range_}", C.USAGE)
    diff = _git(
        root, "diff", "-U0", "--no-color", "--no-ext-diff", "--no-textconv",
        "--inter-hunk-context=0", "--find-renames", "--src-prefix=a/", "--dst-prefix=b/", range_, "--",
    )  # fmt: skip
    return parse_hunks(diff)


# --------------------------------------------------------------------------
# env
# --------------------------------------------------------------------------


def checkout_info(root: Path) -> dict:
    dirs = _git(root, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    git_dir, common_dir = dirs.splitlines()
    linked = git_dir != common_dir
    branch = _git(root, "branch", "--show-current").strip()
    in_place = linked and branch.startswith(SPAWNED_BRANCH_PREFIX)
    return {
        "linkedWorktree": linked,
        "branch": branch,
        "mode": "in-place" if in_place else "enter-worktree",
    }


def wow_ui_source() -> dict:
    raw = os.environ.get("WOW_UI_SOURCE", str(Path.home() / "code" / "wow-ui-source"))
    src = Path(raw).expanduser()
    present = (src / ".git").exists()
    refs = {
        f["name"]: present and wow_api.resolve_ref(src, f["ref"]) is not None for f in C.FLAVORS
    }
    return {"present": present, "refs": refs}


def deck_configured(root: Path) -> bool:
    if os.environ.get("DECK_HOST"):
        return True
    first = _git(root, "worktree", "list", "--porcelain").split("\n", 1)[0]
    main_checkout = Path(first.removeprefix("worktree "))
    return bool(deck.load_env_file(main_checkout).get("DECK_HOST"))


def _executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def env_info(root: Path) -> dict:
    return {
        "checkout": checkout_info(root),
        "wowUiSource": wow_ui_source(),
        "busted": _executable(Path.home() / ".luarocks" / "bin" / "busted")
        or shutil.which("busted") is not None,
        "wbt": shutil.which("wow-build-tools") is not None,
        "trunk": _executable(root / "trunk"),
        "deckConfigured": deck_configured(root),
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _print_text(obj: dict) -> None:
    for key, value in obj.items():
        print(f"{key}: {value}")


def _sha(value: str) -> str:
    if not _SHA_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"not a full 40-character commit sha: {value}")
    return value


def _common_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    fmt.add_argument("--text", action="store_true", default=argparse.SUPPRESS)
    return p


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="review.py",
        description="PR review facts and posting, as JSON.",
        parents=[_common_parser()],
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("intake", "prior", "head", "start", "finish", "abort"):
        p = sub.add_parser(name, parents=[_common_parser()])
        p.add_argument("--pr", type=int, required=True)
        if name == "head":
            p.add_argument("--expect", type=_sha, required=True)
        elif name == "start":
            p.add_argument("--sha", type=_sha, required=True)
        elif name == "finish":
            p.add_argument("--body", type=Path, metavar="FILE", required=True)
    p_rg = sub.add_parser("ranges", parents=[_common_parser()])
    p_rg.add_argument("--base", required=True)
    p_rg.add_argument("--since", type=_sha)
    p_hk = sub.add_parser("hunks", parents=[_common_parser()])
    p_hk.add_argument("--range", dest="range_", metavar="A..B", required=True)
    sub.add_parser("env", parents=[_common_parser()])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = C.repo_root(getattr(args, "root", None))
    code = C.OK
    # Read before chdir: FILE is relative to the caller's directory.
    report = read_report(args.body) if args.command == "finish" else ""
    try:
        with contextlib.chdir(root):
            if args.command == "intake":
                result = intake(args.pr)
            elif args.command == "prior":
                result = prior(args.pr)
            elif args.command == "head":
                result = head(args.pr, args.expect)
                code = C.FAIL if result["moved"] else C.OK
            elif args.command == "start":
                result = start(args.pr, args.sha)
            elif args.command == "finish":
                result = finish(args.pr, report)
                code = C.OK if result["verify"]["exactlyOne"] else C.FAIL
            elif args.command == "abort":
                result = abort(args.pr)
            elif args.command == "ranges":
                result = ranges(root, args.base, args.since)
            elif args.command == "hunks":
                result = hunks(root, args.range_)
            else:
                result = env_info(root)
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        return C.FAIL
    C.emit(result, getattr(args, "json", False), _print_text)
    return code


if __name__ == "__main__":
    sys.exit(main())
