# /// script
# requires-python = ">=3.12"
# ///
"""The rules of one address-comments round: scope, round cap, delta review, push, CI.

``start`` lists the PR's feedback, says what an unattended round may act on and
posts the round's comment; ``finish`` turns that comment into the summary. A fork
PR (or one of unknown origin) is refused by every command that would run or push
its code.
Exit codes: 0 ok, 1 fail, 2 usage.
"""

import argparse
import contextlib
import difflib
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import comments
import pr as prcmd
import report
import review

ROUND_CAP = 2
CHANGES_LABEL = "review:changes"
CLEAN_LABEL = "review:clean"
_ACT_SEVERITIES = ("must", "should")
_CI_INTERVAL = 30
_COMMAND_RE = re.compile(re.escape(_markers.OWNER_COMMAND) + r"(?!\S)")


def _open_own_branch(number: int) -> dict:
    data = _gh.pr(number)
    if data["isFork"]:
        C.die(f"PR #{number} is from a fork, or its origin is unknown: its code is never run or pushed to", C.FAIL)
    if data["state"] != "OPEN":
        C.die(f"PR #{number} is not open", C.FAIL)
    return data


def _round_fields(comment: dict, me: str) -> dict | None:
    """The marker fields of an own round comment, else None."""
    if comment["login"] != me or not _markers.first_line_is(comment["body"], comments.REPLY_MARKER):
        return None
    fields = _markers.parse(comment["body"].splitlines()[0], comments.REPLY_MARKER)
    return fields if "round" in fields else None


def _from_plugin(item: dict, me: str) -> bool:
    """wow-dev comments share the owner's account and start with a marker."""
    return item["login"] == me and item["body"].lstrip().startswith("<!-- wow-dev:")


def _asks(item: dict, me: str) -> bool:
    """The owner's account, starting with ``/address``. Agent sessions post with
    that account too, so the author alone says nothing."""
    return item["login"] == me and _COMMAND_RE.match(item["body"]) is not None


def rounds_used(me: str, issue_comments: list[dict]) -> int:
    """Every round ever started on the PR, finished or not."""
    return sum(1 for c in issue_comments if _round_fields(c, me))


def last_round(me: str, issue_comments: list[dict]) -> dict | None:
    """When the newest round started, and whether ``finish`` has run for it."""
    found = [(c["createdAt"], f) for c in issue_comments if (f := _round_fields(c, me))]
    if not found:
        return None
    at, fields = max(found, key=lambda r: r[0])
    return {"at": at, "ended": "done" in fields}


def items(feedback: dict) -> list[dict]:
    """Report findings and every comment someone wrote, each with ``owed`` and the
    ``scope`` an unattended round has for it: ``act``, ``act-if-concrete`` (an
    ``/address`` comment: only when it names a concrete change), ``needs-owner``,
    or ``earlier`` (a previous round answered it)."""
    me = feedback["me"]
    owed = {(o["surface"], o["id"]) for o in feedback["owed"]}
    out = []
    live = feedback["liveReport"]
    for f in live["findings"] if live else []:
        current = live["sha"] == feedback["headSha"]
        in_scope = current and f["severity"] in _ACT_SEVERITIES
        out.append(
            {
                **f,
                "surface": "report-finding",
                "owed": ("report-finding", f["id"]) in owed,
                "scope": "act" if in_scope else "needs-owner",
            }
        )
    for surface, rows in (
        ("conversation", feedback["conversation"]),
        ("inline", feedback["inline"]),
        ("review", feedback["reviews"]),
    ):
        for row in rows:
            if _from_plugin(row, me):
                continue
            if surface == "review" and not (row["body"].strip() or row["state"] == "CHANGES_REQUESTED"):
                continue
            is_owed = (surface, row["id"]) in owed
            if not is_owed:
                scope = "earlier"
            else:
                scope = "act-if-concrete" if _asks(row, me) else "needs-owner"
            out.append({**row, "surface": surface, "owed": is_owed, "scope": scope})
    return out


def _feedback(number: int, me: str, head_sha: str, issue: list[dict], repo: str | None = None) -> list[dict]:
    return items(
        comments.classify(
            me,
            head_sha,
            issue,
            _gh.review_comments(number, repo),
            _gh.reviews(number, repo),
            _gh.review_threads(number, repo),
        )
    )


