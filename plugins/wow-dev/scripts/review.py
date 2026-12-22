# /// script
# requires-python = ">=3.12"
# ///
"""PR review facts (intake, prior, head, ranges, hunks, env, select, fanout-verify), report posting
and the review verdict.

``start``, ``finish`` and ``abort`` write to the PR: a placeholder comment, the
report that replaces it, and the ``wow-dev:reviewing`` label. They edit or delete
only comments authored by the authenticated user. ``act`` sets the verdict's
labels and commit statuses, and ``ready-check --apply`` marks a draft ready; nothing
here approves, requests changes or merges. ``checkout`` and ``build-tree`` put a PR
head on disk: a fork's goes only to a separate tree. ``checkout``'s is never
executed; ``build-tree`` makes one only with ``--approved-fork``. Everything else (``verdict`` and plain
``ready-check`` included) is read-only and leaves the checkout alone.
Exit codes: 0 ok, 1 fail (``head``: the PR head moved; ``finish``: not exactly one
live report; ``act``: no own report at the sha, or one stating another verdict; ``ready-check --apply``: not
marked), 2 usage (unreadable or invalid input file).
"""

import argparse
import contextlib
import fnmatch
import glob
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import deck
import wow_api

SPAWNED_BRANCH_PREFIX = "worktree-bridge-cse_"
ROSTER_PATH = Path(__file__).resolve().parent.parent / "ROSTER.md"
# A guard can live outside the incremental range.
MERGE_BASE_REVIEWERS = frozenset({"flavor-compat-reviewer"})
CONDITIONS = ("flavors>=2", "has.i18n", "always")
PLACEHOLDERS = {"<AddonDir>": "dir", "<SpecDir>": "specDir"}
_REVIEWER_RE = re.compile(r"- `wow-dev:([a-z0-9-]+)` — (.+?)(?:; if (\S+))?")
_GLOB_RE = re.compile(r"`([^`\s]+)`")
REVIEWING_LABEL = "wow-dev:reviewing"
REVIEWING_COLOR = "fbca04"
_REVIEWING_DESC = "A wow-dev review is in progress"
# GitHub rejects a longer comment body.
_COMMENT_CAP = 65536
_TRUNCATED = "\n\n_(truncated)_"
_WRAPPER_OPEN = "<details><summary>Superseded by "
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_HUNK_RE = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")
_VERDICT_RE = re.compile(r"^>\s*\*\*(Changes needed|Incomplete|Clean — needs in-game check|Clean)\*\*", re.M)
_FENCE_RE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})(.*)")
_C_ESCAPE_RE = re.compile(rb"\\([0-7]{3}|.)", re.DOTALL)
_C_ESCAPES = {b"a": b"\a", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"v": b"\v", b"f": b"\f", b"r": b"\r"}
_VERDICTS = {
    "Changes needed": "changes",
    "Clean": "clean",
    "Clean — needs in-game check": "clean-needs-ingame",
    "Incomplete": "incomplete",
}
_VERDICT_TEXT = {code: text for text, code in _VERDICTS.items()}
REVIEW_CONTEXT = "wow-dev/review"
IN_GAME_CONTEXT = "wow-dev/in-game"
VERDICT_LABELS = {
    "review:changes": ("d93f0b", "wow-dev review found changes to make"),
    "review:clean": ("0e8a16", "wow-dev review found nothing to change"),
    "verify:needed": ("fbca04", "An in-game check is needed"),
    "verify:passed": ("0e8a16", "The in-game check passed"),
    "verify:failed": ("b60205", "The in-game check failed"),
}
_STATUS_STATES = {REVIEW_CONTEXT: ("success", "failure", "error"), IN_GAME_CONTEXT: ("pending", "success")}
_NO_INGAME = "no in-game check needed"
_NOT_ADDON = "no in-game check needed: not an addon"
_INGAME_NEEDED = "in-game check needed: "
_VERIFY_LABEL = {
    "pending": "verify:needed",
    "success": "verify:passed",
    "failure": "verify:failed",
    "error": "verify:failed",
}
# `reviewersSkipped` reasons of fanout.workflow.js for an agent that gave no result;
# any other reason is a reviewer saying it had nothing to review.
_DID_NOT_RUN = ("agent returned nothing", "not registered in fanout.workflow.js")
# The job name in wow-build-tools' reusable release-checks.yml.
_RELEASE_CHECK = "Validate Commits & Label Release Impact"
# GitHub rejects a longer status description.
_STATUS_CAP = 140
_OK_CONCLUSIONS = ("success", "neutral", "skipped")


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
        "isFork": data["isFork"],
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
    """Return ``{id,url,reviewedSha,verdict,complete,lastId}`` for a live review
    report, else None. ``complete`` is false when a selected reviewer did not run;
    ``lastId`` is the highest finding number the PR's reports have given out."""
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
    last = digest.get("last", "")
    verdict_code = _VERDICTS[box.group(1)] if box else None
    return {
        "id": comment["id"],
        "url": comment["url"],
        **({"seen": digest["seen"]} if "seen" in digest else {}),
        "reviewedSha": digest["sha"],
        "verdict": verdict_code,
        "complete": digest.get("complete") != "no" and verdict_code not in (None, "incomplete"),
        "lastId": int(last) if last.isdecimal() else 0,
    }


def report_findings(body: str) -> list[dict]:
    """Rows of the table under ``### Findings``, keyed by lower-cased column name."""
    return _section_table(body, "### Findings")


