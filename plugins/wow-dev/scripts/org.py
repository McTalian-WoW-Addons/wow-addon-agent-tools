# /// script
# requires-python = ">=3.12"
# ///
"""Onboarded repos, their open PRs, what each PR needs, and the sessions spawned for them.

``repos``, ``prs``, ``needs``, ``status`` and ``quota`` only read GitHub. ``track`` writes
one local file, ``$XDG_STATE_HOME/wow-dev/sessions.json``. Nothing here starts a
session. Settings: ``org.json`` at the plugin root. Output is always JSON.
Exit codes: 0 ok, 1 fail, 2 usage.
"""

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import address
import review

PLUGIN_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = PLUGIN_DIR / "org.json"
MANIFEST_PATH = PLUGIN_DIR / ".claude-plugin" / "plugin.json"
KINDS = ("review", "address")
_CLEAN = ("clean", "clean-needs-ingame")
# The report wow-dev v1 posted: no marker and no digest, only this first line.
_LEGACY_RE = re.compile(r"## wow-dev review — ([0-9a-f]{7,40})\s*")
_PR_KEYS = ("number", "title", "author", "isDraft", "headRef", "headSha", "baseRef", "labels", "url", "updatedAt")


# --------------------------------------------------------------------------
# repos, prs
# --------------------------------------------------------------------------


def load_config() -> dict:
    config = C.read_json(CONFIG_PATH)
    if config is None:
        C.die(f"cannot read {CONFIG_PATH}", C.FAIL)
    return config


def onboarded(repo: str) -> bool:
    """True when the repo's committed settings enable the wow-dev plugin."""
    text = _gh.file_text(".claude/settings.json", repo)
    try:
        plugins = json.loads(text or "{}")["enabledPlugins"]
        return any(k.startswith("wow-dev@") and v is True for k, v in plugins.items())
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        return False


def _repo_row(info: dict) -> dict:
    return {
        "repo": info["repo"],
        "name": info["name"],
        "onboarded": onboarded(info["repo"]),
        "defaultBranch": info["defaultBranch"],
    }


def repos(config: dict) -> list[dict]:
    """The org's repos and ``extraRepos``, archived and excluded ones left out."""
    found = {r["repo"]: r for r in _gh.repos(config["org"])}
    for name in config["extraRepos"]:
        if name not in found:
            found[name] = _gh.repo_info(name)
    exclude = set(config["exclude"])
    return [
        _repo_row(r)
        for _, r in sorted(found.items())
        if not r["isArchived"] and not exclude & {r["repo"], r["name"]}
    ]


def _targets(config: dict, repo: str | None) -> list[str]:
    if repo is None:
        return [r["repo"] for r in repos(config) if r["onboarded"]]
    if not onboarded(repo):
        C.die(f"{repo} does not enable wow-dev in .claude/settings.json", C.FAIL)
    return [repo]


def _open_prs(config: dict, repo: str | None, number: int | None = None) -> list[tuple[str, dict]]:
    found = [(name, p) for name in _targets(config, repo) for p in _gh.open_prs(name)]
    if number is None:
        return found
    found = [(name, p) for name, p in found if p["number"] == number]
    if not found:
        C.die(f"#{number} is not an open PR of {repo}", C.FAIL)
    return found


def _pr_row(repo: str, data: dict) -> dict:
    return {"repo": repo, **{k: data[k] for k in _PR_KEYS}}


def prs(config: dict, repo: str | None = None) -> list[dict]:
    return [_pr_row(name, p) for name, p in _open_prs(config, repo)]


# --------------------------------------------------------------------------
# needs
# --------------------------------------------------------------------------


def last_report(comments: list[dict], head: str) -> dict | None:
    """The newest report among *comments*, which must all be the gh account's own.
    A v1 report names 7 characters of the commit and states no verdict read here."""
    for comment in reversed(comments):
        live = review.live_report(comment)
        if live:
            verdict = live["verdict"] if live["complete"] else "incomplete"
            return {"sha": live["reviewedSha"], "verdict": verdict, "legacy": False}
        lines = comment["body"].splitlines()
        match = _LEGACY_RE.fullmatch(lines[0]) if lines else None
        if match:
            short = match.group(1)
            return {"sha": head if head.startswith(short) else short, "verdict": None, "legacy": True}
    return None