def owner_asks(number: int, me: str, head_sha: str, issue: list[dict], repo: str | None = None) -> bool:
    """True when an ``/address`` comment is still unanswered."""
    return any(i["scope"] == "act-if-concrete" for i in _feedback(number, me, head_sha, issue, repo))


def start(number: int, unattended: bool = False, max_rounds: int = ROUND_CAP) -> dict:
    """Refuse past the round cap; else post the round comment and list the work.
    With nothing owed, post nothing and return ``round`` null."""
    data = _open_own_branch(number)
    me = _gh.whoami()
    issue = _gh.issue_comments(number)
    found = _feedback(number, me, data["headSha"], issue)
    result = {
        "pr": number,
        "headSha": data["headSha"],
        "headRef": data["headRef"],
        "baseRef": data["baseRef"],
        "unattended": unattended,
        "round": None,
        "comment": None,
        "items": found,
    }
    if not any(i["owed"] for i in found):
        return result
    # An unattended round cannot raise its own limit.
    limit = min(max_rounds, ROUND_CAP) if unattended else max_rounds
    used = rounds_used(me, issue)
    if used >= limit:
        C.die(f"round cap: {used} rounds already started on this PR (limit {limit}); nothing done", C.FAIL)
    marker = _markers.render(comments.REPLY_MARKER, round=used + 1, head=data["headSha"])
    posted = _gh.create_comment(number, f"{marker}\nAddressing review feedback: round {used + 1} started.\n")
    # Read again: what arrived before the round comment counts as answered once the
    # round is done, so the round has to see it.
    try:
        found = _feedback(number, me, data["headSha"], _gh.issue_comments(number))
    except _gh.GhError as exc:
        # The round never started, so its comment must not count toward the cap.
        try:
            _gh.delete_comment(posted["id"])
        except _gh.GhError as failed:
            why = f"{failed.stderr.strip()}; round comment {posted['id']} is still there and counts toward the cap"
            if isinstance(exc, _gh.RateLimitError):
                # Keep the first failure: a rate limit is not hidden by a later one.
                first = f"{exc.stderr.strip()}; then deleting the round comment failed: {why}"
                raise _gh.RateLimitError(exc.argv, exc.returncode, first, exc.kind, exc.reset) from failed
            if isinstance(failed, _gh.RateLimitError):
                raise _gh.RateLimitError(failed.argv, failed.returncode, why, failed.kind, failed.reset) from exc
            raise _gh.GhError(failed.argv, failed.returncode, why) from exc
        raise
    return result | {"round": used + 1, "comment": posted["id"], "items": found}


def delta(root: Path, number: int, since: str, work: Path) -> dict:
    """Fan-out arguments for the commits after *since*, with the refuter off."""
    _open_own_branch(number)
    info = review.intake(number)
    if not review._is_ancestor(root, since, "HEAD"):
        C.die(f"{since} is not an ancestor of HEAD", C.FAIL)
    ranges = review.ranges(root, since)
    if not ranges["files"]:
        C.die(f"nothing committed after {since}", C.FAIL)
    rows = review.parse_reviewers(review.ROSTER_PATH.read_text(encoding="utf-8"))
    chosen = review.select(rows, C.load_profile(root), ranges["files"], None)
    head = review._git(root, "rev-parse", "HEAD").strip()
    # No PR title or body: the sweep reads the new commit messages only.
    info |= {"headSha": head, "title": "", "body": ""}
    args = report._workflow_args(root, info, False, ranges, chosen["reviewers"], work)
    return {"workflowArgs": args | {"refute": False}}


