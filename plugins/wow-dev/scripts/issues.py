# /// script
# requires-python = ">=3.12"
# ///
"""GitHub issues across repos: create, link parent and blockers natively, read a tracker tree.

Issues are addressed as ``owner/repo#number``; no git checkout is needed.
Every ``gh`` call goes through ``_gh`` so tests can replace it.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
from pr import _lint_title

_REPO = r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+"
REPO_RE = re.compile(rf"^{_REPO}$")
REF_RE = re.compile(rf"^({_REPO})#([1-9][0-9]*)$")
ISSUE_URL_RE = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/issues/([0-9]+)$")
API_REPO_RE = re.compile(r"/repos/([^/]+/[^/]+)$")

LABEL_COLORS: dict[str, str] = {
    "bug": "d73a4a",
    "documentation": "0075ca",
    "enhancement": "a2eeef",
    "optional": "cccccc",
    "tracker": "0052cc",
    "v2": "5319e7",
    "phase:0": "f9d0c4",
    "phase:1": "fef2c0",
    "phase:2": "c2e0c6",
    "phase:3": "bfdadc",
    "phase:4": "d4c5f9",
    "size:S": "ededed",
    "size:M": "c5def5",
    "size:L": "bfd4f2",
    "area:address": "d93f0b",
    "area:git": "7057ff",
    "area:hooks": "b60205",
    "area:issues": "5319e7",
    "area:orchestration": "006b75",
    "area:review": "0e8a16",
    "area:roster": "1d76db",
    "area:verify": "fbca04",
}
GREY = "ededed"


def _gh(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run ``gh <args>``. The only place this script talks to GitHub."""
    try:
        return C.run(["gh", *args], cwd=Path.cwd(), timeout=120)
    except FileNotFoundError:
        return subprocess.CompletedProcess(["gh", *args], 127, "", "gh not found on PATH")


def _error_text(proc: subprocess.CompletedProcess[str]) -> str:
    return proc.stderr.strip() or proc.stdout.strip() or f"gh exited {proc.returncode}"


def _gh_ok(args: list[str]) -> str:
    """Return stdout of a ``gh`` call that must succeed; die with FAIL otherwise."""
    proc = _gh(args)
    if proc.returncode != 0:
        C.die(f"gh {' '.join(args[:2])} failed: {_error_text(proc)}", C.FAIL)
    return proc.stdout


def _parse_repo(text: str) -> str:
    if not REPO_RE.match(text):
        C.die(f"not an owner/repo: {text}")
    return text


def _parse_ref(text: str) -> tuple[str, int]:
    m = REF_RE.match(text)
    if not m:
        C.die(f"not an owner/repo#number reference: {text}")
    return m.group(1), int(m.group(2))


def _url(ref: str) -> str:
    repo, number = _parse_ref(ref)
    return f"https://github.com/{repo}/issues/{number}"


def _link(repo: str, number: int, flag: str, ref: str) -> dict:
    proc = _gh(["issue", "edit", str(number), "--repo", repo, flag, _url(ref)])
    linked = proc.returncode == 0
    return {"ref": ref, "linked": linked, "error": None if linked else _error_text(proc)}


def _links_ok(result: dict) -> bool:
    links = list(result.get("blockedBy") or [])
    if result.get("parent"):
        links.append(result["parent"])
    return all(link["linked"] for link in links)


def _print_links(result: dict) -> None:
    rows = [("blocked-by", link) for link in result.get("blockedBy") or []]
    if result.get("parent"):
        rows.insert(0, ("parent", result["parent"]))
    for kind, link in rows:
        status = "linked" if link["linked"] else f"FAILED: {link['error']}"
        print(f"  {kind} {link['ref']}: {status}")


def _create_missing_labels(repo: str, labels: list[str]) -> None:
    out = _gh_ok(["label", "list", "--repo", repo, "--limit", "1000", "--json", "name"])
    have = {row["name"].lower() for row in json.loads(out or "[]")}
    for name in labels:
        if name.lower() in have:
            continue
        color = LABEL_COLORS.get(name, GREY)
        _gh_ok(["label", "create", "--repo", repo, name, "--color", color])
        have.add(name.lower())


