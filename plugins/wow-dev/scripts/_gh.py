# /// script
# requires-python = ">=3.12"
# ///
"""GitHub calls for wow-dev plugin scripts: plain ``gh``, nothing else.

Stdlib only; imported, never run directly. Every function builds an argv, hands
it to ``RUNNER`` (tests replace it) and parses the JSON. A non-zero exit raises
GhError. ``repo="O/R"`` targets another repository; without it, ``gh`` resolves
the repository from the current directory.
"""

from __future__ import annotations

import base64
import datetime
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _ghlog
import _markers

RUNNER: Callable[[list[str], Path], subprocess.CompletedProcess[str]] = C.run

_PR_FIELDS = "number,title,body,author,isDraft,headRefOid,headRefName,baseRefName,url,labels,files,mergeable,mergeStateStatus,state,isCrossRepository"
_LIST_FIELDS = "number,title,author,isDraft,headRefOid,headRefName,baseRefName,url,labels,updatedAt,isCrossRepository"
_REPO_FIELDS = "nameWithOwner,name,isArchived,defaultBranchRef"
# `gh pr view --json files` stops at this many entries.
_PR_VIEW_FILE_CAP = 100


class GhError(Exception):
    """A ``gh`` call that exited non-zero (or returned unreadable output)."""

    def __init__(self, argv: list[str], returncode: int, stderr: str) -> None:
        self.argv = argv
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(f"{' '.join(argv)} failed ({returncode}): {stderr.strip()}")


class RateLimitError(GhError):
    """A call GitHub refused for quota: ``kind`` is graphql, rest or secondary.

    ``reset`` is the epoch second the quota returns, or None (secondary limits
    carry none). Never answer one by retrying or by writing through ``gh api``.
    """

    def __init__(self, argv: list[str], returncode: int, stderr: str, kind: str, reset: int | None) -> None:
        super().__init__(argv, returncode, stderr)
        self.kind = kind
        self.reset = reset
        self.reset_at = _iso(reset)
        when = f"resets at {self.reset_at}" if reset else "no reset time given; wait a few minutes"
        self.args = (f"GitHub {kind} rate limit hit ({when}): {stderr.strip()}",)


def _iso(epoch: int | None) -> str | None:
    if not epoch:
        return None
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# A Retry-After header, when gh's output includes it: seconds to wait.
_RETRY_AFTER = re.compile(r"retry-after[ \t]*:?[ \t]*(\S*)", re.IGNORECASE)
_RETRY_AFTER_CAP = 24 * 3600  # a longer wait is not one GitHub sends; treat it as no reset


def _retry_after(stderr: str) -> int | None:
    """Seconds from a ``Retry-After`` line, or None unless it is a plain whole number within the cap."""
    found = _RETRY_AFTER.search(stderr)
    if not found or not found.group(1).isascii() or not found.group(1).isdigit():
        return None
    seconds = int(found.group(1))
    return seconds if seconds <= _RETRY_AFTER_CAP else None


def _rate_kind(argv: list[str], stderr: str) -> str | None:
    text = stderr.lower()
    if "secondary rate limit" in text or "abuse detection" in text or "(http 429)" in text:
        return "secondary"
    if "rate limit" in text and "exceeded" in text:
        return "graphql" if "graphql" in text or "graphql" in argv else "rest"
    return None


def rate_limit() -> dict[str, dict]:
    """``{resource: {limit, remaining, reset}}`` from ``gh api rate_limit`` (not counted)."""
    try:
        proc = RUNNER(["gh", "api", "rate_limit"], Path.cwd())
        if proc.returncode == 0:
            return json.loads(proc.stdout).get("resources") or {}
    except (OSError, ValueError):
        pass
    return {}


_CALLS = {"graphql": 0, "rest": 0, "other": 0}


_bucket = _ghlog.bucket  # the same classification the call log uses


def call_counts() -> dict[str, int]:
    """``gh`` invocations made through ``_call`` this process, by quota, plus ``total``.
    These are invocations, not API requests: ``gh pr list --limit 1000`` and ``gh api --paginate``
    make one request per page of 100, each counted once here. ``gh api rate_limit`` is not counted."""
    return {**_CALLS, "total": sum(_CALLS.values())}