def push(root: Path, number: int) -> dict:
    """A plain push of HEAD to the PR's branch. Removes ``review:clean``, which
    spoke for the old head. A label that cannot be removed does not fail the
    push; ``cleanLabelLeft`` reports it."""
    data = _open_own_branch(number)
    branch = data["headRef"]
    if branch in (data["baseRef"], "main", "master"):
        C.die(f"the PR's branch is {branch}: not pushing to it", C.FAIL)
    head = review._git(root, "rev-parse", "HEAD").strip()
    if head == data["headSha"]:
        C.die("nothing to push: HEAD is the PR head", C.FAIL)
    if not review._is_ancestor(root, data["headSha"], head):
        C.die(f"HEAD does not contain the PR head {data['headSha']}: nothing pushed", C.FAIL)
    review._git(root, "push", "origin", f"HEAD:refs/heads/{branch}")
    result = {"pushed": head, "branch": branch}
    if CLEAN_LABEL in data["labels"]:
        try:
            _gh.remove_label(number, CLEAN_LABEL)
        except _gh.GhError as exc:
            print(exc, file=sys.stderr)
            result["cleanLabelLeft"] = True
    return result


def ci_state(checks: list[dict]) -> str:
    statuses = {c["status"] for c in checks}
    if "FAIL" in statuses:
        return "red"
    # No check, or only skipped ones, is not green: CI may not have started.
    # HELD is a failure the `do not merge` label caused: it counts as a pass.
    return "green" if statuses & {"PASS", "HELD"} and "PENDING" not in statuses else "pending"


def ci(sha: str, wait: int) -> dict:
    """Poll the checks on *sha* until one fails, they read green twice in a row
    (a workflow can register after another has passed), or *wait* seconds pass."""
    deadline = time.monotonic() + wait
    greens = 0
    while True:
        checks = review.ci_checks(sha)
        state = ci_state(checks)
        greens = greens + 1 if state == "green" else 0
        if state == "red" or greens == 2:
            break
        if time.monotonic() >= deadline:
            state = "pending"
            break
        time.sleep(_CI_INTERVAL)
    return {"sha": sha, "state": state, "checks": checks}


def finish(number: int, comment_id: int, body: str, done: bool = False, clear_sha: str | None = None) -> dict:
    """Replace the round comment with its summary and mark the round ended. Only
    ``done=yes`` makes its feedback count as answered. ``clear_sha`` also removes
    ``review:changes``, only when that commit is the PR head and its CI is green."""
    me = _gh.whoami()
    target = next((c for c in _gh.issue_comments(number) if c["id"] == comment_id), None)
    fields = _round_fields(target, me) if target else None
    if fields is None:
        C.die(f"{comment_id} is not your round comment on PR {number}", C.USAGE)
    if _markers.first_line_is(body, comments.REPLY_MARKER):
        body = body.partition("\n")[2]
    fields["done"] = "yes" if done else "no"
    marker = _markers.render(comments.REPLY_MARKER, **fields)
    posted = _gh.update_comment(comment_id, f"{marker}\n{body}")
    result = {"url": posted["url"], "labelRemoved": False, "blockers": []}
    if clear_sha is None:
        return result
    data = _gh.pr(number)
    if data["headSha"] != clear_sha:
        result["blockers"].append("head-moved")
    state = ci_state(review.ci_checks(clear_sha))
    if state != "green":
        result["blockers"].append(f"checks-{state}")
    if not result["blockers"] and CHANGES_LABEL in data["labels"]:
        _gh.remove_label(number, CHANGES_LABEL)
        result["labelRemoved"] = True
    return result


# Lines an address round never changes: any line containing, as a whole word in any case,
# close/closes/closed/closing, fix/fixes/fixed/fixing, resolve/resolves/resolved/resolving or
# Refs, whatever follows it; markdown headings; the attribution line. Underscores count as word
# boundaries, so _Closes_ is matched like *Closes*. Prose such as "this fix closes the gap" is
# therefore not editable here, on purpose.
_PROTECTED_RE = re.compile(
    r"(?<![^\W_])(?:clos(?:e[sd]?|ing)|fix(?:e[sd]|es|ing)?|resolv(?:e[sd]?|ing)|refs)(?![^\W_])"
    r"|^\s*#{1,6}\s|generated with \[?claude code",
    re.I,
)
_NAME_MIN = 8


