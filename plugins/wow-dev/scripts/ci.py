# /// script
# requires-python = ">=3.12"
# ///
"""Classify the red required checks of one PR, and re-run a flake once per head: ``classify``, ``rerun``.

``classify`` names each required job's verdict (green, pending, held, flake, real, unknown) from its
failed log; ``rerun`` re-runs the failed jobs of a flake, once per head, recorded in a hidden comment.
Exit codes: 0 ok, 1 fail (``rerun`` refused or a GitHub error), 2 usage.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import review

MARKER = "fix-ci"
EXCERPT_LINES = 40
_BEFORE = 10  # excerpt lines kept above the first match

# Checked first: a log with a real failure is real, whatever else it says.
REAL = (
    ("busted", r"^(?:.*\s)?(?:Failure|Error) → |\b[1-9]\d* failures? / |/ [1-9]\d* errors? /"),
    ("trunk", r"✖\s+\d+\s+(?:new\s+)?(?:\w+\s+)?issues?|\btrunk (?:check|fmt)\b.*\b(?:failed|error)"),
    ("toc", r"toc_check\b.*(?:error|fail|missing|mismatch)|\.toc\b.*(?:not found|missing|mismatch)"),
    ("i18n", r"i18n_check\b.*(?:error|fail|missing)|Locale files not organized|`--#region next` remains|missing (?:locale )?key|locale key.*(?:missing|unused)"),
    ("title", r"(?i:invalid pr title|no release type found|PR title implies .* but commits imply|pr title.*conventional)"),
    ("untracked", r"(?i:untracked files?)|^(?:.*\s)?\?\? \S"),
)
FLAKE = (
    ("runner", r"The runner has received a shutdown signal|lost communication with the server|The hosted runner .* lost"),
    ("dns", r"Could not resolve host"),
    ("download", r"(?i:(?:luarocks|registry|download).{0,80}(?:failed|unable to connect|timed out)|failed to download|error downloading)"),
    ("github-5xx", r"\bHTTP 5\d\d\b|\b50[0-4] (?:Bad Gateway|Service Unavailable|Gateway Time-?out|Internal Server Error)"),
)


def excerpt(log: str, match_line: int | None) -> str:
    """At most ``EXCERPT_LINES`` lines around line *match_line*, or the tail when there is none."""
    lines = log.splitlines()
    if match_line is None:
        return "\n".join(lines[-EXCERPT_LINES:])
    start = max(0, match_line - _BEFORE)
    return "\n".join(lines[start : start + EXCERPT_LINES])


def _first(table, log: str):
    lines = log.splitlines()
    for kind, pattern in table:
        rx = re.compile(pattern)
        for i, line in enumerate(lines):
            if rx.search(line):
                return kind, i
    return None


def classify_log(log: str) -> dict:
    """``{verdict, kind, excerpt}``: real, then flake, else unknown. Unknown is never a flake."""
    for verdict, table in (("real", REAL), ("flake", FLAKE)):
        hit = _first(table, log)
        if hit:
            return {"verdict": verdict, "kind": hit[0], "excerpt": excerpt(log, hit[1])}
    return {"verdict": "unknown", "kind": None, "excerpt": excerpt(log, None)}


def overall(verdicts: list[str]) -> str:
    """Any real, else any unknown, else any flake, else pending, else green. A held job counts as green."""
    for v in ("real", "unknown", "flake", "pending"):
        if v in verdicts:
            return v
    return "green"


def _job(run: dict) -> dict:
    job = {"name": run["name"], "verdict": "green", "kind": None, "excerpt": "", "runId": None, "jobId": run["id"]}
    if run["status"] != "completed":
        return job | {"verdict": "pending"}
    conclusion = run["conclusion"]
    if conclusion in review._OK_CONCLUSIONS:
        return job
    if review._held(run):
        return job | {"verdict": "held"}
    if run["app"] != "github-actions":
        # No Actions log to read: the check is named, not guessed.
        return job | {"verdict": "unknown", "excerpt": f"{run['app'] or 'a check'} reported {conclusion}; no Actions log"}
    job["runId"] = _gh.job_run_id(run["id"])
    if conclusion == "cancelled":
        return job | {"verdict": "flake", "kind": "cancelled"}
    return job | classify_log(_gh.failed_log(job["runId"], run["id"]))


def classify(number: int) -> dict:
    info = _gh.pr(number)
    sha = info["headSha"]
    required = set(_gh.required_checks(info["baseRef"]))
    runs = {r["name"]: r for r in review._newest_runs(sha) if r["name"] in required}
    jobs = [_job(runs[name]) if name in runs else {"name": name, "verdict": "pending", "kind": None, "excerpt": "", "runId": None, "jobId": None} for name in sorted(required)]
    return {"verdict": overall([j["verdict"] for j in jobs]), "headSha": sha, "jobs": jobs}


def rerun(number: int) -> tuple[dict, int]:
    """Re-run the failed jobs of a flake, once per head. Refused when the head already has the marker
    or the verdict is not flake."""
    result = classify(number)
    sha = result["headSha"]
    me = _gh.whoami()
    for c in _gh.issue_comments(number):
        if c["login"] == me and _markers.first_line_is(c["body"], MARKER) and (_markers.parse(c["body"], MARKER) or {}).get("sha") == sha:
            return {"rerun": [], "skipped": "already-rerun-at-head"}, C.FAIL
    if result["verdict"] != "flake":
        return {"rerun": [], "skipped": f"verdict-{result['verdict']}"}, C.FAIL
    runs = sorted({j["runId"] for j in result["jobs"] if j["verdict"] == "flake"})
    names = ", ".join(j["name"] for j in result["jobs"] if j["verdict"] == "flake")
    # The marker goes first: a rerun that lands without its marker could repeat.
    comment = _gh.create_comment(number, f"{_markers.render(MARKER, sha=sha)}\nRe-ran the failed jobs once for a flake: {names}.\n")
    try:
        for run_id in runs:
            _gh.rerun_failed(run_id)
    except _gh.GhError:
        try:
            _gh.delete_comment(comment["id"])
        except _gh.GhError:
            pass
        raise
    return {"rerun": runs, "skipped": None}, C.OK


def _text(obj: dict) -> None:
    if "jobs" in obj:
        print(f"{obj['verdict']} at {obj['headSha'][:7]}")
        for j in obj["jobs"]:
            print(f"  {j['name']}: {j['verdict']}" + (f" ({j['kind']})" if j["kind"] else ""))
    else:
        print(f"rerun {obj['rerun']}" + (f" skipped: {obj['skipped']}" if obj["skipped"] else ""))


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--pr", type=int, required=True)
    common.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    parser = argparse.ArgumentParser(prog="ci.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("classify", "rerun"):
        sub.add_parser(name, parents=[common])
    args = parser.parse_args(argv)
    root = getattr(args, "root", None)
    os.chdir(root.resolve() if root else C.repo_root(Path.cwd()))  # gh resolves the repository from here
    try:
        if args.command == "classify":
            result, code = classify(args.pr), C.OK
        else:
            result, code = rerun(args.pr)
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        return C.FAIL
    C.emit(result, getattr(args, "json", False), _text)
    return code


if __name__ == "__main__":
    sys.exit(main())
