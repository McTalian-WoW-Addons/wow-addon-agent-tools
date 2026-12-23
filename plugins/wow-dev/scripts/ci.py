# /// script
# requires-python = ">=3.12"
# ///
"""Classify the red required checks of one PR, and re-run a flake once per head: ``classify``, ``rerun``.

``classify`` names each required job's verdict (green, pending, held, flake, real, unknown) from its
failed log; ``rerun`` re-runs only flaky jobs, once per head, claimed in a hidden comment.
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
_PASSED = ("success", "skipped", "neutral")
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
    try:
        log = _gh.failed_log(job["runId"], run["id"])
    except _gh.RateLimitError:
        raise
    except _gh.GhError as exc:
        return job | {"verdict": "unknown", "excerpt": f"the log could not be read: {exc.stderr.strip()}"[:300]}
    # A cancelled job is a flake only when its log shows a flake signature.
    return job | classify_log(log)


def classify(number: int) -> dict:
    info = _gh.pr(number)
    sha = info["headSha"]
    required = set(_gh.required_checks(info["baseRef"]))
    newest = review._newest_runs(sha)
    # No requirement found: say so, and read every check, so a red one is never called green.
    runs = {r["name"]: r for r in newest if not required or r["name"] in required}
    names = sorted(required or runs)
    absent = {"name": None, "verdict": "pending", "kind": None, "excerpt": "", "runId": None, "jobId": None}
    jobs = [_job(runs[n]) if n in runs else absent | {"name": n} for n in names]
    verdict = overall([j["verdict"] for j in jobs])
    if not required and verdict in ("green", "pending", "flake"):
        verdict = "unknown"
    return {"verdict": verdict, "headSha": sha, "required": sorted(required), "jobs": jobs}


def _claims(number: int, sha: str, me: str) -> list[dict]:
    """Own comments whose line 1 is the fix-ci marker for *sha*, earliest first."""
    return sorted(
        (c for c in _gh.issue_comments(number)
         if c["login"] == me and _markers.first_line_is(c["body"], MARKER)
         and (_markers.parse(c["body"], MARKER) or {}).get("sha") == sha),
        key=lambda c: c["id"],
    )


def _refused(why: str) -> tuple[dict, int]:
    return {"rerun": [], "notRerun": [], "skipped": why}, C.FAIL


def rerun(number: int) -> tuple[dict, int]:
    """Re-run the flaky jobs, once per head. Refused when the head already has a marker, when
    another session's claim is earlier, or when the verdict is not flake."""
    result = classify(number)
    sha = result["headSha"]
    me = _gh.whoami()
    if _claims(number, sha, me):
        return _refused("already-rerun-at-head")
    if result["verdict"] != "flake":
        return _refused(f"verdict-{result['verdict']}")
    flaky = [j for j in result["jobs"] if j["verdict"] == "flake"]
    # Claim first, then check this claim is the earliest: two sessions cannot both pass.
    names = ", ".join(j["name"] for j in flaky)
    mine = _gh.create_comment(number, f"{_markers.render(MARKER, sha=sha)}\nRe-running the flaky jobs once: {names}.\n")
    claims = _claims(number, sha, me)
    if not claims or claims[0]["id"] != mine["id"]:  # no claim visible yet counts as lost
        _drop(mine)
        return _refused("already-rerun-at-head" if claims else "claim-unconfirmed")
    done: list[int] = []
    skipped: list[int] = []
    try:
        by_run: dict[int, list[int]] = {}
        for j in flaky:
            by_run.setdefault(j["runId"], []).append(j["jobId"])
        for run_id, ids in by_run.items():
            failed = {j["id"] for j in _gh.run_jobs(run_id) if j["conclusion"] not in _PASSED}
            if failed <= set(ids):
                # Every failed job of the run is flaky: one call restarts them together.
                _gh.rerun_failed(run_id)
                done += ids
            else:
                # A job that is not flaky is also failed here: restart one flaky job only.
                _gh.rerun_job(ids[0])
                done.append(ids[0])
                skipped += ids[1:]
    except _gh.GhError:
        if not done:  # nothing was re-run: free the head. Once one job was, the marker stays.
            _drop(mine)
        raise
    return {"rerun": done, "notRerun": skipped, "skipped": None}, C.OK


def _drop(comment: dict) -> None:
    try:
        _gh.delete_comment(comment["id"])
    except _gh.GhError:
        pass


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
    if root is not None and not root.is_dir():
        C.die(f"--root {root} is not a directory")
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