def reset_call_counts() -> None:
    for key in _CALLS:
        _CALLS[key] = 0


def _call(argv: list[str]) -> str:
    _CALLS[_bucket(argv)] += 1
    try:
        proc = RUNNER(argv, Path.cwd())
    except OSError as exc:
        raise GhError(argv, 127, str(exc)) from exc
    if proc.returncode != 0:
        kind = _rate_kind(argv, proc.stderr)
        if kind:
            wait = _retry_after(proc.stderr)
            if wait is not None:
                reset = int(time.time()) + wait
            else:
                reset = None if kind == "secondary" else (rate_limit().get("graphql" if kind == "graphql" else "core") or {}).get("reset")
            raise RateLimitError(argv, proc.returncode, proc.stderr, kind, reset)
        raise GhError(argv, proc.returncode, proc.stderr)
    return proc.stdout


def _documents(argv: list[str]) -> list:
    """Run *argv* and decode every JSON document on stdout (one per page)."""
    text = _call(argv).strip()
    decoder = json.JSONDecoder()
    docs: list = []
    pos = 0
    while pos < len(text):
        try:
            doc, pos = decoder.raw_decode(text, pos)
        except json.JSONDecodeError as exc:
            raise GhError(argv, 0, f"invalid JSON from gh: {exc}") from exc
        docs.append(doc)
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return docs


def _json(argv: list[str]):
    docs = _documents(argv)
    if len(docs) != 1:
        raise GhError(argv, 0, f"expected one JSON document from gh, got {len(docs)}")
    return docs[0]


def _path(tail: str, repo: str | None) -> str:
    return f"repos/{repo or '{owner}/{repo}'}/{tail}"


def _repo_flag(repo: str | None) -> list[str]:
    return ["--repo", repo] if repo else []


def whoami() -> str:
    return _call(["gh", "api", "user", "--jq", ".login"]).strip()


def pr(n: int, repo: str | None = None) -> dict:
    data = _json(["gh", "pr", "view", str(n), "--json", _PR_FIELDS, *_repo_flag(repo)])
    files = [
        {"path": f["path"], "status": _file_status(f.get("changeType"))}
        for f in data.get("files") or []
    ]
    if len(files) >= _PR_VIEW_FILE_CAP:
        files = _pr_files(n, repo)
    return {
        "number": data["number"],
        "title": data["title"],
        "body": data.get("body") or "",
        "author": (data.get("author") or {}).get("login", ""),
        "isDraft": data["isDraft"],
        # Unknown counts as a fork: its code is not run.
        "isFork": data.get("isCrossRepository") is not False,
        "headSha": data["headRefOid"],
        "headRef": data["headRefName"],
        "baseRef": data["baseRefName"],
        "url": data["url"],
        "labels": [label["name"] for label in data.get("labels") or []],
        "files": files,
        "mergeable": data.get("mergeable") or "UNKNOWN",
        "mergeStateStatus": data.get("mergeStateStatus") or "UNKNOWN",
        "state": data.get("state") or "UNKNOWN",
    }


def _file_status(change_type: str | None) -> str:
    """Normalize a GraphQL changeType to the REST status vocabulary."""
    status = (change_type or "modified").lower()
    return "removed" if status == "deleted" else status


def _pr_files(n: int, repo: str | None) -> list[dict]:
    pages = _documents(["gh", "api", "--paginate", _path(f"pulls/{n}/files", repo)])
    return [{"path": f["filename"], "status": f["status"]} for page in pages for f in page]


def _comment(raw: dict) -> dict:
    return {
        "id": raw["id"],
        "login": (raw.get("user") or {}).get("login", ""),
        "body": raw.get("body") or "",
        "url": raw["html_url"],
        "createdAt": raw["created_at"],
        "updatedAt": raw["updated_at"],
    }


def checkout_pr(n: int) -> None:
    _call(["gh", "pr", "checkout", str(n), "--detach"])


def issue_comments(n: int, repo: str | None = None) -> list[dict]:
    pages = _documents(["gh", "api", "--paginate", _path(f"issues/{n}/comments", repo)])
    return [_comment(raw) for page in pages for raw in page]


