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
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import comments
import report
import review

ROUND_CAP = 2
CHANGES_LABEL = "review:changes"
_ACT_SEVERITIES = ("must", "should")
_CI_INTERVAL = 30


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


def _by_owner(item: dict, me: str) -> bool:
    """Written by the owner by hand: wow-dev comments share the account and start
    with a marker."""
    return item["login"] == me and not item["body"].lstrip().startswith("<!-- wow-dev:")


def rounds_used(me: str, issue_comments: list[dict], review_comments: list[dict], reviews: list[dict]) -> int:
    """Rounds started since the owner last said something."""
    said = [c["createdAt"] for c in [*issue_comments, *review_comments] if _by_owner(c, me)]
    said += [r["submittedAt"] for r in reviews if r["submittedAt"] and r["body"].strip() and _by_owner(r, me)]
    since = max(said, default="")
    return sum(1 for c in issue_comments if _round_fields(c, me) and c["createdAt"] >= since)


def items(feedback: dict) -> list[dict]:
    """Report findings and every comment someone wrote, each with ``owed`` and the
    ``scope`` an unattended round has for it: ``act``, ``act-if-concrete`` (the
    owner's: only when it names a concrete change), ``needs-owner``, or ``earlier``
    (a previous round answered it)."""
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
            if row["login"] == me and not _by_owner(row, me):
                continue
            if surface == "review" and not (row["body"].strip() or row["state"] == "CHANGES_REQUESTED"):
                continue
            is_owed = (surface, row["id"]) in owed
            if not is_owed:
                scope = "earlier"
            else:
                scope = "act-if-concrete" if _by_owner(row, me) else "needs-owner"
            out.append({**row, "surface": surface, "owed": is_owed, "scope": scope})
    return out


def start(number: int, unattended: bool = False, max_rounds: int = ROUND_CAP) -> dict:
    """Refuse past the round cap; else post the round comment and list the work.
    With nothing owed, post nothing and return ``round`` null."""
    data = _open_own_branch(number)
    me = _gh.whoami()
    issue = _gh.issue_comments(number)
    inline = _gh.review_comments(number)
    reviews = _gh.reviews(number)
    feedback = comments.classify(me, data["headSha"], issue, inline, reviews, _gh.review_threads(number))
    found = items(feedback)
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
    used = rounds_used(me, issue, inline, reviews)
    if used >= limit:
        C.die(f"round cap: {used} rounds since the owner's last comment (limit {limit}); nothing done", C.FAIL)
    marker = _markers.render(comments.REPLY_MARKER, round=used + 1, head=data["headSha"])
    posted = _gh.create_comment(number, f"{marker}\nAddressing review feedback: round {used + 1} started.\n")
    return result | {"round": used + 1, "comment": posted["id"]}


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
    # No PR body: the sweep reads the new commit messages only.
    info |= {"headSha": head, "body": ""}
    args = report._workflow_args(root, info, False, ranges, chosen["reviewers"], work)
    return {"workflowArgs": args | {"refute": False}}


def push(root: Path, number: int) -> dict:
    """A plain push of HEAD to the PR's branch."""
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
    return {"pushed": head, "branch": branch}


def ci_state(checks: list[dict]) -> str:
    statuses = {c["status"] for c in checks}
    if "FAIL" in statuses:
        return "red"
    # No check, or only skipped ones, is not green: CI may not have started.
    return "green" if "PASS" in statuses and "PENDING" not in statuses else "pending"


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


def finish(number: int, comment_id: int, body: str, clear_sha: str | None = None) -> dict:
    """Replace the round comment with its summary. ``clear_sha`` also removes
    ``review:changes``, only when that commit is the PR head and its CI is green."""
    me = _gh.whoami()
    target = next((c for c in _gh.issue_comments(number) if c["id"] == comment_id), None)
    fields = _round_fields(target, me) if target else None
    if fields is None:
        C.die(f"{comment_id} is not your round comment on PR {number}", C.USAGE)
    if _markers.first_line_is(body, comments.REPLY_MARKER):
        body = body.partition("\n")[2]
    marker = _markers.render(comments.REPLY_MARKER, **(fields | {"done": "yes"}))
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
    for name in ("start", "delta", "push", "ci", "finish"):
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
    commands["finish"].add_argument("--clear-changes", type=review._sha, metavar="SHA")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = C.repo_root(getattr(args, "root", None))
    # Read before the chdir below: relative paths belong to the caller.
    if args.command == "finish":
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
            else:
                result = finish(args.pr, args.comment, body, args.clear_changes)
                code = C.FAIL if result["blockers"] else C.OK
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        return C.FAIL
    C.emit(result, getattr(args, "json", False), _print_text)
    return code


if __name__ == "__main__":
    sys.exit(main())