def _decide(
    me: str, repo: str, data: dict, comments: list[dict], report: dict | None, in_game: dict | None
) -> tuple[str, str]:
    """``(needs, why)``; the first rule that matches wins."""
    if report is None:
        return "review", "no review report"
    if report["sha"] != data["headSha"]:
        return "review", f"the last report is for {report['sha'][:7]}, the head is {data['headSha'][:7]}"
    if report["verdict"] == "incomplete":
        return "review", "the review at the head is incomplete"
    if report["verdict"] == "changes":
        return "address", "the review at the head asks for changes"
    if address.CHANGES_LABEL in data["labels"]:
        return "address", f"labelled {address.CHANGES_LABEL}"
    if report["verdict"] not in _CLEAN:
        return "none", "the v1 report at the head states no verdict that is read here"
    if address.owner_asks(data["number"], me, data["headSha"], comments, repo):
        return "address", f"an {_markers.OWNER_COMMAND} comment is unanswered"
    if in_game and in_game["state"] == "pending":
        return "verify", "the review is clean and the in-game check is pending"
    # Not "address": a failed in-game record gives an address round nothing to act on.
    if in_game and in_game["state"] in ("failure", "error"):
        return "none", "the review is clean and the in-game check failed"
    if not data["isDraft"]:
        return "none", "the review is clean and the PR is not a draft"
    blockers = review.ready_check(data["number"], repo=repo)["blockers"]
    if blockers:
        return "none", f"clean draft, not ready: {', '.join(blockers)}"
    return "ready", "clean draft with green checks"


def need(config: dict, me: str, repo: str, data: dict) -> dict:
    everyone = _gh.issue_comments(data["number"], repo)
    comments = sorted((c for c in everyone if c["login"] == me), key=review._age)
    report = last_report(comments, data["headSha"])
    state = next(
        (s["state"] for s in _gh.statuses(data["headSha"], repo) if s["context"] == review.IN_GAME_CONTEXT),
        None,
    )
    in_game = None if state is None else {"sha": data["headSha"], "state": state}
    needs, why = _decide(me, repo, data, everyone, report, in_game)
    author = data["author"]
    bot = data["isBot"] or author == "renovate" or author.startswith("app/") or author.endswith("[bot]")
    dispatchable = author in config["dispatchAuthors"] and not bot
    reviewing = review.REVIEWING_LABEL in data["labels"] or bool(review._placeholders(comments))
    # address.py would refuse these, so a session for them would do nothing.
    if needs == "address" and data["isFork"]:
        dispatchable, why = False, f"{why}; a fork PR is never pushed to"
    elif needs == "address" and address.rounds_used(me, comments) >= address.ROUND_CAP:
        dispatchable, why = False, f"{why}; the unattended round cap is used up"
    # A second review would write over the first one's placeholder, and a push
    # would move the head under it.
    elif needs in KINDS and reviewing:
        dispatchable, why = False, f"{why}; a review is already in progress"
    return {
        **_pr_row(repo, data),
        "needs": needs,
        "why": why,
        "dispatchable": dispatchable,
        "lastReport": report,
        "lastRound": address.last_round(me, comments),
        "inGame": in_game,
    }


def needs(config: dict, repo: str | None = None, number: int | None = None) -> list[dict]:
    found = _open_prs(config, repo, number)
    me = _gh.whoami()
    return [need(config, me, name, p) for name, p in found]


# --------------------------------------------------------------------------
# status
# --------------------------------------------------------------------------


def plugin_repo() -> str:
    url = (C.read_json(MANIFEST_PATH) or {}).get("repository", "")
    return url.removeprefix("https://github.com/").strip("/")


def status(config: dict) -> dict:
    """Open issues and PRs with a ``phase:`` label, by phase, and the quota left (``null`` if unreadable)."""
    names = _targets(config, None)
    if plugin_repo() not in names:
        names.append(plugin_repo())
    phases: dict[str, list[dict]] = {}
    for name in names:
        for item in sorted(_gh.open_issues(name), key=lambda i: i["number"]):
            for label in item["labels"]:
                if label.startswith("phase:"):
                    phases.setdefault(label, []).append({"repo": name, **item})
    return {"phases": dict(sorted(phases.items())), "quota": _quota_left()}


def _quota_left() -> dict | None:
    """Remaining GraphQL and REST with the reset time, from the read ``quota`` uses; None when unreadable."""
    resources = _gh.rate_limit()
    out = {}
    for name, key in (("graphql", "graphql"), ("rest", "core")):
        row = resources.get(key)
        if not isinstance(row, dict):
            return None
        values = [row.get(k) for k in ("remaining", "limit", "reset")]
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in values):
            return None
        out[name] = {"remaining": values[0], "limit": values[1], "resetAt": _gh._iso(values[2])}
    return out


# --------------------------------------------------------------------------
# track
# --------------------------------------------------------------------------


def state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME", "")
    # The XDG spec says to ignore a relative value.
    home = Path(base) if os.path.isabs(base) else Path.home() / ".local" / "state"
    return home / "wow-dev" / "sessions.json"


def sessions() -> list[dict]:
    path = state_path()
    if not path.exists():
        return []
    data = C.read_json(path)
    if data is None or not isinstance(data.get("sessions"), list):
        # Writing over it would forget which sessions are live.
        C.die(f"{path} is not a session file; fix or delete it", C.FAIL)
    return data["sessions"]


