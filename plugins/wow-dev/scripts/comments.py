# /// script
# requires-python = ">=3.12"
# ///
"""PR feedback from all three GitHub surfaces, and marker-tagged replies.

``fetch`` is read-only and judges nothing: it normalizes the comments, says which
ones are dead and why, and computes what is still owed. ``reply`` posts only
bodies that carry the address-comments marker.
Exit codes: 0 ok, 1 fail, 2 usage.
"""

import argparse
import contextlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import review

REPLY_MARKER = "address-comments"
_OWED_SEVERITIES = ("must", "should")
_SEVERITY_SIGNS = {"⛔": "must", "⚠": "should", "ℹ": "info"}
_DISMISS_RE = re.compile(re.escape(_markers.DISMISS_COMMAND) + r"[ \t]+(F[0-9]+)[ \t]+(\S[^\n]*)")
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_WHERE_SPLIT_RE = re.compile(r"[,;]|<br\s*/?>|\s(?:and|&)\s")
_WHERE_RE = re.compile(r"(?P<file>.+?):(?P<line>\d+)(?:-\d+)?(?=\s|$)")


# --------------------------------------------------------------------------
# classification
# --------------------------------------------------------------------------


def _severity(cell: str) -> str:
    text = cell.strip()
    for sign, name in _SEVERITY_SIGNS.items():
        if text.startswith(sign):
            return name
    return text.strip("*`").lower()


def _where(cell: str) -> tuple[str | None, int | None]:
    """File and line of the first location a ``where`` cell names."""
    text = _LINK_RE.sub(r"\1", cell).replace("`", "")
    text = _WHERE_SPLIT_RE.split(text)[0].strip()
    match = _WHERE_RE.match(text)
    if match is None:
        return text or None, None
    return match.group("file"), int(match.group("line"))


def findings(body: str) -> list[dict]:
    """The report's Findings table as ``{id,severity,file,line,problem,fix}``."""
    out = []
    for row in review.report_findings(body):
        file, line = _where(row.get("where", ""))
        out.append(
            {
                "id": row.get("id", ""),
                "severity": _severity(row.get("sev", "")),
                "file": file,
                "line": line,
                "problem": row.get("problem", ""),
                "fix": row.get("fix", ""),
            }
        )
    return out


def dismissal(comment: dict, me: str) -> dict | None:
    """``{id, reason, by, url}`` when the owner's account starts the comment with
    ``/dismiss F<n> <reason>``; a reason is required. Agents share the account and
    never write it, so the account plus the exact form is what counts."""
    match = _DISMISS_RE.match(comment["body"]) if comment["login"] == me else None
    if match is None:
        return None
    return {
        "id": match.group(1),
        "reason": match.group(2).strip(),
        "by": comment["login"],
        "url": comment["url"],
    }


def dismissals(me: str, issue_comments: list[dict], after: str) -> list[dict]:
    """Dismissals posted after *after* (the newest comment the last round had
    read), oldest first. One at or before it was already read: reading it again
    would undo a reinstatement."""
    return [
        d
        for c in _by_age(issue_comments)
        if c["createdAt"] > after and (d := dismissal(c, me)) is not None
    ]


def _drop_reason(comment: dict, me: str) -> str | None:
    """Why an own marker comment is dead. Anyone else's comment stays feedback,
    whatever its first line says."""
    if comment["login"] != me:
        return None
    body = comment["body"]
    if _markers.first_line_is(body, "review-pr:superseded"):
        return "superseded-report"
    if _markers.first_line_is(body, "review-pr:in-progress"):
        return "placeholder"
    if _markers.first_line_is(body, "verify"):
        return "verify-comment"
    if _markers.first_line_is(body, REPLY_MARKER):
        return "own-reply"
    return None


def _reply_fields(comment: dict) -> dict:
    return _markers.parse(comment["body"].splitlines()[0], REPLY_MARKER) or {}


def _by_age(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda c: (c["createdAt"], c["id"]))