def _names_line(line: str, names: list[str]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", line) for n in names)


MODES = ("attended", "unattended")


def edit_body(number: int, new_body: str, names: list[str], mode: str | None = None) -> dict:
    """Replace the PR body with *new_body* when the body ships and every removed,
    changed or added line contains one of *names*. Never touches the title.
    *mode* (attended or unattended) is required; both edit under the same guard and
    the result carries it as ``mode`` (``None`` when it was refused as invalid).
    Returns ``ok`` and, when refused, ``reason``."""
    def refuse(reason: str) -> dict:
        return {"ok": False, "reason": reason, "changed": [], "mode": mode if mode in MODES else None}

    if mode not in MODES:
        return refuse("pass --mode attended or --mode unattended")
    data = _open_own_branch(number)
    kind = prcmd.ships(Path.cwd())["ships"]
    if kind != "pr-body":
        return refuse(f"the body does not ship ({kind}): needs owner")
    names = [n.strip() for n in names]
    if not names or any(len(n) < _NAME_MIN for n in names):
        return refuse(f"pass --names with the text the finding names, each at least {_NAME_MIN} characters")
    old = data["body"].splitlines()
    new = new_body.splitlines()
    if old == new:
        return refuse("the body is unchanged")
    if [x for x in old if _PROTECTED_RE.search(x)] != [x for x in new if _PROTECTED_RE.search(x)]:
        return refuse("a closing or Refs line, heading or attribution line would change")
    changed = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        for line in old[i1:i2] + new[j1:j2]:
            if not _names_line(line, names):
                return refuse(f"a line the finding does not name would change: {line[:60]}")
        changed.append({"was": old[i1:i2], "now": new[j1:j2]})
    _gh.set_body(number, new_body)
    return {"ok": True, "changed": changed, "mode": mode}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _print_text(obj: dict) -> None:
    for key, value in obj.items():
        print(f"{key}: {value}")


def _positive(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"not a positive number: {value}")
    return int(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="address.py", description="One address-comments round.", parents=[review._common_parser()]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    commands = {}
    for name in ("start", "delta", "push", "ci", "finish", "edit-body"):
        commands[name] = sub.add_parser(name, parents=[review._common_parser()])
        if name != "ci":
            commands[name].add_argument("--pr", type=int, required=True)
    commands["start"].add_argument("--unattended", action="store_true")
    commands["start"].add_argument("--max-rounds", type=_positive, default=ROUND_CAP)
    commands["delta"].add_argument("--since", type=review._sha, required=True)
    commands["delta"].add_argument("--work", type=Path, required=True)
    commands["ci"].add_argument("--sha", type=review._sha, required=True)
    commands["ci"].add_argument("--wait", type=int, default=540, metavar="SECONDS")
    commands["finish"].add_argument("--comment", type=int, required=True)
    commands["finish"].add_argument("--body", type=Path, metavar="FILE", required=True)
    commands["finish"].add_argument("--done", action="store_true")
    commands["finish"].add_argument("--clear-changes", type=review._sha, metavar="SHA")
    commands["edit-body"].add_argument("--body", type=Path, metavar="FILE", required=True)
    commands["edit-body"].add_argument("--names", action="append", default=[], metavar="TEXT")
    commands["edit-body"].add_argument("--mode", choices=MODES, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "finish" and args.clear_changes and not args.done:
        parser.error("--clear-changes needs --done")
    root = C.repo_root(getattr(args, "root", None))
    # Read before the chdir below: relative paths belong to the caller.
    if args.command in ("finish", "edit-body"):
        try:
            body = args.body.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            C.die(f"cannot read {args.body}: {exc}", C.USAGE)
    work = args.work.resolve() if args.command == "delta" else None
    code = C.OK
    try:
        with contextlib.chdir(root):
            if args.command == "start":
                result = start(args.pr, args.unattended, args.max_rounds)
            elif args.command == "delta":
                result = delta(root, args.pr, args.since, work)
            elif args.command == "push":
                result = push(root, args.pr)
            elif args.command == "ci":
                result = ci(args.sha, args.wait)
                code = C.OK if result["state"] == "green" else C.FAIL
            elif args.command == "edit-body":
                result = edit_body(args.pr, body, args.names, args.mode)
                code = C.OK if result["ok"] else C.FAIL
            else:
                result = finish(args.pr, args.comment, body, args.done, args.clear_changes)
                code = C.FAIL if result["blockers"] else C.OK
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        return C.FAIL
    C.emit(result, getattr(args, "json", False), _print_text)
    return code


if __name__ == "__main__":
    sys.exit(main())