def cmd_create(args) -> int:
    lint = _lint_title(args.title)
    if not lint["ok"]:
        C.die(f"bad title: {'; '.join(lint['errors'])}")
    repo = _parse_repo(args.repo)
    # Every reference is checked before anything is created.
    for ref in [*([args.parent] if args.parent else []), *args.blocked_by]:
        _parse_ref(ref)
    if not args.body_file.is_file():
        C.die(f"body file not found: {args.body_file}")

    if args.create_labels:
        _create_missing_labels(repo, args.label)

    cmd = ["issue", "create", "--repo", repo, "--title", args.title]
    cmd += ["--body-file", str(args.body_file.resolve())]
    for name in args.label:
        cmd += ["--label", name]
    out = _gh_ok(cmd)
    found = [m for line in out.splitlines() if (m := ISSUE_URL_RE.match(line.strip()))]
    if not found:
        C.die(f"gh issue create printed no issue URL: {out.strip()}", C.FAIL)
    url, number = found[-1].group(0), int(found[-1].group(2))

    result = {
        "url": url,
        "number": number,
        "repo": repo,
        "labels": list(args.label),
        "parent": _link(repo, number, "--parent", args.parent) if args.parent else None,
        "blockedBy": [_link(repo, number, "--add-blocked-by", ref) for ref in args.blocked_by],
    }

    def _text(obj: dict) -> None:
        print(f"created {obj['url']}")
        if obj["labels"]:
            print("  labels: " + ", ".join(obj["labels"]))
        _print_links(obj)

    C.emit(result, args.json, _text)
    return C.OK if _links_ok(result) else C.FAIL


def cmd_link(args) -> int:
    repo, number = _parse_ref(args.issue)
    result: dict = {"issue": args.issue}
    if args.parent:
        result["parent"] = _link(repo, number, "--parent", args.parent)
    else:
        result["blockedBy"] = [_link(repo, number, "--add-blocked-by", args.blocked_by)]

    def _text(obj: dict) -> None:
        print(obj["issue"])
        _print_links(obj)

    C.emit(result, args.json, _text)
    return C.OK if _links_ok(result) else C.FAIL


def _api_list(path: str) -> list[dict]:
    out = _gh_ok(["api", "--paginate", "--slurp", f"{path}?per_page=100"])
    return [row for page in json.loads(out or "[]") for row in page]


def _row_ref(row: dict) -> str:
    m = API_REPO_RE.search(row["repository_url"])
    if not m:
        C.die(f"unexpected repository_url: {row['repository_url']}", C.FAIL)
    return f"{m.group(1)}#{row['number']}"


def cmd_tree(args) -> int:
    repo, number = _parse_ref(args.issue)
    subs = []
    for row in _api_list(f"repos/{repo}/issues/{number}/sub_issues"):
        ref = _row_ref(row)
        sub_repo, sub_number = _parse_ref(ref)
        blockers = _api_list(f"repos/{sub_repo}/issues/{sub_number}/dependencies/blocked_by")
        subs.append(
            {
                "ref": ref,
                "state": row["state"],
                "title": row["title"],
                "blockedBy": [_row_ref(b) for b in blockers],
            }
        )
    result = {"issue": args.issue, "subIssues": subs}

    def _text(obj: dict) -> None:
        print(f"{obj['issue']}: {len(obj['subIssues'])} sub-issues")
        for sub in obj["subIssues"]:
            blocked = f" (blocked by {', '.join(sub['blockedBy'])})" if sub["blockedBy"] else ""
            print(f"  {sub['ref']} [{sub['state']}] {sub['title']}{blocked}")

    C.emit(result, args.json, _text)
    return C.OK


def _common_parser() -> argparse.ArgumentParser:
    # SUPPRESS keeps a subparser's default from erasing a flag given before the subcommand.
    p = argparse.ArgumentParser(add_help=False)
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    fmt.add_argument("--text", action="store_true", default=argparse.SUPPRESS)
    return p


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="issues.py",
        description="Create GitHub issues and link parents and blockers across repos.",
        parents=[_common_parser()],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_cr = sub.add_parser("create", parents=[_common_parser()])
    p_cr.add_argument("--repo", required=True, metavar="O/R")
    p_cr.add_argument("--title", required=True)
    p_cr.add_argument("--body-file", required=True, type=Path)
    p_cr.add_argument("--label", action="append", default=[], metavar="L")
    p_cr.add_argument("--create-labels", action="store_true")
    p_cr.add_argument("--parent", metavar="O/R#N")
    p_cr.add_argument("--blocked-by", action="append", default=[], metavar="O/R#N")

    p_ln = sub.add_parser("link", parents=[_common_parser()])
    p_ln.add_argument("--issue", required=True, metavar="O/R#N")
    target = p_ln.add_mutually_exclusive_group(required=True)
    target.add_argument("--parent", metavar="O/R#M")
    target.add_argument("--blocked-by", metavar="O/R#M")

    p_tr = sub.add_parser("tree", parents=[_common_parser()])
    p_tr.add_argument("--issue", required=True, metavar="O/R#N")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.json = getattr(args, "json", False)
    handlers = {"create": cmd_create, "link": cmd_link, "tree": cmd_tree}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