def _write_comment(method: str, path: str, body: str) -> dict:
    command = next((c for c in _markers.OWNER_COMMANDS if body.lstrip().startswith(c)), None)
    if command:
        raise GhError(["gh", "api", "-X", method, path], 0, f"a comment may not start with {command}")
    with tempfile.TemporaryDirectory(prefix="wow-dev-gh-") as tmp:
        body_file = Path(tmp) / "body.md"
        body_file.write_text(body, encoding="utf-8")
        return _comment(_json(["gh", "api", "-X", method, path, "-F", f"body=@{body_file}"]))


def create_comment(n: int, body: str, repo: str | None = None) -> dict:
    return _write_comment("POST", _path(f"issues/{n}/comments", repo), body)


def update_comment(comment_id: int, body: str, repo: str | None = None) -> dict:
    return _write_comment("PATCH", _path(f"issues/comments/{comment_id}", repo), body)


def delete_comment(comment_id: int, repo: str | None = None) -> None:
    _call(["gh", "api", "-X", "DELETE", _path(f"issues/comments/{comment_id}", repo)])


def _label_exists(name: str, repo: str | None) -> bool:
    try:
        _call(["gh", "api", _path(f"labels/{urllib.parse.quote(name, safe='')}", repo)])
    except GhError as exc:
        if "HTTP 404" in exc.stderr:
            return False
        raise
    return True


def ensure_label(name: str, color: str, desc: str, repo: str | None = None) -> bool:
    """Create or update the label; return True when it did not exist before."""
    existed = _label_exists(name, repo)
    _call(
        ["gh", "label", "create", name, "--color", color, "--description", desc, "--force"]
        + _repo_flag(repo)
    )
    return not existed


def add_labels(n: int, names: list[str], repo: str | None = None) -> None:
    if not names:
        return
    _call(["gh", "pr", "edit", str(n), "--add-label", ",".join(names), *_repo_flag(repo)])


def remove_label(n: int, name: str, repo: str | None = None) -> None:
    _call(["gh", "pr", "edit", str(n), "--remove-label", name, *_repo_flag(repo)])


def set_body(n: int, body: str, repo: str | None = None) -> None:
    with tempfile.TemporaryDirectory(prefix="wow-dev-gh-") as tmp:
        body_file = Path(tmp) / "body.md"
        body_file.write_bytes(body.encode("utf-8"))
        _call(["gh", "pr", "edit", str(n), "--body-file", str(body_file), *_repo_flag(repo)])


def pr_text(n: int, repo: str | None = None) -> dict:
    """What a squash merge of PR *n* would ship, and where the PR points."""
    fields = "title,body,isDraft,baseRefName,headRefOid"
    return _json(["gh", "pr", "view", str(n), "--json", fields, *_repo_flag(repo)])


def create_pr(head: str, base: str, title: str, body: str) -> int:
    """Open a draft PR and return its number."""
    with tempfile.TemporaryDirectory(prefix="wow-dev-gh-") as tmp:
        body_file = Path(tmp) / "body.md"
        body_file.write_bytes(body.encode("utf-8"))
        argv = ["gh", "pr", "create", "--draft", "--head", head, "--base", base]
        out = _call([*argv, "--title", title, "--body-file", str(body_file)])
    number = out.strip().rsplit("/", 1)[-1]
    if not number.isdigit():
        raise GhError(argv, 0, f"no PR URL from gh: {out.strip()!r}")
    return int(number)


def stack_check() -> None:
    """Raise unless the ``gh stack link`` command is installed."""
    _call(["gh", "stack", "link", "--help"])


def stack_link(numbers: list[int], base: str) -> None:
    """Stack existing PRs, bottom first. Exit 0 does not prove a stack exists."""
    _call(["gh", "stack", "link", "--base", base, *map(str, numbers)])


def stacks_for_pr(n: int, repo: str | None = None) -> list[dict]:
    return _json(["gh", "api", _path(f"stacks?pull_request={n}", repo)])