def report_dismissed(body: str) -> list[dict]:
    """Rows of ``### Dismissed``: findings the owner accepted, with ``by`` and ``reason``."""
    return _section_table(body, "### Dismissed")


def _section_table(body: str, heading: str) -> list[dict]:
    rows: list[list[str]] = []
    in_section = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            if in_section:
                break
            in_section = stripped == heading
        elif in_section and stripped.startswith("|"):
            cells = re.split(r"(?<!\\)\|", stripped.removesuffix("|")[1:])
            rows.append([c.strip().replace("\\|", "|") for c in cells])
        elif rows:
            break
    if len(rows) < 2:
        return []
    keys = [k.lower() for k in rows[0]]
    return [dict(zip(keys, row)) for row in rows[2:]]


def report_unchecked(body: str) -> list[str]:
    """Bullets under ``### Unchecked``."""
    out: list[str] = []
    in_section = False
    for line in _unfenced_lines(body):
        if line.startswith("### "):
            in_section = line.strip() == "### Unchecked"
        elif in_section and line.startswith("- "):
            out.append(line[2:].strip())
    return out


def report_unreviewed_files(body: str) -> list[str] | None:
    """The paths in the ``unreviewed`` marker, or None when the report has none."""
    payload = _markers.parse_json(body, "unreviewed")
    files = payload.get("files") if isinstance(payload, dict) else None
    return files if isinstance(files, list) and all(isinstance(f, str) for f in files) else None


_SEVERITY_NAMES = ("must", "should", "info")


def report_merges(body: str) -> dict[str, list[list[str]]]:
    """The ``merged`` marker above the first section: row id to the ``[reviewer, where,
    problem digest]`` of each member. Anything malformed is left out, so a merged row
    without members carries no dismissal."""
    payload = _markers.parse_json(body.split("\n### ", 1)[0], "merged")
    if not isinstance(payload, dict):
        return {}
    return {
        k: v
        for k, v in payload.items()
        if isinstance(v, list)
        and v
        and all(
            isinstance(m, list) and len(m) in (3, 4) and all(isinstance(c, str) for c in m) and (len(m) == 3 or m[3] in _SEVERITY_NAMES)
            for m in v
        )
    }


def prior(number: int) -> dict:
    """Only reports authored by the authenticated user count; anyone else's
    comment is untrusted text, whatever its first line says."""
    me = _gh.whoami()
    comments = sorted(_gh.issue_comments(number), key=lambda c: (c["createdAt"], c["id"]))
    own = [(c, r) for c in comments if c["login"] == me and (r := live_report(c)) is not None]
    report, context = None, None
    if own:
        last, report = own[-1]
        context = {
            "login": last["login"],
            "findings": report_findings(last["body"]),
            "dismissed": report_dismissed(last["body"]),
            "merges": report_merges(last["body"]),
            "postedAt": last["createdAt"] if "seen" not in report else ("" if report["seen"] == "-" else report["seen"]),
            "unchecked": report_unchecked(last["body"]),
            "unreviewedFiles": report_unreviewed_files(last["body"]),
        }
    return {
        "me": me,
        "ownLastReport": report,
        "priorContext": context,
        # An incomplete round is no base: what did not run would never see its range.
        "mode": "incremental-eligible" if report and report["complete"] else "full",
    }


def head(number: int, expect: str) -> dict:
    current = _gh.pr(number)["headSha"]
    return {"moved": current != expect, "head": current}


# --------------------------------------------------------------------------
# checkout, build-tree
# --------------------------------------------------------------------------

# uv takes an interpreter or settings from the first four in the directory it starts
# in. Without a HEAD file no directory is a repository with a configuration of its own.
_NEVER_ON_DISK = (".venv", ".python-version", ".python-versions", "uv.toml", "HEAD", "pyproject.toml")