def _save(rows: list[dict]) -> None:
    C.write_json(state_path(), {"sessions": rows})


def track_add(session: str, repo: str, number: int, kind: str, sha: str) -> dict:
    rows = sessions()
    # GitHub repo names ignore case.
    key = (repo.casefold(), number)
    live = next((r for r in rows if r["state"] == "live" and (r["repo"].casefold(), r["pr"]) == key), None)
    if live:
        C.die(f"session {live['sessionId']} is already live for {repo}#{number}", C.FAIL)
    now = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = {
        "sessionId": session,
        "repo": repo,
        "pr": number,
        "kind": kind,
        "headSha": sha,
        "createdAt": now,
        "state": "live",
    }
    _save([*rows, row])
    return row


def _matching(rows: list[dict], session: str) -> list[dict]:
    found = [r for r in rows if r["sessionId"] == session]
    if not found:
        C.die(f"no session {session} in {state_path()}", C.FAIL)
    return found


def track_done(session: str) -> dict:
    rows = sessions()
    found = _matching(rows, session)
    for row in found:
        row["state"] = "done"
    _save(rows)
    return {"sessions": found}


def track_remove(session: str) -> dict:
    rows = sessions()
    found = _matching(rows, session)
    _save([r for r in rows if r not in found])
    return {"sessions": found}


# --------------------------------------------------------------------------
# quota
# --------------------------------------------------------------------------

# Owner's choice, set from measured gh call counts (docs/decisions/84-rate-limit-budget.md).
GRAPHQL_PER_SESSION = 150
GRAPHQL_MARGIN = 500


def quota(live: int) -> dict:
    """GraphQL left against the floor for one more session beside *live* running ones."""
    graphql = _gh.rate_limit().get("graphql")
    if not graphql:
        raise _gh.GhError(["gh", "api", "rate_limit"], 0, "could not read the rate limit")
    floor = GRAPHQL_PER_SESSION * (live + 1) + GRAPHQL_MARGIN
    return {
        "remaining": graphql["remaining"],
        "limit": graphql["limit"],
        "floor": floor,
        "resetAt": _gh._iso(graphql["reset"]),
        "ok": graphql["remaining"] >= floor,
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    common = [review._common_parser()]
    parser = argparse.ArgumentParser(prog="org.py", description="PRs across onboarded repos.", parents=common)
    parser.add_argument("--count-calls", action="store_true", help="add ghCalls (gh invocations by quota; a paged read counts once) to the output")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("repos", parents=common)
    sub.add_parser("status", parents=common)
    sub.add_parser("prs", parents=common).add_argument("--repo", metavar="O/R")
    p_needs = sub.add_parser("needs", parents=common)
    p_needs.add_argument("--repo", metavar="O/R")
    p_needs.add_argument("--pr", type=int)
    sub.add_parser("quota", parents=common).add_argument("--live", type=int, default=0, help="sessions running now")
    track = sub.add_parser("track", parents=common).add_subparsers(dest="action", required=True)
    add = track.add_parser("add", parents=common)
    add.add_argument("--session", required=True)
    add.add_argument("--repo", metavar="O/R", required=True)
    add.add_argument("--pr", type=int, required=True)
    add.add_argument("--kind", choices=KINDS, required=True)
    add.add_argument("--sha", type=review._sha, required=True)
    track.add_parser("list", parents=common)
    for name in ("done", "remove"):
        track.add_parser(name, parents=common).add_argument("--session", required=True)
    return parser


def _run(args: argparse.Namespace) -> dict:
    if args.command == "track":
        if args.action == "add":
            return track_add(args.session, args.repo, args.pr, args.kind, args.sha)
        if args.action == "list":
            return {"sessions": sessions()}
        return (track_done if args.action == "done" else track_remove)(args.session)
    if args.command == "quota":
        return quota(args.live)
    config = load_config()
    if args.command == "repos":
        return {"repos": repos(config)}
    if args.command == "prs":
        return {"prs": prs(config, args.repo)}
    if args.command == "needs":
        return {"prs": needs(config, args.repo, args.pr)}
    return status(config)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "needs" and args.pr is not None and args.repo is None:
        parser.error("--pr needs --repo")
    _gh.reset_call_counts()
    try:
        result = _run(args)
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        if args.count_calls:
            print(f"ghCalls: {json.dumps(_gh.call_counts())}", file=sys.stderr)
        return C.FAIL
    if args.count_calls:
        result = {**result, "ghCalls": _gh.call_counts()}
    C.emit(result, True, print)
    if args.command == "quota" and not result["ok"]:
        print(f"GitHub quota too low to start a session: {result['remaining']} left, need {result['floor']}; resets at {result['resetAt']}", file=sys.stderr)
        return C.FAIL
    return C.OK


if __name__ == "__main__":
    sys.exit(main())