def set_status(
    sha: str,
    context: str,
    state: str,
    description: str,
    target_url: str | None = None,
    repo: str | None = None,
) -> None:
    argv = ["gh", "api", "-X", "POST", _path(f"statuses/{sha}", repo)]
    argv += ["-f", f"state={state}", "-f", f"context={context}"]
    argv += ["-f", f"description={description}"]
    if target_url:
        argv += ["-f", f"target_url={target_url}"]
    _call(argv)


def statuses(sha: str, repo: str | None = None) -> list[dict]:
    pages = _documents(["gh", "api", "--paginate", _path(f"commits/{sha}/status", repo)])
    return [
        {
            "context": s["context"],
            "state": s["state"],
            "description": s.get("description"),
            "targetUrl": s.get("target_url"),
        }
        for page in pages
        for s in page.get("statuses") or []
    ]


def check_runs(sha: str, repo: str | None = None) -> list[dict]:
    pages = _documents(["gh", "api", "--paginate", _path(f"commits/{sha}/check-runs", repo)])
    return [
        {
            "name": r["name"],
            "status": r["status"],
            "conclusion": r.get("conclusion"),
            "id": r["id"],
            "app": (r.get("app") or {}).get("slug", ""),
            "suite": (r.get("check_suite") or {}).get("id"),
        }
        for page in pages
        for r in page.get("check_runs") or []
    ]


def failed_steps(job_id: int, repo: str | None = None) -> list[str]:
    """Names of the steps of Actions job *job_id* that did not succeed or skip."""
    job = _json(["gh", "api", _path(f"actions/jobs/{job_id}", repo)])
    return [s["name"] for s in job.get("steps") or [] if s.get("conclusion") not in ("success", "skipped")]


def required_checks(base: str, repo: str | None = None) -> list[str]:
    """Sorted names of the checks required on branch *base*, from its rules and its classic protection.

    An empty list means no requirement was found, not that none exists: a token that cannot read
    the protection looks the same."""
    rules = _json(["gh", "api", _path(f"rules/branches/{urllib.parse.quote(base, safe='')}", repo)])
    names = {
        c["context"]
        for rule in rules
        if rule.get("type") == "required_status_checks"
        for c in (rule.get("parameters") or {}).get("required_status_checks") or []
    }
    try:
        classic = _json(["gh", "api", _path(f"branches/{urllib.parse.quote(base, safe='')}/protection/required_status_checks", repo)])
    except RateLimitError:
        raise
    except GhError:  # no classic protection (404) or no permission to read it
        classic = {}
    names |= set(classic.get("contexts") or [])
    names |= {c["context"] for c in classic.get("checks") or []}
    return sorted(names)


def job_run_id(job_id: int, repo: str | None = None) -> int:
    """The workflow run that Actions job *job_id* belongs to."""
    return _json(["gh", "api", _path(f"actions/jobs/{job_id}", repo)])["run_id"]


def failed_log(run_id: int, job_id: int, repo: str | None = None) -> str:
    """The log of the failed steps of one job of one workflow run."""
    return _call(["gh", "run", "view", str(run_id), "--job", str(job_id), "--log-failed", *_repo_flag(repo)])


def run_jobs(run_id: int, repo: str | None = None) -> list[dict]:
    """``{id, conclusion}`` for every job of workflow run *run_id*."""
    pages = _documents(["gh", "api", "--paginate", _path(f"actions/runs/{run_id}/jobs?per_page=100", repo)])
    return [{"id": j["id"], "conclusion": j.get("conclusion")} for page in pages for j in page.get("jobs") or []]


def rerun_failed(run_id: int, repo: str | None = None) -> None:
    """Re-run every failed job of workflow run *run_id*."""
    _call(["gh", "run", "rerun", str(run_id), "--failed", *_repo_flag(repo)])


def rerun_job(job_id: int, repo: str | None = None) -> None:
    """Re-run the one Actions job *job_id* (and the jobs that need it)."""
    _call(["gh", "run", "rerun", "--job", str(job_id), *_repo_flag(repo)])