def _fork_clone(root: Path, tree: Path, share: bool = True, keep: tuple[str, ...] = ()) -> None:
    """An empty repository at *tree* with none of *root*'s configuration, marked
    before any of the fork's content reaches it. ``share`` borrows *root*'s objects;
    ``keep`` names files of ``_NEVER_ON_DISK`` to write after all."""
    if tree.resolve().is_relative_to(root.resolve()):
        C.die(f"a fork PR's tree must be outside {root}: {tree}", C.USAGE)
    if tree.exists():
        C.die(f"{tree} already exists: a fork PR's tree is always new", C.FAIL)
    url = _git(root, "remote", "get-url", "origin").strip()
    common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    tree.mkdir(parents=True)
    _git(tree, "init", "--quiet")
    git_dir = tree / ".git"
    (git_dir / C.FORK_MARKER).touch()
    if share:
        (git_dir / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (git_dir / "objects" / "info" / "alternates").write_text(f"{common}/objects\n", encoding="utf-8")
    # A hooks path can point into the tree; a link can point anywhere.
    for key, value in (("core.hooksPath", os.devnull), ("core.symlinks", "false"),
                       ("core.sparseCheckout", "true"), ("core.sparseCheckoutCone", "false")):  # fmt: skip
        _git(tree, "config", key, value)
    left_off = [name for name in _NEVER_ON_DISK if name not in keep]
    patterns = ["/*", *(f"!{name}{end}" for name in left_off for end in ("", "/"))]
    (git_dir / "info").mkdir(exist_ok=True)
    (git_dir / "info" / "sparse-checkout").write_text("\n".join(patterns) + "\n", encoding="utf-8")
    _git(tree, "remote", "add", "origin", url)


def checkout(root: Path, number: int, work: Path) -> dict:
    """Put the PR head on disk and say where. A fork's head (or one of unknown
    origin) never enters *root*: it gets its own tree under *work*."""
    info = intake(number)
    if C.is_fork_tree(root):
        tree = root
    elif not info["isFork"]:
        start = _git(root, "branch", "--show-current").strip()
        if start and work.is_dir() and not (work / START_BRANCH_FILE).exists():
            (work / START_BRANCH_FILE).write_text(start + "\n", encoding="utf-8")
        _gh.checkout_pr(number)
        return {"tree": str(root), "fork": False, "sha": _git(root, "rev-parse", "HEAD").strip()}
    else:
        tree = work / "tree"
        _fork_clone(root, tree)
    base = info["baseRef"]
    _git(
        tree, "fetch", "--quiet", "--no-recurse-submodules", "origin",
        f"+refs/heads/{base}:refs/remotes/origin/{base}", f"refs/pull/{number}/head",
    )  # fmt: skip
    _git(tree, "checkout", "--quiet", "--detach", info["headSha"])
    return {"tree": str(tree), "fork": True, "sha": info["headSha"]}


def build_tree(root: Path, number: int, sha: str, path: Path, approved_fork: bool = False) -> dict:
    """A tree of the PR head to build from. A fork's needs the owner's yes
    (``approved_fork``), keeps the fork tree's protections and lets only
    ``deck.py deploy`` build, at *sha*."""
    info = intake(number)
    if info["isFork"] and not approved_fork:
        C.die(
            f"PR #{number} by {info['author']} is from a fork, or its origin is unknown. Building it "
            "runs the fork's code on this machine: ask the user, and only after an explicit yes "
            "run this again with --approved-fork",
            C.FAIL,
        )
    if info["headSha"] != sha:
        C.die(f"the PR head is {info['headSha']}, not {sha}", C.FAIL)
    if not info["isFork"]:
        _git(root, "fetch", "--quiet", "origin", f"refs/pull/{number}/head")
        _git(root, "worktree", "add", "--detach", str(path), sha)
        return {"tree": str(path), "sha": sha, "fork": False}
    # Its own objects and the tags: the build tool reads both for the version.
    # A build may need its pyproject.toml, and the owner has said it may run.
    _fork_clone(root, path, share=False, keep=("pyproject.toml",))
    _git(path, "fetch", "--quiet", "--tags", "--no-recurse-submodules", "origin", f"refs/pull/{number}/head")
    _git(path, "checkout", "--quiet", "--detach", sha)
    main = _git(root, "worktree", "list", "--porcelain").split("\n", 1)[0].removeprefix("worktree ")
    C.write_json(path / ".git" / C.BUILD_APPROVAL, {"sha": sha, "main": main})
    return {"tree": str(path), "sha": sha, "fork": True}


# --------------------------------------------------------------------------
# start, finish, abort
# --------------------------------------------------------------------------


def _own_comments(number: int, me: str, repo: str | None = None) -> list[dict]:
    """Comments authored by *me*, oldest first; the only ones ever written to."""
    own = [c for c in _gh.issue_comments(number, repo) if c["login"] == me]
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


WORK_MARKER = ".wow-dev-review-work"
START_BRANCH_FILE = ".wow-dev-start-branch"
WORK_PREFIX = "wow-dev-review-"


def make_work() -> dict:
    """A new scratch directory for one round, marked so ``cleanup`` knows it."""
    work = Path(tempfile.mkdtemp(prefix=WORK_PREFIX))
    (work / WORK_MARKER).touch()
    return {"work": str(work)}


def _own_work(work: Path) -> Path:
    """*work* as an absolute path, if it is a directory ``make_work`` created:
    straight under the real temp root, named for review.py, a real directory
    holding a real marker file, and neither the working directory nor the
    repository. Exits otherwise. Symlinks are never resolved."""
    given = Path(os.path.abspath(work))
    refuse = lambda why: C.die(f"{given} is not a directory review.py work created ({why}); nothing done", C.FAIL)  # noqa: E731
    # The parent is resolved once and every check and the removal use this path;
    # the directory itself is never resolved, so a link to one fails below.
    path = given.parent.resolve() / given.name
    if path.parent != Path(tempfile.gettempdir()).resolve():
        refuse("not directly under the temp directory")
    if not path.name.startswith(WORK_PREFIX):
        refuse("wrong name")
    try:
        if not stat.S_ISDIR(path.lstat().st_mode):
            refuse("not a real directory")
        if not stat.S_ISREG((path / WORK_MARKER).lstat().st_mode):
            refuse("no marker file")
    except OSError:
        refuse("unreadable")
    for guarded in (Path.cwd(), C.repo_root(None), Path.home()):
        guarded = Path(os.path.abspath(guarded)).resolve()
        if guarded == path or path in guarded.parents:
            refuse("it holds the working directory, the repository or the home directory")
    return path


def make_home(work: Path) -> dict:
    """A new empty probe home inside *work*."""
    return {"home": tempfile.mkdtemp(prefix="home-", dir=_own_work(work))}


def _remove(name: str, parent_fd: int | None = None) -> None:
    """Remove *name* below *parent_fd*: a symlink is unlinked, never followed, and a
    directory without permissions gets them back before it is read."""
    before = os.lstat(name, dir_fd=parent_fd)
    if not stat.S_ISDIR(before.st_mode):
        os.unlink(name, dir_fd=parent_fd)
        return
    if before.st_mode & 0o700 != 0o700:
        os.chmod(name, before.st_mode | 0o700, dir_fd=parent_fd)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        if not os.path.samestat(before, os.fstat(fd)):
            raise OSError(f"{name} changed while it was being removed")
        for entry in os.listdir(fd):
            _remove(entry, fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent_fd)


def cleanup(work: Path) -> dict:
    """Remove a directory ``make_work`` created, read-only entries included
    (Go's module cache). Nothing outside it is touched."""
    path = _own_work(work)
    restored = _restore_branch(path)
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        _remove(path.name, parent)
    finally:
        os.close(parent)
    return {"removed": str(path)} | restored


def _restore_branch(path: Path) -> dict:
    """Switch the current checkout back to the branch ``checkout`` started on, only
    when the tree is clean; a dirty tree is left alone and reported."""
    record = path / START_BRANCH_FILE
    try:
        if not stat.S_ISREG(record.lstat().st_mode):
            return {}
        branch = record.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return {}
    root = Path.cwd()
    if not branch or _git(root, "branch", "--show-current").strip() == branch:
        return {}
    if _git(root, "status", "--porcelain").strip():
        return {"branchNotRestored": branch, "why": "the working tree has changes"}
    proc = subprocess.run(["git", "switch", "--quiet", branch], cwd=root, capture_output=True)
    if proc.returncode != 0:
        return {"branchNotRestored": branch, "why": proc.stderr.decode("utf-8", "replace").strip()}
    return {"branchRestored": branch}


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
# verdict, act, ready-check
# --------------------------------------------------------------------------


def _read_json(path: Path, flag: str) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        C.die(f"cannot read {flag} {path}: {exc}", C.USAGE)


def claim_severity(claim: dict, ships: str | None = None) -> str:
    """The severity of a ``false`` claim: ``info`` only when the code behaves as
    intended anyway, and either the PR body alone says it, or only the body and
    commit messages that a later commit superseded. A missing fact gates.
    When the squash ships the PR body (*ships* ``pr-body``), commit messages
    never ship and are ignored."""
    stated = claim.get("statedIn")
    if claim.get("behaviour") is not False or not isinstance(stated, list):
        return "should"
    if ships == "pr-body":
        stated = [s for s in stated if s != "commit"]
        return "info" if set(stated) <= {"body"} else "should"
    body_only = stated == ["body"]
    superseded = claim.get("superseded") is True and "commit" in stated and set(stated) <= {"body", "commit"}
    return "info" if body_only or superseded else "should"


def read_findings(path: Path, ships: str | None = None) -> tuple[list[dict], list[str]]:
    """``(standing findings, reviewers that did not run)`` from a bare array or a
    fan-out result, whose ``false`` claims count as findings."""
    data = _read_json(path, "--findings")
    rows, skipped, claims = data, [], []
    if isinstance(data, dict):
        rows, skipped = data.get("findings"), data.get("reviewersSkipped", [])
        claims = data.get("claims", [])
    if not isinstance(claims, list) or not all(isinstance(c, dict) for c in claims):
        C.die("--findings: claims needs a list of objects", C.USAGE)
    if not isinstance(skipped, list) or not all(
        isinstance(r, dict) and isinstance(r.get("name"), str) for r in skipped
    ):
        C.die("--findings: reviewersSkipped needs a list of objects with a name", C.USAGE)
    if not isinstance(rows, list) or not all(
        isinstance(r, dict) and r.get("severity") in ("must", "should", "info") for r in rows
    ):
        C.die("--findings needs a list of objects with severity must, should or info", C.USAGE)
    rows = rows + [{"severity": claim_severity(c, ships)} for c in claims if c.get("verdict") == "false"]
    return rows, [r["name"] for r in skipped if r.get("why") in _DID_NOT_RUN]


def read_plan(path: Path) -> dict:
    # verify.py imports this module.
    import verify

    plan = _read_json(path, "--plan")
    errors = verify.check_plan(plan)
    if errors:
        C.die(f"--plan is not a valid verification plan: {'; '.join(errors)}", C.USAGE)
    return plan


def _clip(text: str) -> str:
    return text if len(text) <= _STATUS_CAP else text[: _STATUS_CAP - 1] + "…"


def _labels_for(code: str, needs_ingame: bool) -> dict:
    if code == "incomplete":
        add, remove = [], ["review:changes", "review:clean"]
    elif code == "changes":
        add, remove = ["review:changes"], ["review:clean"]
    else:
        add, remove = ["review:clean"], ["review:changes"]
    # A verify:passed or verify:failed label speaks for an earlier commit.
    remove += ["verify:passed", "verify:failed"]
    (add if needs_ingame else remove).append("verify:needed")
    return {"add": add, "remove": remove}


def verdict(
    findings: list[dict],
    plan: dict,
    did_not_run: list[str] | None = None,
    ci_pending: bool = False,
    in_game: bool = True,
) -> dict:
    must = sum(f["severity"] == "must" for f in findings)
    should = sum(f["severity"] == "should" for f in findings)
    flavors = [f["name"] for f in plan["flavors"] if f["required"]]
    if must or should:
        code = "changes"
        state, description = "failure", f"{must} must, {should} should findings"
    elif did_not_run:
        code = "incomplete"
        state, description = "error", _clip(f"did not run: {', '.join(did_not_run)}")
    else:
        code = "clean-needs-ingame" if flavors else "clean"
        state, description = "success", "no must or should findings"
        if ci_pending:
            description += "; CI pending"
    return {
        "verdict": code,
        "pr": plan["pr"],
        "sha": plan["sha"],
        "labels": _labels_for(code, bool(flavors)),
        "statuses": [
            {"context": REVIEW_CONTEXT, "state": state, "description": description},
            {
                "context": IN_GAME_CONTEXT,
                "state": "pending" if flavors else "success",
                "description": _clip(_INGAME_NEEDED + ", ".join(flavors))
                if flavors
                else _NO_INGAME if in_game else _NOT_ADDON,
            },
        ],
    }


def read_verdict(path: Path, number: int, sha: str) -> dict:
    """A ``verdict`` result for this PR and commit, with labels, statuses and
    verdict that agree with each other."""
    data = _read_json(path, "--verdict")
    try:
        code = data["verdict"]
        rows = {s["context"]: s for s in data["statuses"]}
        valid = (
            code in _VERDICT_TEXT
            and len(data["statuses"]) == len(rows)
            and set(rows) == set(_STATUS_STATES)
            and all(rows[c]["state"] in states for c, states in _STATUS_STATES.items())
            and all(isinstance(s["description"], str) for s in rows.values())
        )
        if valid:
            needs = rows[IN_GAME_CONTEXT]["state"] == "pending"
            state = {"changes": "failure", "incomplete": "error"}.get(code, "success")
            valid = (
                data["labels"] == _labels_for(code, needs)
                and rows[REVIEW_CONTEXT]["state"] == state
                and (state != "success" or needs == (code == "clean-needs-ingame"))
            )
        subject = (data["pr"], data["sha"])
    except (KeyError, TypeError):
        valid = False
    if not valid:
        C.die("--verdict is not the output of `review.py verdict`", C.USAGE)
    if subject != (number, sha):
        C.die(f"--verdict is for PR #{subject[0]} at {subject[1]}", C.USAGE)
    return data


def _report_at(number: int, sha: str, repo: str | None = None) -> dict | None:
    """The newest own live report whose digest names *sha*."""
    reports = _live_reports(_own_comments(number, _gh.whoami(), repo))
    return next((r for _, r in reversed(reports) if r["reviewedSha"] == sha), None)


def _recorded_in_game(sha: str) -> str | None:
    """The state of an in-game status on *sha* that a review did not write."""
    return next(
        (
            s["state"]
            for s in _gh.statuses(sha)
            if s["context"] == IN_GAME_CONTEXT
            and s["description"] not in (_NO_INGAME, _NOT_ADDON)
            and not (s["description"] or "").startswith(_INGAME_NEEDED)
        ),
        None,
    )


def act(number: int, sha: str, result: dict) -> dict:
    """Apply a verdict to *sha* and the PR. Safe to run again."""
    report = _report_at(number, sha)
    if report is None:
        C.die(f"no live review report of yours for {sha} on PR #{number}", C.FAIL)
    if report["verdict"] != result["verdict"]:
        stated = _VERDICT_TEXT.get(report["verdict"], "no verdict")
        C.die(f"the report states {stated}, not {_VERDICT_TEXT[result['verdict']]}", C.FAIL)
    statuses = result["statuses"]
    add, remove = result["labels"]["add"], result["labels"]["remove"]
    # The verify comment is the evidence for the in-game status. Without a record
    # there, reviewing a commit again must still not erase its in-game result.
    # verify.py imports this module.
    import verify

    comment = verify.recorded_status(number, sha)
    recorded = comment[0] if comment else _recorded_in_game(sha)
    if recorded is not None:
        statuses = [s for s in statuses if s["context"] != IN_GAME_CONTEXT]
        label = _VERIFY_LABEL[recorded]
        add = [n for n in add if not n.startswith("verify:")] + [label]
        remove = [n for n in remove if not n.startswith("verify:")]
        remove += [n for n in VERDICT_LABELS if n.startswith("verify:") and n != label]
    for s in statuses:
        _gh.set_status(sha, s["context"], s["state"], _clip(s["description"]), report["url"])
    if comment:
        state, description, url = comment
        _gh.set_status(sha, IN_GAME_CONTEXT, state, description, url)
        statuses = [*statuses, {"context": IN_GAME_CONTEXT, "state": state}]
    data = _gh.pr(number)
    # Labels are PR-wide: past a head move they would speak for another commit.
    moved = data["headSha"] != sha
    present = data["labels"]
    added = [] if moved else [n for n in add if n not in present]
    for name in added:
        _gh.ensure_label(name, *VERDICT_LABELS[name])
    _gh.add_labels(number, added)
    removed = [] if moved else [n for n in remove if n in present]
    for name in removed:
        _gh.remove_label(number, name)
    return {
        "sha": sha,
        "reportUrl": report["url"],
        "labels": {"added": added, "removed": removed},
        "statuses": [{"context": s["context"], "state": s["state"]} for s in statuses],
        "inGameKept": recorded is not None,
        "headMoved": moved,
    }


def _newest_runs(sha: str, repo: str | None = None) -> list[dict]:
    """The newest check run per app, workflow and name; a re-run replaces what
    came before."""
    runs = sorted(_gh.check_runs(sha, repo), key=lambda r: r["id"])
    workflows = _gh.suite_workflows(sha, repo) if runs else {}
    newest = {(r["app"], workflows.get(r.get("suite")), r["name"]): r for r in runs}
    return list(newest.values())


# This repo's release-guard.yml fails this step, and only this one, while the hold label is on.
_HOLD_JOB, _HOLD_STEP = "guard", "Check the hold label"


def _held(run: dict) -> bool:
    """A failed ``guard`` job whose only failed step is the hold-label step. A job
    that cannot be read, or fails any other way, is not held: it counts."""
    if run["name"] != _HOLD_JOB or run["app"] != "github-actions":
        return False
    try:
        return _gh.failed_steps(run["id"]) == [_HOLD_STEP]
    except _gh.GhError:
        return False


def ci_checks(sha: str) -> list[dict]:
    """``{name,status}``, one per name, from the check runs and commit statuses
    on *sha*, the wow-dev statuses aside. A shared name keeps its worst status.
    HELD is a failure the ``do not merge`` label caused: reported, not counted."""
    rows = []
    for r in _newest_runs(sha):
        if r["status"] != "completed":
            status = "PENDING"
        elif r["conclusion"] == "skipped":
            status = "SKIP"
        else:
            status = "PASS" if r["conclusion"] in _OK_CONCLUSIONS else "FAIL"
            if status == "FAIL" and _held(r):
                status = "HELD"
        rows.append({"name": r["name"], "status": status})
    rows += [
        {"name": s["context"], "status": {"success": "PASS", "pending": "PENDING"}.get(s["state"], "FAIL")}
        for s in _gh.statuses(sha)
        if s["context"] not in (REVIEW_CONTEXT, IN_GAME_CONTEXT)
    ]
    rank = ("SKIP", "PASS", "HELD", "PENDING", "FAIL")
    worst = {r["name"]: r for r in sorted(rows, key=lambda r: rank.index(r["status"]))}
    return [worst[name] for name in sorted(worst)]


def _check_blockers(runs: list[dict], statuses: list[dict]) -> list[str]:
    """CI on the head. The wow-dev statuses are left out: in-game is the owner's
    merge check, and the review has its own blocker."""
    states = [
        s["state"] for s in statuses if s["context"] not in (REVIEW_CONTEXT, IN_GAME_CONTEXT)
    ]
    done = [r["conclusion"] for r in runs if r["status"] == "completed"]
    red = any(c not in _OK_CONCLUSIONS for c in done) or any(
        s in ("failure", "error") for s in states
    )
    # Nothing but skips is not green: CI may not have started yet.
    passed = any(c in ("success", "neutral") for c in done) or "success" in states
    unfinished = len(done) < len(runs) or "pending" in states
    pending = unfinished or not (passed or red)
    return ["checks-red"] * red + ["checks-pending"] * pending


def _merge_label_mismatch(labels: list[str], runs: list[dict]) -> bool:
    """Several ``release:*`` labels, or no legal merge button (``pr.py labels``
    squashValid and rebaseValid both false) where release checks should give one."""
    releases = [n for n in labels if n.startswith("release:")]
    if len(releases) > 1:
        return True
    if "squash-valid" in labels or "rebase-valid" in labels:
        return False
    # Release checks pass and label nothing when title and commits disagree.
    ran = any(r["name"].endswith(_RELEASE_CHECK) and r["conclusion"] == "success" for r in runs)
    return bool(releases) or ran


def ready_check(number: int, expect: str | None = None, apply: bool = False, repo: str | None = None) -> dict:
    data = _gh.pr(number, repo)
    sha = data["headSha"]
    blockers = []
    if data["state"] != "OPEN":
        blockers.append("not-open")
    if not data["isDraft"]:
        blockers.append("not-draft")
    if expect is not None and sha != expect:
        blockers.append("head-moved")
    # UNKNOWN blocks too: GitHub has not said the branch merges.
    if data["mergeable"] != "MERGEABLE":
        blockers.append("not-mergeable")
    if REVIEWING_LABEL in data["labels"] or _placeholders(_own_comments(number, _gh.whoami(), repo)):
        blockers.append("review-in-progress")
    statuses = _gh.statuses(sha, repo)
    report = _report_at(number, sha, repo)
    if report is None:
        blockers.append("no-report-at-head")
    elif (
        report["verdict"] not in ("clean", "clean-needs-ingame")
        or "review:changes" in data["labels"]
        # `act` never ran, or refused: only its success says the verdict was clean.
        or not any(s["context"] == REVIEW_CONTEXT and s["state"] == "success" for s in statuses)
    ):
        blockers.append("review-not-clean")
    runs = _newest_runs(sha, repo)
    blockers += _check_blockers(runs, statuses)
    if _merge_label_mismatch(data["labels"], runs):
        blockers.append("merge-label-mismatch")
    result = {"ready": not blockers, "blockers": blockers, "headSha": sha}
    if apply:
        if not blockers:
            # The reads above take a while; look once more before writing.
            late = _gh.pr(number, repo)
            if late["headSha"] != expect:
                blockers.append("head-moved")
            if REVIEWING_LABEL in late["labels"]:
                blockers.append("review-in-progress")
            result.update(ready=not blockers, headSha=late["headSha"])
        result["marked"] = result["ready"]
        if result["marked"]:
            _gh.mark_ready(number, repo)
    return result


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
# fanout-verify
# --------------------------------------------------------------------------

FANOUT_PATH = Path(__file__).resolve().parent.parent / "skills" / "review-pr" / "fanout.workflow.js"


def _script_digest(path: Path) -> str:
    """sha256 of a script's text; line endings and trailing blank space at the end do not count."""
    text = path.read_bytes().decode("utf-8").replace("\r\n", "\n").rstrip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fanout_verify(script_file: Path | None, shipped: Path = FANOUT_PATH) -> dict:
    """Compare the script the tool persisted for a run with the shipped fan-out.

    status: ``match``, ``mismatch`` or ``unverified`` (no path, or it cannot be read).
    """
    expected = _script_digest(shipped)
    out: dict = {"status": "unverified", "expected": expected, "actual": None}
    if script_file is None:
        out["warning"] = "no Script file path given: the copy was not checked"
        return out
    try:
        out["actual"] = _script_digest(script_file)
    except (OSError, UnicodeDecodeError) as exc:
        out["warning"] = f"cannot read {script_file}: {exc.__class__.__name__}: the copy was not checked"
        return out
    out["status"] = "match" if out["actual"] == expected else "mismatch"
    return out


# --------------------------------------------------------------------------
# select
# --------------------------------------------------------------------------


def parse_reviewers(text: str) -> list[dict]:
    """``{name,globs,cond}`` per line of ROSTER.md §Reviewers, in file order.

    Raises ValueError on a list item, table row or agent mention that is not a
    reviewer line, so a mistyped line cannot silently drop a reviewer.
    """
    rows: list[dict] = []
    in_section = False
    for line in text.splitlines():
        if line.startswith("## "):
            in_section = line.rstrip() == "## Reviewers"
            continue
        if not in_section or not re.match(r"\s*(?:[-*+|]|\d+\.)\s|.*`wow-dev:\w", line):
            continue
        match = _REVIEWER_RE.fullmatch(line.rstrip())
        if match is None:
            raise ValueError(f"unparseable reviewer line: {line}")
        name, listed, cond = match.groups()
        globs = [_GLOB_RE.fullmatch(item.strip()) for item in listed.split(",")]
        if not all(globs):
            raise ValueError(f"unparseable glob list: {line}")
        patterns = [g.group(1) for g in globs]
        for pattern in patterns:
            bare = pattern
            for placeholder in PLACEHOLDERS:
                bare = bare.replace(placeholder, "")
            if "<" in bare or ">" in bare:
                raise ValueError(f"unknown placeholder in {pattern}: {line}")
            if any("**" in part and part != "**" for part in pattern.split("/")):
                raise ValueError(f"** must be a whole path segment in {pattern}: {line}")
        if cond is not None and cond not in CONDITIONS:
            raise ValueError(f"unknown condition {cond}: {line}")
        if any(row["name"] == name for row in rows):
            raise ValueError(f"reviewer listed twice: {name}")
        rows.append({"name": name, "globs": patterns, "cond": cond})
    if not rows:
        raise ValueError("no reviewer lines under ## Reviewers")
    return rows


def _match_parts(pattern: list[str], path: list[str]) -> bool:
    if not pattern:
        return not path
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        if not rest:
            return bool(path)
        return any(_match_parts(rest, path[i:]) for i in range(len(path)))
    return bool(path) and fnmatch.fnmatchcase(path[0], head) and _match_parts(rest, path[1:])


def glob_match(pattern: str, path: str) -> bool:
    """fnmatch per path segment; a ``**`` segment matches any number of segments."""
    return _match_parts(pattern.split("/"), path.split("/"))


def expand_glob(pattern: str, addons: list[dict]) -> list[str]:
    """*pattern* once per addon that has every folder it names; as is without placeholders."""
    used = [(p, key) for p, key in PLACEHOLDERS.items() if p in pattern]
    if not used:
        return [pattern]
    out = []
    for addon in addons:
        if all(addon[key] for _, key in used):
            expanded = pattern
            for placeholder, key in used:
                expanded = expanded.replace(placeholder, glob.escape(addon[key]))
            out.append(expanded)
    return out


def _failed_condition(cond: str | None, profile: dict) -> str | None:
    if cond == "flavors>=2":
        # Several interface numbers can belong to one flavor.
        count = len({f["name"] for f in profile["flavors"]})
        if count < 2:
            return f"condition flavors>=2 failed: the profile lists {count}"
    if cond == "has.i18n" and not profile["has"]["i18n"]:
        return "condition has.i18n failed"
    return None


def select(
    rows: list[dict], profile: dict, files: list[str], incremental: list[str] | None = None
) -> dict:
    """Which reviewers run, why, and on which diff surface.

    *files* are the merge-base range's paths. *incremental* is the incremental
    range's paths, or None when there is no such range. A reviewer's globs are
    matched against the paths of its own surface.
    """
    reviewers, skipped = [], []
    for row in rows:
        name = row["name"]
        full = incremental is None or name in MERGE_BASE_REVIEWERS
        surface = "merge-base" if full else "incremental"
        why = _failed_condition(row["cond"], profile)
        if why is None and row["cond"] == "always":
            reviewers.append({"name": name, "why": "always", "surface": surface})
            continue
        if why is None:
            paths = files if full else incremental
            patterns = [e for g in row["globs"] for e in expand_glob(g, profile["addons"])]
            hit = next((p for p in patterns if any(glob_match(p, f) for f in paths)), None)
            if hit is not None:
                reviewers.append({"name": name, "why": hit, "surface": surface})
                continue
            why = f"no path in the {surface} range matches {', '.join(row['globs'])}"
        skipped.append({"name": name, "why": why})
    return {"reviewers": reviewers, "skipped": skipped}


def _read_paths(source: str) -> list[str]:
    try:
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        C.die(f"cannot read {source}: {exc}", C.USAGE)
    return [line for line in text.splitlines() if line.strip()]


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
    sub.add_parser("work", parents=[_common_parser()])
    for name in ("cleanup", "home"):
        p_cl = sub.add_parser(name, parents=[_common_parser()])
        p_cl.add_argument("--work", type=Path, required=True)
    p_co = sub.add_parser("checkout", parents=[_common_parser()])
    p_co.add_argument("--pr", type=int, required=True)
    p_co.add_argument("--work", type=Path, required=True)
    p_bt = sub.add_parser("build-tree", parents=[_common_parser()])
    p_bt.add_argument("--pr", type=int, required=True)
    p_bt.add_argument("--sha", type=_sha, required=True)
    p_bt.add_argument("--path", type=Path, required=True)
    p_bt.add_argument("--approved-fork", action="store_true")
    p_rg = sub.add_parser("ranges", parents=[_common_parser()])
    p_rg.add_argument("--base", required=True)
    p_rg.add_argument("--since", type=_sha)
    p_hk = sub.add_parser("hunks", parents=[_common_parser()])
    p_hk.add_argument("--range", dest="range_", metavar="A..B", required=True)
    p_sl = sub.add_parser("select", parents=[_common_parser()])
    p_sl.add_argument("--files-from", metavar="FILE|-", required=True)
    p_sl.add_argument("--incremental-from", metavar="FILE")
    sub.add_parser("env", parents=[_common_parser()])
    p_fv = sub.add_parser("fanout-verify", parents=[_common_parser()])
    p_fv.add_argument("--script-file", type=Path, metavar="FILE")
    p_vd = sub.add_parser("verdict", parents=[_common_parser()])
    p_vd.add_argument("--findings", type=Path, metavar="FILE", required=True)
    p_vd.add_argument("--plan", type=Path, metavar="FILE", required=True)
    p_vd.add_argument("--ships", help="`pr.py ships` value: pr-body ignores commit messages")
    p_ac = sub.add_parser("act", parents=[_common_parser()])
    p_ac.add_argument("--pr", type=int, required=True)
    p_ac.add_argument("--sha", type=_sha, required=True)
    p_ac.add_argument("--verdict", type=Path, metavar="FILE", required=True)
    p_rc = sub.add_parser("ready-check", parents=[_common_parser()])
    p_rc.add_argument("--pr", type=int, required=True)
    p_rc.add_argument("--apply", action="store_true")
    p_rc.add_argument("--expect", type=_sha)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "ready-check" and args.apply and args.expect is None:
        parser.error("--apply needs --expect <sha>")
    root = C.repo_root(getattr(args, "root", None))
    code = C.OK
    if args.command == "select":
        # Read before the chdir below: relative list paths belong to the caller.
        files = _read_paths(args.files_from)
        since = args.incremental_from
        incremental = None if since is None else _read_paths(since)
    # Read before chdir: FILE is relative to the caller's directory.
    report = read_report(args.body) if args.command == "finish" else ""
    if args.command == "verdict":
        findings, did_not_run = read_findings(args.findings, args.ships)
        plan = read_plan(args.plan)
    elif args.command == "act":
        applied = read_verdict(args.verdict, args.pr, args.sha)
    if args.command in ("cleanup", "home"):
        # Before the chdir below. Not resolved: a link must stay a link.
        place = Path(os.path.abspath(args.work))
    elif args.command == "checkout":
        place = args.work.resolve()
    elif args.command == "build-tree":
        place = args.path.resolve()
    elif args.command == "fanout-verify":
        # Before the chdir below: the path is the caller's.
        place = None if args.script_file is None else Path(os.path.abspath(args.script_file))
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
            elif args.command == "verdict":
                result = verdict(findings, plan, did_not_run)
            elif args.command == "act":
                result = act(args.pr, args.sha, applied)
            elif args.command == "ready-check":
                result = ready_check(args.pr, args.expect, args.apply)
                code = C.FAIL if args.apply and not result["marked"] else C.OK
            elif args.command == "work":
                result = make_work()
            elif args.command == "cleanup":
                result = cleanup(place)
            elif args.command == "home":
                result = make_home(place)
                if not getattr(args, "json", False):
                    print(result["home"])
                    return code
            elif args.command == "checkout":
                result = checkout(root, args.pr, place)
            elif args.command == "build-tree":
                result = build_tree(root, args.pr, args.sha, place, args.approved_fork)
            elif args.command == "ranges":
                result = ranges(root, args.base, args.since)
            elif args.command == "hunks":
                result = hunks(root, args.range_)
            elif args.command == "fanout-verify":
                result = fanout_verify(place)
                code = C.FAIL if result["status"] == "mismatch" else C.OK
            elif args.command == "select":
                try:
                    rows = parse_reviewers(ROSTER_PATH.read_text(encoding="utf-8"))
                except ValueError as exc:
                    C.die(f"{ROSTER_PATH}: {exc}", C.FAIL)
                result = select(rows, C.load_profile(root), files, incremental)
            else:
                result = env_info(root)
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        return C.FAIL
    C.emit(result, getattr(args, "json", False), _print_text)
    return code


if __name__ == "__main__":
    sys.exit(main())