def classify(
    me: str,
    head_sha: str,
    issue_comments: list[dict],
    review_comments: list[dict],
    reviews: list[dict],
    threads: list[dict],
) -> dict:
    """The ``fetch`` result minus the PR number, from the raw surfaces."""
    issue_comments = _by_age(issue_comments)
    review_comments = _by_age(review_comments)

    # The newest own report is the live one; an older one that was never folded is dead too.
    reports = [c for c in issue_comments if c["login"] == me and review.live_report(c)]
    live, report_comment = None, None
    if reports:
        report_comment = reports[-1]
        live = {
            "id": report_comment["id"],
            "sha": review.live_report(report_comment)["reviewedSha"],
            "findings": findings(report_comment["body"]),
        }
    stale = {c["id"] for c in reports[:-1]}

    # A review carries its time as submittedAt; a pending one has not replied to anything.
    submitted_reviews = [
        {**r, "createdAt": r["submittedAt"]} for r in reviews if r["submittedAt"] is not None
    ]
    own_replies = [
        c
        for c in [*issue_comments, *review_comments, *submitted_reviews]
        if _drop_reason(c, me) == "own-reply"
    ]
    # From the first round comment (address.py) on, only a finished round answers
    # anything, as of when it started: what arrived during it, or before a round that
    # died, stays owed. Replies older than that still answer.
    rounds = [(c, f) for c in own_replies if "round" in (f := _reply_fields(c))]
    answering = own_replies
    if rounds:
        first = min(c["createdAt"] for c, _ in rounds)
        answering = [c for c in own_replies if c["createdAt"] < first]
        answering += [c for c, f in rounds if f.get("done") == "yes"]
    last = max(answering, key=lambda c: (c["createdAt"], c["id"]), default=None)
    # Times have one-second resolution: a tie stays owed rather than being missed.
    since = last["createdAt"] if last else ""

    dropped: list[dict] = []
    owed: list[dict] = []

    def owe(item: dict, surface: str, created: str) -> None:
        owed.append(
            {"id": item["id"], "login": item["login"], "surface": surface, "createdAt": created}
        )

    conversation = []
    for c in issue_comments:
        if report_comment and c["id"] == report_comment["id"]:
            continue  # returned as liveReport; its findings are owed one by one
        reason = "superseded-report" if c["id"] in stale else _drop_reason(c, me)
        if reason is None and dismissal(c, me):
            reason = "dismissal"
        if reason:
            dropped.append({"id": c["id"], "reason": reason})
            continue
        conversation.append({k: c[k] for k in ("id", "login", "body", "url", "createdAt")})
        if c["createdAt"] >= since:
            owe(c, "conversation", c["createdAt"])

    thread_of = {cid: t for t in threads for cid in t["commentIds"]}
    submitted = {r["id"]: r["submittedAt"] for r in reviews}
    inline = []
    for c in review_comments:
        thread = thread_of.get(c["id"]) or thread_of.get(c["inReplyTo"])
        resolved = bool(thread and thread["isResolved"])
        reason = "resolved-thread" if resolved else _drop_reason(c, me)
        if reason:
            dropped.append({"id": c["id"], "reason": reason})
            continue
        inline.append(
            {
                "id": c["id"],
                "path": c["path"],
                "line": c["line"],
                "body": c["body"],
                "login": c["login"],
                "inReplyTo": c["inReplyTo"],
                "outdated": thread["isOutdated"] if thread else c["lineDetached"],
                "resolved": resolved,
            }
        )
        # A comment drafted in a review becomes visible when the review is submitted.
        visible = submitted.get(c["reviewId"], c["createdAt"])
        if visible is not None and max(visible, c["createdAt"]) >= since:
            owe(c, "inline", c["createdAt"])

    review_list = []
    for r in reviews:
        reason = _drop_reason(r, me)
        if reason:
            dropped.append({"id": r["id"], "reason": reason})
            continue
        review_list.append({k: r[k] for k in ("id", "login", "state", "body", "submittedAt")})
        at = r["submittedAt"]
        # GitHub wraps every inline comment and reply in a review with no body of its own.
        says_something = r["body"].strip() or r["state"] == "CHANGES_REQUESTED"
        if at is not None and says_something and at >= since:
            owe(r, "review", at)

    if live and live["sha"] == head_sha:
        for f in live["findings"]:
            if f["severity"] in _OWED_SEVERITIES:
                owe({"id": f["id"], "login": me}, "report-finding", report_comment["createdAt"])

    return {
        "headSha": head_sha,
        "me": me,
        "conversation": conversation,
        "inline": inline,
        "reviews": review_list,
        "dropped": dropped,
        "owed": sorted(owed, key=lambda o: o["createdAt"]),
        "liveReport": live,
        "lastAddressReply": {"id": last["id"], "createdAt": since} if last else None,
    }


# --------------------------------------------------------------------------
# fetch, reply
# --------------------------------------------------------------------------


def fetch(number: int) -> dict:
    me = _gh.whoami()
    head_sha = _gh.pr(number)["headSha"]
    result = classify(
        me,
        head_sha,
        _gh.issue_comments(number),
        _gh.review_comments(number),
        _gh.reviews(number),
        _gh.review_threads(number),
    )
    return {"pr": number, **result}


def reply(number: int, body_file: Path, in_reply_to: int | None = None) -> dict:
    try:
        body = body_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        C.die(f"cannot read {body_file}: {exc}", C.USAGE)
    if not _markers.first_line_is(body, REPLY_MARKER):
        C.die(f"line 1 of {body_file} must be {_markers.render(REPLY_MARKER)}", C.USAGE)
    if in_reply_to is None:
        posted = _gh.create_comment(number, body)
    else:
        target = next((c for c in _gh.review_comments(number) if c["id"] == in_reply_to), None)
        if target is None:
            C.die(f"{in_reply_to} is not an inline comment on PR {number}", C.USAGE)
        # GitHub accepts replies to a thread's first comment only.
        posted = _gh.reply_review_comment(number, target["inReplyTo"] or in_reply_to, body)
    return {"id": posted["id"], "url": posted["url"]}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _print_text(obj: dict) -> None:
    for key, value in obj.items():
        print(f"{key}: {value}")


def _common_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    fmt.add_argument("--text", action="store_true", default=argparse.SUPPRESS)
    return p


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="comments.py", description="PR feedback and replies.", parents=[_common_parser()]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_fetch = sub.add_parser("fetch", parents=[_common_parser()])
    p_fetch.add_argument("--pr", type=int, required=True)
    p_reply = sub.add_parser("reply", parents=[_common_parser()])
    p_reply.add_argument("--pr", type=int, required=True)
    p_reply.add_argument("--body", type=Path, metavar="FILE", required=True)
    p_reply.add_argument("--in-reply-to", type=int, metavar="ID")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = C.repo_root(getattr(args, "root", None))
    # A relative body path means relative to where the caller stands, not to --root.
    body = args.body.resolve() if args.command == "reply" else None
    try:
        with contextlib.chdir(root):
            if args.command == "fetch":
                result = fetch(args.pr)
            else:
                result = reply(args.pr, body, args.in_reply_to)
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        return C.FAIL
    C.emit(result, getattr(args, "json", False), _print_text)
    return C.OK


if __name__ == "__main__":
    sys.exit(main())