def suite_workflows(sha: str, repo: str | None = None) -> dict[int, int]:
    """``{check suite id: workflow id}`` for the Actions runs on *sha*."""
    path = _path(f"actions/runs?head_sha={sha}&per_page=100", repo)
    pages = _documents(["gh", "api", "--paginate", path])
    return {r["check_suite_id"]: r["workflow_id"] for page in pages for r in page.get("workflow_runs") or []}


def mark_ready(n: int, repo: str | None = None) -> None:
    _call(["gh", "pr", "ready", str(n), *_repo_flag(repo)])


def prs_for_head(branch: str, repo: str | None = None) -> list[dict]:
    """Every PR, in any state, whose head branch is named *branch*."""
    argv = ["gh", "pr", "list", "--head", branch, "--state", "all", "--limit", "100"]
    argv += ["--json", "number,state,headRefOid,baseRefName,mergedAt,isCrossRepository", *_repo_flag(repo)]
    return _json(argv)


def prs_for_commit(sha: str, repo: str | None = None) -> list[dict]:
    """Every PR, in any state, whose head commit is *sha*, whatever its branch is named.

    The search also finds PRs that merely contain *sha*; the head is compared here.
    """
    argv = ["gh", "pr", "list", "--search", f"{sha} is:pr", "--state", "all", "--limit", "100"]
    argv += ["--json", "number,state,headRefOid,baseRefName,mergedAt", *_repo_flag(repo)]
    return [p for p in _json(argv) if p["headRefOid"] == sha]


def _review_comment(raw: dict) -> dict:
    line = raw.get("line")
    return {
        **_comment(raw),
        "path": raw["path"],
        # A detached anchor has no current line; the original one still locates it.
        "line": raw.get("original_line") if line is None else line,
        "lineDetached": line is None and raw.get("subject_type") != "file",
        "inReplyTo": raw.get("in_reply_to_id"),
        "reviewId": raw.get("pull_request_review_id"),
    }


def review_comments(n: int, repo: str | None = None) -> list[dict]:
    """Inline (diff) comments, replies included."""
    pages = _documents(["gh", "api", "--paginate", _path(f"pulls/{n}/comments", repo)])
    return [_review_comment(raw) for page in pages for raw in page]


def reviews(n: int, repo: str | None = None) -> list[dict]:
    pages = _documents(["gh", "api", "--paginate", _path(f"pulls/{n}/reviews", repo)])
    return [
        {
            "id": r["id"],
            "login": (r.get("user") or {}).get("login", ""),
            "state": r["state"],
            "body": r.get("body") or "",
            "url": r["html_url"],
            # A pending review has not been submitted.
            "submittedAt": r.get("submitted_at"),
        }
        for page in pages
        for r in page
    ]


def reply_review_comment(n: int, comment_id: int, body: str, repo: str | None = None) -> dict:
    """Reply in an inline thread; *comment_id* must be the thread's first comment."""
    return _write_comment("POST", _path(f"pulls/{n}/comments/{comment_id}/replies", repo), body)


_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { isResolved isOutdated comments(first: 100) { nodes { databaseId } } }
      }
    }
  }
}
"""


def review_threads(n: int, repo: str | None = None) -> list[dict]:
    """Inline threads with their resolved/outdated state and comment ids (REST has neither)."""
    if repo:
        owner, name = repo.split("/", 1)
        where = ["-f", f"owner={owner}", "-f", f"name={name}"]
    else:
        # Only -F fills the {owner}/{repo} placeholders.
        where = ["-F", "owner={owner}", "-F", "name={repo}"]
    argv = ["gh", "api", "graphql", "--paginate", "-f", f"query={_THREADS_QUERY}", *where]
    pages = _documents([*argv, "-F", f"number={n}"])
    return [
        {
            "isResolved": t["isResolved"],
            "isOutdated": t["isOutdated"],
            "commentIds": [c["databaseId"] for c in t["comments"]["nodes"]],
        }
        for page in pages
        for t in page["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
    ]


def _repo(raw: dict) -> dict:
    return {
        "repo": raw["nameWithOwner"],
        "name": raw["name"],
        "isArchived": raw["isArchived"],
        "defaultBranch": (raw.get("defaultBranchRef") or {}).get("name", ""),
    }


def repos(owner: str) -> list[dict]:
    argv = ["gh", "repo", "list", owner, "--limit", "1000", "--json", _REPO_FIELDS]
    return [_repo(raw) for raw in _json(argv)]


def org_security(org: str) -> list[dict]:
    """Every repository of *org* from one listing, with its ``security_and_analysis`` block.

    The block is absent for a token without admin rights on a repository; that
    row carries ``None``. One paginated GET, no per-repository call.
    """
    argv = ["gh", "api", "--paginate", f"orgs/{org}/repos?type=all&per_page=100"]
    rows = []
    for page in _documents(argv):
        if not isinstance(page, list):
            raise GhError(argv, 0, "expected a list of repositories from gh")
        rows += page
    if not rows:
        raise GhError(argv, 0, f"no repositories listed for {org}")
    out = []
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get("full_name"), str):
            raise GhError(argv, 0, "a repository row has no full_name")
        out.append(
            {
                "repo": r["full_name"],
                "isArchived": bool(r.get("archived")),
                "private": bool(r.get("private")),
                "security": r.get("security_and_analysis"),
            }
        )
    return out


def repo_info(repo: str) -> dict:
    return _repo(_json(["gh", "repo", "view", repo, "--json", _REPO_FIELDS]))


def file_text(path: str, repo: str | None = None) -> str | None:
    """The file on the default branch, or None when there is none."""
    argv = ["gh", "api", _path(f"contents/{path}", repo)]
    try:
        data = _json(argv)
    except GhError as exc:
        if "HTTP 404" in exc.stderr:
            return None
        raise
    # A directory answers with a list.
    if not isinstance(data, dict):
        return None
    return base64.b64decode(data.get("content") or "").decode("utf-8", errors="replace")


def open_prs(repo: str | None = None) -> list[dict]:
    argv = ["gh", "pr", "list", "--state", "open", "--limit", "1000", "--json", _LIST_FIELDS]
    return [
        {
            "number": p["number"],
            "title": p["title"],
            "author": (p.get("author") or {}).get("login", ""),
            "isBot": bool((p.get("author") or {}).get("is_bot")),
            "isDraft": p["isDraft"],
            # Unknown counts as a fork, as in `pr`.
            "isFork": p.get("isCrossRepository") is not False,
            "headRef": p["headRefName"],
            "headSha": p["headRefOid"],
            "baseRef": p["baseRefName"],
            "labels": [label["name"] for label in p.get("labels") or []],
            "url": p["url"],
            "updatedAt": p["updatedAt"],
        }
        for p in _json([*argv, *_repo_flag(repo)])
    ]


def open_issues(repo: str | None = None) -> list[dict]:
    """Open issues and PRs; GitHub lists both here."""
    pages = _documents(["gh", "api", "--paginate", _path("issues?state=open&per_page=100", repo)])
    return [
        {
            "number": i["number"],
            "title": i["title"],
            "kind": "pr" if "pull_request" in i else "issue",
            "labels": [label["name"] for label in i.get("labels") or []],
        }
        for page in pages
        for i in page
    ]


def create_issue(repo: str, title: str, body_file: Path, labels: list[str]) -> str:
    """File an issue; returns what ``gh`` printed (the new issue URL)."""
    argv = ["gh", "issue", "create", "--repo", repo, "--title", title, "--body-file", str(body_file)]
    for name in labels:
        argv += ["--label", name]
    return _call(argv)


def edit_issue(repo: str, n: int, flag: str, url: str) -> None:
    """``gh issue edit`` with one link flag (``--parent``, ``--add-blocked-by``)."""
    _call(["gh", "issue", "edit", str(n), "--repo", repo, flag, url])


def label_names(repo: str) -> list[str]:
    return [row["name"] for row in _json(["gh", "label", "list", "--repo", repo, "--limit", "1000", "--json", "name"])]


def create_label(repo: str, name: str, color: str) -> None:
    _call(["gh", "label", "create", "--repo", repo, name, "--color", color])


def api_rows(path: str) -> list[dict]:
    """Every row of a paginated list endpoint."""
    return [row for page in _documents(["gh", "api", "--paginate", path]) for row in page]
