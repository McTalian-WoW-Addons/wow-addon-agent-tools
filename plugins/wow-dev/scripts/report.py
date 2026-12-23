# /// script
# requires-python = ">=3.12"
# ///
"""One review round: scope it, run its mechanical checks, render its report.

State is JSON files in ``--work`` (a temp dir outside the tree):
``scope`` writes ``scope.json`` (and ``plan.json`` when nothing changed),
``mechanical`` writes ``mechanical.json``, and ``render`` reads those plus
``fanout-<n>.json``, ``plan.json``, an optional ``orchestrator.json`` and the
CI results on the head, and writes ``report.md`` and ``verdict.json``. Nothing here writes to the PR or
changes the checkout (``scope`` fetches the base branch).
Exit codes: 0 ok, 1 fail (head not checked out, a failed probe, gh error),
2 usage (a missing or invalid input file).
"""

import argparse
import contextlib
import copy
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import comments
import pr as pr_script
import review
import verify

SCRIPTS = Path(__file__).resolve().parent
CHECK_NAMES = ("test", "i18n", "toc", "untracked", "trunk")
SYMBOLS = {"must": "⛔", "should": "⚠️", "info": "ℹ️"}
_SEVERITIES = {symbol: name for name, symbol in SYMBOLS.items()}
FANOUT_KEYS = (
    "findings", "refuted", "outOfRange", "claims", "reviewersSkipped", "unadjudicated", "unchecked",
)  # fmt: skip
CLAIM_VERDICTS = ("proven", "unproven", "false")
# The string fields each row of a fan-out result must have.
ROW_FIELDS = {
    "findings": ("reviewer", "severity", "problem", "fix"),
    "refuted": ("reviewer", "severity", "problem"),
    "outOfRange": ("reviewer", "severity", "problem", "fix"),
    "claims": ("claim", "probe", "result", "verdict"),
    "reviewersSkipped": ("name", "why"),
    "unadjudicated": ("reviewer", "problem"),
    "unchecked": ("reviewer", "note"),
}
NOT_RUN = "NOT RUN — fork PR"
EXIT_127 = f"{C.CHECK_NOT_RUN} — exit 127"
# What the verdict names when the checks of a fork PR were not run.
FORK_CHECKS = "checks (fork PR)"
CLAIMS_REVIEWER = "claim-evidence-reviewer"
CORRECTNESS_REVIEWER = "code-correctness-reviewer"
# Starts the Unchecked line that is worked out again each round.
CORRECTNESS = "correctness"
DID_NOT_REVIEW = "code-correctness-reviewer — did not review: "
# Everything else a PR changes is named when no reviewer reads its logic.
DOC_SUFFIXES = (".adoc", ".markdown", ".md", ".rst")
DOC_NAMES = ("CHANGELOG", "LICENSE", "NOTICE")
# Keeps one line from pushing the report past GitHub's comment limit.
_NAMES_CAP = 5000
# The most the list of unreviewed paths may add to a report.
_UNREVIEWED_CAP = 8000
FALSE_CLAIM = "false claim: "
ORCHESTRATOR_KEYS = ("resolved", "findings", "notes")
_RANK = ("info", "should", "must")
_SPAN_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@", re.M)
MECHANICAL = "mechanical"
ORCHESTRATOR = "orchestrator"
PLUGIN_DIR = SCRIPTS.parent
PRIVATE = "[private path]"
WITHHELD = "withheld: it cites a private source"
# A probe of one of these, with or without a path to it.
_PRIVATE_PROBE_RE = re.compile(
    # Not a source file named after one, such as Transcript.lua.
    r"transcript(?!s?\.(?:lua|py|js|ts|xml|md)\b)|\.jsonl\b|\bsettings(?:\.local)?\.json\b|\.claude\.json\b"
    r"|\b(?:user|owner|claude(?: code)?)(?:['’]s)?[ -]settings\b|\bsettings files?\b"
    r"|\brun records?\b|(?<![\w-])credentials|\bcredential files?\b",
    re.I,
)
# A home directory, however it is written, with whatever path follows it.
_PRIVATE_RE = re.compile(
    r"""(?:(?<![\w.~-])~(?:[A-Za-z_][\w.-]*)?[\\/]
        # A tilde on its own; "~ 5 s", Lua's "~=" and bash's " =~ " are not one.
        |(?<!\s=)(?<![^\s"'`=(])~(?![^\s"'`;|&)])(?!\s*\d)
        # Two levels up, or one up into a hidden file.
        |(?<![\w.-])\.\./(?=\.\.(?![\w.-])|\.\w)
        |(?:(?<![\w.-])|(?<=\ -\w))(?:/var)?/home/(?=[\w.-])
        |(?<![\w.-])(?:/mnt)?/[a-z]/Users/(?=[\w.-])
        |(?<![\w.-])/Users/(?=[\w.-])
        |(?<![\w.-])/root(?![\w.-])
        |\$\{?HOME\b\}?
        |%(?:USERPROFILE|APPDATA|LOCALAPPDATA|HOMEPATH)%
        |\$env:(?:USERPROFILE|APPDATA|LOCALAPPDATA|HOMEPATH)\b
        |\b[A-Za-z]:[\\/]+Users[\\/]+)
        [^\s`"'|<>()\[\]{},;]*""",
    re.X,
)
# The free text of a row: all of it goes when any of it cites a private path.
_FREE_TEXT = ("probe", "result", "problem", "why", "fix", "note", "wording")
# The only fields ever rewritten. The others (verdict, severity, IDs, names)
# decide something and stay as written.
_CELLS = (*_FREE_TEXT, "claim", "file", "where")


def _load(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        C.die(f"cannot read {path}: {exc}", C.USAGE)


def _sorted_union(a: list, b: list) -> list:
    return list(dict.fromkeys([*a, *b]))


# --------------------------------------------------------------------------
# private paths
# --------------------------------------------------------------------------


def _source_root(home: str) -> str | None:
    """The wow-ui-source checkout, or None for a setting that cannot be one: not
    absolute, or "/", a home directory or above one, which would rewrite or
    expose far more than a checkout."""
    # An empty setting means wow_api.py's default.
    raw = os.environ.get("WOW_UI_SOURCE") or f"{home}/code/wow-ui-source"
    root = os.path.normpath(os.path.expanduser(raw))
    if not os.path.isabs(root) or not root.strip("/") or f"{home}/".startswith(f"{root}/"):
        return None
    return root


def _relative(text: str, tree: str) -> str:
    """*text* with the reviewed tree, the plugin and the API source checkout, which
    may all sit under a home directory, written without it. A path that climbs
    out keeps it."""
    home = str(Path.home())
    roots = ((tree, ""), (str(PLUGIN_DIR), "${CLAUDE_PLUGIN_ROOT}"), (_source_root(home), "wow-ui-source"))
    for root, name in roots:
        if root is None:
            continue
        forms = [root]
        if root.startswith(f"{home}/"):
            forms += [short + root[len(home) :] for short in ("~", "$HOME", "${HOME}")]
        for form in forms:
            # Not followed by a ".." segment anywhere in the same path.
            inside = re.escape(form) + r"""(?![^\s"'`]*/\.\.(?![\w.-]))"""
            if not name:
                text = re.sub(inside + "/", "", text)
            text = re.sub(inside + r"(?!\.?[\w-])", lambda _: name or ".", text)
    return text


def _map_text(value: object, fn) -> object:
    """*value* with *fn* applied to every string in it."""
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [_map_text(v, fn) for v in value]
    if isinstance(value, dict):
        return {k: _map_text(v, fn) for k, v in value.items()}
    return value


def _clean(value: object, tree: str) -> object:
    """*value* with every private path in it replaced."""
    return _map_text(value, lambda s: _PRIVATE_RE.sub(PRIVATE, _relative(s, tree)))


def _cites_private(value: object, tree: str) -> bool:
    return _clean(value, tree) != _map_text(value, lambda s: _relative(s, tree))


def _withheld(text: str, tree: str, where: str = "") -> str:
    """The placeholder for *text*, tagged so that two different ones never read as
    the same finding, in this round or a later one. *where* is the original file,
    which differs between findings that word a problem alike."""
    flat = " ".join(_relative(text, tree).lower().split()).rstrip(".!?;:,")
    if where:
        flat += "\0" + _relative(where, tree)
    return f"{WITHHELD} (#{hashlib.sha256(flat.encode()).hexdigest()[:6]})"


def _redact_line(line: str, tree: str) -> str:
    """A ``reviewer — note`` line of the Unchecked list."""
    reviewer, sep, note = line.partition(" — ")
    if not sep:
        reviewer, note = "", line
    note = _withheld(note, tree) if _cites_private(note, tree) else _clean(note, tree)
    return f"{reviewer}{sep}{note}"


def _redact_row(row: dict, tree: str) -> dict:
    """A report row that cites a private path, or a claim probed in a private
    source, says nothing it learned there: its free text is withheld, and a
    proven claim is unproven. Only the probe is searched for a source, so a row
    may still name what the owner has to check."""
    cells = {k: row[k] for k in _CELLS if k in row}
    # A finding's reasoning is never shown, so it withholds nothing.
    if "severity" in row:
        cells.pop("why", None)
    # These fixed reasons make a round incomplete.
    if cells.get("why") in review._DID_NOT_RUN:
        del cells["why"]
    if "refuter" in row:
        cells["refuter"] = {"why": row["refuter"]["why"]}
    out = row | _clean(cells, tree)
    if not (_cites_private(cells, tree) or _PRIVATE_PROBE_RE.search(row.get("probe", ""))):
        return out
    out.update({k: WITHHELD for k in _FREE_TEXT if k in cells})
    # What tells two rows apart.
    for key in ("problem", "note"):
        if key in cells:
            out[key] = _withheld(row[key], tree, str(row.get("file") or ""))
    # A withheld proof proves nothing; a false claim must keep gating.
    if out.get("verdict") == "proven":
        out["verdict"] = "unproven"
    if "refuter" in out:
        out["refuter"] = {"why": WITHHELD}
    return out


def _distinct(value: object, tree: str) -> object:
    """*value* cleaned like ``_clean``, each string that held a private path tagged
    with a hash of the original: a plan step or assertion is keyed by its text, so
    two that differ only in that path must not read alike."""

    def one(text: str) -> str:
        kept = _relative(text, tree)
        cleaned = _PRIVATE_RE.sub(PRIVATE, kept)
        if cleaned == kept:
            return cleaned
        return f"{cleaned} (#{hashlib.sha256(kept.encode()).hexdigest()[:6]})"

    return _map_text(value, one)


def _clean_plan(plan: dict, tree: str) -> dict:
    """*plan* with private paths replaced in its prose. Names, kinds, tags and
    cases are read back and compared, so they stay as written."""
    out = copy.deepcopy(plan)

    def clean(obj: dict, *keys: str, clean_with=_clean) -> None:
        for key in keys:
            if obj.get(key):
                obj[key] = clean_with(obj[key], tree)

    clean(out, "reason")
    for scenario in out.get("scenarios", []):
        clean(scenario, "title", "reason")
        clean(scenario, "steps", clean_with=_distinct)
        if scenario.get("suggestedStep"):
            clean(scenario["suggestedStep"], "name")
            clean(scenario["suggestedStep"], "assertions", clean_with=_distinct)
    for flavor in out.get("flavors", []):
        clean(flavor, "why")
    return out


# --------------------------------------------------------------------------
# scope
# --------------------------------------------------------------------------


def _commits(root: Path, merge_base: str) -> list[str]:
    log = review._git(root, "log", "-z", "--format=%h %s%n%b", f"{merge_base}..HEAD")
    return [entry.strip() for entry in log.split("\0") if entry.strip()]


def _workflow_args(root: Path, info: dict, fork: bool, ranges: dict, selected: list[dict], work: Path) -> dict:
    incremental = ranges["incrementalRange"]
    args = {
        "tree": str(root),
        "base": info["baseRef"],
        "pr": info["number"],
        "fork": fork,
        "probe": str(Path(__file__).resolve().parent / "probe.py"),
        "home": str(Path(__file__).resolve().parent / "review.py"),
        "work": str(work),
        "reviewedSha": info["headSha"],
        "mergeBaseRange": ranges["mergeBaseRange"],
        "incrementalRange": incremental,
        "files": ranges["files"],
        "hunks": review.hunks(root, incremental or ranges["mergeBaseRange"]),
        "reviewers": [{"name": r["name"], "surface": r["surface"]} for r in selected],
        "prTitle": info["title"],
        "prBody": info["body"],
        "commits": _commits(root, ranges["mergeBaseSha"]),
        "ships": _script_json(root, "pr.py", "ships", "--root", str(root), "--json")["ships"],
    }
    if incremental:
        args["mergeBaseHunks"] = review.hunks(root, ranges["mergeBaseRange"])
    return args


def scope(root: Path, number: int, work: Path, rescope: bool) -> dict:
    """What this round reviews. ``rescope`` adds a pass over commits pushed
    while the round was running, and measures the new head again."""
    info = review.intake(number)
    sha = info["headSha"]
    if info["isFork"] and not C.is_fork_tree(root):
        C.die(f"PR #{number} is from a fork: check it out with `review.py checkout` and run in its tree", C.FAIL)
    if review._git(root, "rev-parse", "HEAD").strip() != sha:
        C.die(f"HEAD is not the PR head {sha}: check the PR out first", C.FAIL)
    review._git(root, "fetch", "--quiet", "origin", info["baseRef"])
    base = f"origin/{info['baseRef']}"
    zero = False
    profile = C.load_profile(root)
    # A repo with no addon and no flavors has nothing to check in game.
    in_game = bool(profile["addonDir"] or profile["flavors"])
    if rescope:
        out = _load(work / "scope.json")
        if out["sha"] == sha:
            C.die("--rescope: the head has not moved", C.FAIL)
        ranges = review.ranges(root, base, out["sha"])
        unchanged = ranges["incrementalSkipped"] == "no-change"
    else:
        found = review.prior(number)
        last, context = found["ownLastReport"], found["priorContext"]
        since = last["reviewedSha"] if found["mode"] == "incremental-eligible" else None
        ranges = review.ranges(root, base, since)
        if ranges["incrementalSkipped"] == "no-change":
            plan, _ = verify.extract(number)
            if plan is None and in_game:
                since, ranges = None, review.ranges(root, base)
            else:
                zero = True
                if plan is not None:
                    C.write_json(work / "plan.json", plan | {"sha": sha})
        unchanged = zero
        incremental = zero or ranges["incrementalRange"] is not None
        issue = _gh.issue_comments(number)
        # The next round reads dismissals from here, so one posted after this read
        # but before the report is not lost.
        seen = max((c["createdAt"] for c in issue), default="-")
        out = {
            "pr": number,
            "base": info["baseRef"],
            "mode": "incremental" if incremental else "full",
            "since": since if incremental else None,
            "zeroAgent": zero,
            "seen": seen,
            "passes": 0,
            "passShas": [],
            # Reviewers that read the whole PR this round.
            "covered": [],
            "prior": None
            if last is None
            else {
                "url": last["url"],
                "reviewedSha": last["reviewedSha"],
                "findings": context["findings"],
                "dismissed": context["dismissed"],
                "merges": context.get("merges") or {},
                "dismissals": comments.dismissals(found["me"], issue, context["postedAt"]),
                "unchecked": context["unchecked"],
                "unreviewedFiles": context.get("unreviewedFiles"),
                "lastId": last["lastId"],
            },
            "skipped": None,
        }
    out["files"] = ranges["files"]
    out["inGame"] = in_game
    # Files changed since the last review; None for a full round.
    if not rescope:
        out["sinceFiles"] = ranges["incrementalFiles"] if incremental else None
    elif out.get("sinceFiles") is not None:
        out["sinceFiles"] = _sorted_union(out["sinceFiles"], ranges["incrementalFiles"])
    # Once a fork, a fork for the whole round.
    out["fork"] = out.get("fork", False) or info["isFork"] or C.is_fork_tree(root)
    out.update(sha=sha, ownPr=info["ownPr"], isDraft=info["isDraft"], workflowArgs=None)
    if not unchanged:
        rows = review.parse_reviewers(review.ROSTER_PATH.read_text(encoding="utf-8"))
        chosen = review.select(
            rows,
            profile,
            ranges["files"],
            ranges["incrementalFiles"] if ranges["incrementalRange"] else None,
        )
        out["workflowArgs"] = _workflow_args(root, info, out["fork"], ranges, chosen["reviewers"], work)
        out["passes"] += 1
        out["passShas"].append(sha)
        whole = [r["name"] for r in chosen["reviewers"] if r["surface"] == "merge-base"]
        out["covered"] = _sorted_union(out["covered"], whole)
        out["fanoutResult"] = str(work / f"fanout-{out['passes']}.json")
        out["zeroAgent"] = False
        # Skipped means skipped in every pass of the round.
        if out["skipped"] is None:
            out["skipped"] = chosen["skipped"]
        else:
            ran = {r["name"] for r in chosen["reviewers"]}
            out["skipped"] = [r for r in out["skipped"] if r["name"] not in ran]
    elif out["zeroAgent"] and rescope and in_game:
        C.write_json(work / "plan.json", _load(work / "plan.json") | {"sha": sha})
    out["skipped"] = out["skipped"] or []
    out["proposer"] = {
        "tree": str(root),
        "base": base,
        "title": info["title"],
        "body": info["body"],
        "flavors": profile["flavors"],
        "verify": profile["verify"],
    }
    if out["fork"]:
        out["proposer"]["execution"] = "forbidden"
    C.write_json(work / "scope.json", out)
    if rescope:
        mechanical(root, number, work)
    return out


# --------------------------------------------------------------------------
# mechanical
# --------------------------------------------------------------------------


def _script_json(root: Path, name: str, *args: str) -> dict:
    proc = C.run([sys.executable, str(SCRIPTS / name), *args], cwd=root, timeout=1800)
    # checks.py says this in prose when a repo has none.
    if name == "checks.py" and proc.stdout.startswith("No checks detected"):
        return {"checks": []}
    try:
        return json.loads(proc.stdout)
    except ValueError:
        C.die(f"{name} {' '.join(args)} gave no result: {proc.stderr.strip()}", C.FAIL)


def merge_row(root: Path, mergeable: str, base: str) -> dict:
    """``{status,paths}``; GitHub's answer, with a local probe unless it says yes."""
    if mergeable == "MERGEABLE":
        return {"status": "PASS", "paths": []}
    proc = C.run(
        ["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", f"origin/{base}", "HEAD"],
        cwd=root,
    )
    lines = proc.stdout.splitlines()
    conflict = proc.returncode == 1 and bool(lines) and re.fullmatch(r"[0-9a-f]{40,64}", lines[0])
    paths = [p for p in lines[1:] if p] if conflict else []
    if mergeable == "CONFLICTING" or conflict:
        return {"status": "FAIL", "paths": paths}
    if proc.returncode == 0:
        return {"status": "UNKNOWN — merge-tree clean", "paths": []}
    return {"status": "UNKNOWN — unresolved", "paths": []}


def mechanical(root: Path, number: int, work: Path) -> dict:
    scope_ = _load(work / "scope.json")
    base, sha = scope_["base"], review._git(root, "rev-parse", "HEAD").strip()
    if sha != scope_["sha"]:
        C.die(f"HEAD is not the round's commit {scope_['sha']}: check it out first", C.FAIL)
    info = review.intake(number)
    flags = ["--root", str(root), "--json"]
    fork = info["isFork"] or scope_.get("fork") is not False or C.is_fork_tree(root)
    if fork:
        # The branch writes these: only listed, never run.
        listed = C.load_profile(root)["checks"]
        checks = {"checks": [{"name": c["name"], "cmd": c["cmd"], "status": NOT_RUN} for c in listed]}
    else:
        checks = _script_json(root, "checks.py", *flags, "--keep-going", "--no-record", "--capped")
    commits = _script_json(root, "pr.py", "lint-commits", *flags, f"origin/{base}..HEAD")
    result = {
        "sha": sha,
        "fork": fork,
        "checks": [
            {"name": c["name"], "cmd": c["cmd"], "status": c["status"]} for c in checks["checks"]
        ],
        "title": _script_json(root, "pr.py", "lint-title", *flags, "--", info["title"]),
        "ships": _script_json(root, "pr.py", "ships", *flags)["ships"],
        "body": pr_script.lint_body(info["body"]),
        "commits": {k: commits[k] for k in ("rebaseValid", "releaseType")}
        | {
            "flagged": [
                {"sha": c["sha"], "subject": c["subject"], "mismatch": c["mismatch"]}
                for c in commits["commits"]
                if c["mismatch"]
            ]
        },
        "methods": _script_json(root, "pr.py", "merge-methods", *flags, "--base", base),
        "labels": _script_json(root, "pr.py", "labels", *flags, str(number)),
        "merge": merge_row(root, info["mergeable"], base),
        "behind": int(review._git(root, "rev-list", "--count", f"HEAD..origin/{base}")),
        "env": review.env_info(root),
        "limit": checks.get("limit"),
    }
    C.write_json(work / "mechanical.json", result)
    return result


# --------------------------------------------------------------------------
# render
# --------------------------------------------------------------------------


def _finding(reviewer: str, severity: str, where: str, problem: str, fix: str) -> dict:
    cell = verify._cell
    return {
        "reviewer": cell(reviewer),
        "severity": severity,
        "where": cell(where),
        "problem": cell(problem),
        "fix": cell(fix),
    }


def _where(f: dict) -> str:
    line = f.get("line")
    return f"{f.get('file') or '-'}:{line}" if line else str(f.get("file") or "-")


def _commit_type_findings(mech: dict) -> list[dict]:
    """Per-commit type findings by the merge methods that are possible: none
    when only squash is, info beside rebase or a merge commit or when unknown."""
    mode = pr_script.commit_type_severity(mech.get("methods") or {})
    if mode == "none":
        return []
    out = []
    for c in (mech.get("commits") or {}).get("flagged", []):
        blocking = bool(pr_script._BLOCKING_MISMATCH & set(c["mismatch"]))
        severity = "info" if mode == "info" else "must" if blocking else "should"
        note = " — only matters if you rebase-merge" if mode == "info" else ""
        out.append(
            _finding(
                MECHANICAL,
                severity,
                c["sha"][:7],
                f"commit type: {', '.join(c['mismatch'])}{note}",
                "retype or squash the commit, or squash-merge",
            )
        )
    return out


def _mechanical_findings(mech: dict, base: str) -> list[dict]:
    out = [
        _finding(MECHANICAL, "must", "-", f"the {c['name']} check fails", f"make `{c['cmd']}` pass")
        for c in mech["checks"]
        if c["status"] not in ("PASS", NOT_RUN, C.CHECK_NOT_RUN)
    ]
    out += [
        _finding(MECHANICAL, "must", "-", f"the CI check {c['name']} fails", "make it pass on the PR head")
        for c in mech["ci"]
        if c["status"] == "FAIL"
    ]
    if not mech["title"]["ok"]:
        errors = "; ".join(mech["title"]["errors"])
        out.append(_finding(MECHANICAL, "must", "-", f"the PR title fails lint: {errors}", "retitle the PR"))
    body = mech.get("body") or {"errors": []}
    if body["errors"]:
        # Only a body that ships is junk in git log.
        severity = "should" if mech.get("ships") == "pr-body" else "info"
        out.append(
            _finding(
                MECHANICAL,
                severity,
                "-",
                f"the PR body has template leftovers: {'; '.join(body['errors'])}",
                "delete the placeholder text and comments from the body",
            )
        )
    out += _commit_type_findings(mech)
    merge = mech["merge"]
    if merge["status"] == "FAIL":
        out += [
            _finding(MECHANICAL, "must", path, f"conflicts with {base}", f"merge {base} and resolve the conflict")
            for path in merge["paths"] or ["-"]
        ]
    elif merge["status"].endswith("unresolved"):
        out.append(
            _finding(MECHANICAL, "must", "-", f"mergeability against {base} is unresolved", "re-run the review")
        )
    return out


def _carried(prior: dict | None) -> list[dict]:
    """Findings of the last report; mechanical ones are measured again."""
    out = []
    for row in (prior or {}).get("findings", []):
        if row.get("reviewer") == MECHANICAL:
            continue
        carried = _finding(
            row.get("reviewer", ORCHESTRATOR),
            # An unreadable severity must not become a harmless one.
            _SEVERITIES.get(row.get("sev", ""), "must"),
            row.get("where", "-"),
            row.get("problem", ""),
            row.get("fix", ""),
        )
        # The one place a ``<`` survives is the join of a merged row's locations.
        if carried["reviewer"].startswith(MERGED):
            carried["where"] = SEP.join(verify._cell(p) for p in str(row.get("where", "-")).split(SEP))
        out.append(carried | {"id": row.get("id", "")})
    return out


def _check_row(path: Path, key: str, row: object) -> None:
    ok = isinstance(row, dict) and all(isinstance(row.get(f), str) for f in ROW_FIELDS[key])
    if ok and "severity" in ROW_FIELDS[key]:
        ok = row["severity"] in SYMBOLS
    if ok and key == "refuted":
        ok = isinstance(row.get("refuter"), dict) and isinstance(row["refuter"].get("why"), str)
    if not ok:
        C.die(f"{path}: a {key} row needs {', '.join(ROW_FIELDS[key])}", C.USAGE)
    if key == "claims" and row["verdict"] not in CLAIM_VERDICTS:
        C.die(f"{path}: a claim verdict is one of {', '.join(CLAIM_VERDICTS)}", C.USAGE)


def read_fanouts(work: Path, passes: int, tree: str) -> tuple[dict, list[dict]]:
    """Every pass's result joined, and each on its own, private paths redacted."""
    joined: dict = {key: [] for key in FANOUT_KEYS}
    results = []
    for n in range(1, passes + 1):
        path = work / f"fanout-{n}.json"
        data = _load(path)
        if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in FANOUT_KEYS):
            C.die(f"{path} is not a whole fan-out result; it needs the lists {', '.join(FANOUT_KEYS)}", C.USAGE)
        for key in FANOUT_KEYS:
            for row in data[key]:
                _check_row(path, key, row)
        # Absent in a result from before the merge pass.
        if not isinstance(data.get("merge", {}), dict) or not isinstance(data.get("merge", {}).get("status", ""), str):
            C.die(f"{path}: merge needs a status string", C.USAGE)
        for key in FANOUT_KEYS:
            data[key] = [_redact_row(row, tree) for row in data[key]]
            joined[key] += data[key]
        results.append(data)
    return joined, results


def read_orchestrator(work: Path, tree: str) -> dict:
    path = work / "orchestrator.json"
    data = _load(path) if path.exists() else {}
    if not isinstance(data, dict) or set(data) - set(ORCHESTRATOR_KEYS):
        C.die(f"{path} must hold an object with no key but {', '.join(ORCHESTRATOR_KEYS)}", C.USAGE)
    resolved, findings, notes = data.get("resolved", {}), data.get("findings", []), data.get("notes", [])
    if not isinstance(resolved, dict) or not all(isinstance(v, str) and v.strip() for v in resolved.values()):
        C.die(f"{path}: resolved maps a finding id to why it is resolved", C.USAGE)
    if not isinstance(findings, list) or not all(
        isinstance(f, dict)
        and f.get("severity") in SYMBOLS
        and all(isinstance(f.get(k), str) and f[k] for k in ("problem", "fix"))
        for f in findings
    ):
        C.die(f"{path}: findings need severity must, should or info, a problem and a fix", C.USAGE)
    if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
        C.die(f"{path}: notes is a list of strings", C.USAGE)
    notes = [WITHHELD if _cites_private(n, tree) else _clean(n, tree) for n in notes]
    # A reason the report cannot show clears nothing.
    notes += [
        f"{k} not resolved, its reason cites a private path: give another and render again"
        for k, v in resolved.items()
        if _cites_private(v, tree)
    ]
    return {
        "resolved": {k: _clean(v, tree) for k, v in resolved.items() if not _cites_private(v, tree)},
        "findings": [_redact_row(f, tree) for f in findings],
        "notes": notes,
    }


def _number(finding_id: str) -> int:
    match = re.fullmatch(r"F(\d+)", finding_id)
    return int(match.group(1)) if match else 0


def moved_where(tree: str, old: str, new: str, where: str) -> str:
    """*where* (``path:line`` at *old*) as numbered at *new*. A line the commits
    rewrote, or a diff git cannot make, leaves it as it was."""
    path, _, number = where.rpartition(":")
    if old == new or not path or not number.isdecimal():
        return where
    proc = C.run(
        ["git", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-textconv", old, new, "--", path],
        cwd=Path(tree),
    )
    if proc.returncode != 0:
        return where
    line, offset = int(number), 0
    for start, removed, added in _SPAN_RE.findall(proc.stdout):
        start, removed, added = int(start), int(removed or 1), int(added or 1)
        # An insertion follows its start line; a change begins on it.
        end = start + removed - 1 if removed else start
        if line > end:
            offset += added - removed
        elif removed and line >= start:
            return where
    return f"{path}:{line + offset}"


MERGED = "merged#"


def _is_merged(f: dict) -> bool:
    """Whether the row is a merge. Only this code writes a reviewer cell that starts so:
    a reviewer is a registered name, and no file name or problem text reaches that cell."""
    return f["reviewer"].startswith(MERGED)


def _member(m: dict) -> str:
    file = re.sub(r":\d+$", "", m["where"])
    return "\0".join((m["reviewer"], file, " ".join(m["problem"].lower().split()).rstrip(".!?;:,")))


SEP = "<br>"
"""Joins the locations of a merged row. ``verify._cell`` turns every ``<`` of a file name
into ``&lt;``, so no location can hold it: the cell splits back exactly."""


def _problem_digest(problem: str) -> str:
    return hashlib.sha256(" ".join(problem.lower().split()).rstrip(".!?;:,").encode()).hexdigest()[:10]


def _member_key(m: dict) -> list[str]:
    """What one finding is, apart from its wording: reviewer, location, problem digest,
    and its own severity (an older marker has only the first three)."""
    return [m["reviewer"], m["where"], _problem_digest(m["problem"]), m["severity"]]


def _members_of(f: dict) -> list[list[str]]:
    """The findings a row stands for. A merged row whose members are unknown stands for none."""
    if "members" in f:
        return f["members"]
    return [] if _is_merged(f) else [_member_key(f)]


def _merged(members: list[dict]) -> dict:
    """One row for findings the merge pass found to share a cause: the highest
    severity, every location, and the fix of each distinct one. The row is worded
    after its most severe member. Its reviewer cell starts with ``merged#`` and a
    digest of every member (reviewer, file, problem), so two merges with different
    members never share a key, and no single finding's key can equal a merge's."""
    first = sorted(members, key=lambda m: (-_RANK.index(m["severity"]), m["where"]))[0]
    digest = hashlib.sha256("\n".join(sorted(_member(m) for m in members)).encode()).hexdigest()[:8]
    names = ", ".join(sorted({m["reviewer"] for m in members}))
    return first | {
        "severity": max((m["severity"] for m in members), key=_RANK.index),
        "reviewer": f"{MERGED}{digest}: {names}",
        "where": SEP.join(sorted({m["where"] for m in members})),
        "members": sorted(_member_key(m) for m in members),
        "fix": " / ".join(dict.fromkeys(m["fix"] for m in members)),
    }


def _key(f: dict) -> tuple[str, str, str]:
    """Two findings with one key are the same finding."""
    return f["reviewer"], f["where"], " ".join(f["problem"].lower().split()).rstrip(".!?;:,")


def _false_claims(claims: list[dict], ships: str | None = None) -> list[dict]:
    out = []
    for c in claims:
        if c["verdict"] != "false":
            continue
        severity = review.claim_severity(c, ships)
        fix = f"correct the claim or make it true: {c['result']}"
        if severity == "info" and c.get("wording"):
            fix = f"suggested wording: {c['wording']}"
        out.append(_finding(CLAIMS_REVIEWER, severity, "-", FALSE_CLAIM + c["claim"], fix))
    return out


def _dismissed_rows(prior: dict, tree: str) -> dict[str, dict]:
    """Findings the owner accepted, by id: those the last report already listed
    as dismissed, and the ``/dismiss`` comments posted since. A dismissal covers
    the finding at the severity it had then, and only an id the last report
    gave out; a mechanical row is measured again, so it cannot be dismissed."""
    held = {}
    for row in prior.get("dismissed", []):
        held[row.get("id", "")] = {"by": row.get("by", ""), "reason": row.get("reason", ""), "sev": row.get("sev", "")}
    carried = {
        r.get("id"): r for r in prior.get("findings", []) if r.get("reviewer") != MECHANICAL
    }
    for d in prior.get("dismissals", []):
        row = carried.get(d["id"])
        if row is None or d["id"] in held:
            continue
        who = f"{d['by']} ([comment]({d['url']}))"
        held[d["id"]] = {"by": who, "reason": _clean(d["reason"], tree), "sev": row.get("sev", "")}
    return held


def standing_findings(
    scope_: dict, mech: dict, results: list[dict], own: dict
) -> tuple[list[dict], list[dict], list[str], int]:
    """``(findings, dismissed, notes on resolved ones, highest id given out)``. A
    carried finding stands until ``resolved`` names it, and a repeat can only
    raise its severity. A dismissed finding keeps its row but is not a finding
    until its severity rises."""
    tree, sha, prior = scope_["proposer"]["tree"], scope_["sha"], scope_["prior"] or {}
    rows = prior.get("findings", [])
    # An earlier report may predate the redaction.
    dismissed = _dismissed_rows(prior, tree)
    carried = [_redact_row(f, tree) for f in _carried(prior)]
    carried += [
        _redact_row(f, tree)
        for f in _carried({"findings": [r for r in prior.get("dismissed", []) if r.get("reviewer") != MECHANICAL]})
    ]
    stored = prior.get("merges") or {}
    for f in carried:
        # Only a merge names several locations, joined by SEP.
        places = f["where"].split(SEP) if _is_merged(f) else [f["where"]]
        f["where"] = SEP.join(moved_where(tree, prior["reviewedSha"], sha, w) for w in places)
        if _is_merged(f) and f["id"] in stored:
            f["members"] = sorted([m[0], moved_where(tree, prior["reviewedSha"], sha, m[1]), *m[2:]] for m in stored[f["id"]])
    # Mechanical rows are measured again; resolving one means nothing.
    measured = {
        (r.get("where"), r.get("problem")): r.get("id", "")
        for r in rows
        if r.get("reviewer") == MECHANICAL
    }
    resolved = {k: v for k, v in own["resolved"].items() if k not in measured.values()}
    # Only the prior rows count: the same id is never in both tables.
    dismissed = {k: v for k, v in dismissed.items() if k in {f["id"] for f in carried}}
    ignored = [
        d["id"] for d in prior.get("dismissals", []) if d["id"] not in dismissed and d["id"] not in resolved
    ]
    last_id = max([prior.get("lastId", 0), *(_number(r.get("id", "")) for r in rows)])

    # (row, from an earlier pass)
    fresh: list[tuple[dict, bool]] = []
    merges: dict[str, str] = {}
    for n, (result, pass_sha) in enumerate(zip(results, scope_["passShas"]), 1):
        # Only an earlier pass can have been overtaken by a later commit.
        earlier = n < len(results)
        groups: dict[int, list[dict]] = {}
        for f in result["findings"]:
            row = _finding(f["reviewer"], f["severity"], _where(f), f["problem"], f["fix"])
            row["where"] = moved_where(tree, pass_sha, sha, row["where"])
            if isinstance(f.get("group"), int) and not isinstance(f["group"], bool):
                groups.setdefault(f["group"], []).append(row | {"why": f.get("mergeWhy", "")})
            else:
                fresh.append((row, earlier))
        for members in groups.values():
            # One reviewer at one location is not a merge: its row would share a key with
            # an earlier single finding there, and a dismissal of that one would hide it.
            if len({(m["reviewer"], m["where"]) for m in members}) == 1:
                fresh += [({k: v for k, v in m.items() if k != "why"}, earlier) for m in members]
                continue
            row = _merged(members)
            why = next((m["why"] for m in members if m["why"]), "")
            row.pop("why", None)
            merges[_key(row)] = why
            fresh.append((row, earlier))
        fresh += [(row, earlier) for row in _false_claims(result["claims"], mech.get("ships"))]
    fresh += [
        (_finding(ORCHESTRATOR, f["severity"], _where(f), f["problem"], f["fix"]), False)
        for f in own["findings"]
    ]

    known = {_key(f): f for f in carried if f["id"] not in resolved}
    resolvable = {f["id"] for f in carried}
    notes_merge: list[tuple[str, str]] = []
    numbered = []
    for f, earlier in fresh:
        row = known.get(_key(f))
        if row is None:
            last_id += 1
            row = known[_key(f)] = f | {"id": f"F{last_id}"}
            numbered.append(row)
            if earlier:
                resolvable.add(row["id"])
            if merges.get(_key(f)):
                notes_merge.append((row["id"], merges[_key(f)]))
            continue
        row["severity"] = max(row["severity"], f["severity"], key=_RANK.index)
        # A repeat of a merge raises each carried member to the severity it has now, unless the
        # row's dismissal still applies: a member that rose under it stays as the owner saw it,
        # so it is not held later. A member stored without a severity (an older marker) stays unknown.
        covered_by = dismissed.get(row["id"])
        still_dismissed = covered_by is not None and _RANK.index(row["severity"]) <= _RANK.index(
            _SEVERITIES.get(covered_by["sev"], "info")
        )
        if "members" in row and not still_dismissed:
            fresh_sev = {tuple(m[:3]): m[3] for m in f.get("members", [])}
            row["members"] = [
                [*m[:3], max(m[3], fresh_sev[tuple(m[:3])], key=_RANK.index)] if len(m) > 3 and tuple(m[:3]) in fresh_sev else m
                for m in row["members"]
            ]
        if not earlier and row in numbered:
            resolvable.discard(row["id"])
    for f in _mechanical_findings(mech, scope_["base"]):
        finding_id = measured.get((f["where"], f["problem"]))
        if finding_id is None:
            last_id += 1
            finding_id = f"F{last_id}"
        numbered.append(f | {"id": finding_id})

    unknown = sorted(set(resolved) - resolvable)
    if unknown:
        C.die(f"orchestrator.json cannot resolve {', '.join(unknown)}: not a carried finding", C.USAGE)
    notes = [f"{verify._cell(key)} resolved: {verify._cell(why)}" for key, why in resolved.items()]
    notes += [f"{i} not dismissed: not a finding of the previous report" for i in dict.fromkeys(ignored)]
    for finding_id, why in notes_merge:
        notes.append(f"{finding_id} merges findings that share one cause: {WITHHELD if _cites_private(why, tree) else verify._cell(_clean(why, tree))}")
    standing, accepted = [], []
    # A dismissal passes to a row of this round only when every finding the row stands for
    # is one the owner dismissed, whatever the grouping: an open member keeps it open.
    # key (reviewer, location, digest) -> (dismissal, the member's severity then or None)
    held_members: dict[tuple, tuple[dict, str | None]] = {}
    for f in carried:
        if f["id"] in dismissed and f["id"] not in resolved:
            for m in _members_of(f):
                held_members[tuple(m[:3])] = (dismissed[f["id"]], m[3] if len(m) > 3 else None)
    fresh_ids = {f["id"] for f in numbered}
    covered: set[tuple] = set()
    for f in (f for f in [*carried, *numbered] if f["id"] not in resolved):
        held = dismissed.get(f["id"])
        if held is None and f["id"] in fresh_ids and f["reviewer"] != MECHANICAL:
            members = _members_of(f)
            # Each member is held at the severity it had when dismissed; one that rose, or whose
            # earlier severity is unknown, keeps the row open.
            if members and all(
                (h := held_members.get(tuple(m[:3]))) is not None
                and h[1] in _RANK
                and _RANK.index(m[3]) <= _RANK.index(h[1])
                for m in members
            ):
                covered.update(tuple(m[:3]) for m in members)
                first = held_members[tuple(members[0][:3])][0]
                accepted.append(f | {"by": first["by"], "reason": first["reason"]})
                continue
        if held and _RANK.index(f["severity"]) <= _RANK.index(_SEVERITIES.get(held["sev"], "info")):
            accepted.append(f | {"by": held["by"], "reason": held["reason"]})
            continue
        if held:
            notes.append(f"{f['id']} dismissal no longer applies: its severity rose")
        standing.append(f)
    # A dismissed row whose every member is now held by a row of this round is that row.
    accepted = [
        f
        for f in accepted
        if f["id"] in fresh_ids
        or f["id"] not in dismissed
        or not (members := _members_of(f))
        or not all(tuple(m[:3]) in covered for m in members)
    ]
    return standing, accepted, notes, last_id


def _bullets(items: list[str], empty: str = "None.") -> list[str]:
    return [f"- {item}" for item in items] if items else [empty]


def _collapsed(summary: str, header: list[str], rows: list[list[str]]) -> list[str]:
    if not rows:
        return ["None."]
    return [f"<details><summary>{len(rows)} {summary}</summary>", "", *verify._table(header, rows), "", "</details>"]


def _claims_section(claims: list[dict], cell, empty: str) -> list[str]:
    """Claims that need action first; proven rows fold into a counted ``<details>``."""
    if not claims:
        return [empty]
    header = ["Claim", "Probe", "Result", "Verdict"]
    row = lambda c: [cell(c["claim"]), cell(c["probe"]), cell(c["result"]), cell(c["verdict"])]  # noqa: E731
    open_ = [row(c) for c in claims if c["verdict"] != "proven"]
    proven = [row(c) for c in claims if c["verdict"] == "proven"]
    lines = verify._table(header, open_) if open_ else ["No claim is false or unproven."]
    return lines + ([""] + _collapsed("proven", header, proven) if proven else [])


def _mechanical_section(mech: dict, scope_: dict) -> list[str]:
    cell = verify._cell
    sha7, base, behind = scope_["sha"][:7], scope_["base"], mech["behind"]
    moved = "not moved" if not behind else f"moved {behind} commits"
    by_name = {
        c["name"]: EXIT_127 if c["status"] == C.CHECK_NOT_RUN else c["status"] for c in mech["checks"]
    }
    names = _sorted_union(list(CHECK_NAMES), list(by_name))
    fork = mech.get("fork", False)
    # A fork chooses what is detected, so a missing check was not run either.
    absent = NOT_RUN if fork else "SKIP — not detected in this repo"
    rows = [[cell(n), by_name.get(n, absent)] for n in names]
    title = mech["title"]
    warning = f" — {cell('; '.join(title['errors']))}" if title["errors"] else ""
    rows.append(["title", ("PASS" if title["ok"] else "FAIL") + warning])
    leftovers = (mech.get("body") or {"errors": []})["errors"]
    rows.append(["body", "FAIL — " + cell("; ".join(leftovers)) if leftovers else "PASS"])
    rows.append(["squash ships", mech.get("ships", "unknown")])
    possible = mech.get("methods") or {}
    rows.append(["merge methods", ", ".join(possible["methods"]) if possible.get("known") else "unknown"])
    merge = mech["merge"]
    paths = f" — {cell(', '.join(merge['paths']))}" if merge["paths"] else ""
    rows.append(["mergeable", merge["status"] + paths])
    held = " — the do not merge label; not counted"
    rows += [[f"CI: {cell(c['name'])}", c["status"] + (held if c["status"] == "HELD" else "")] for c in mech["ci"]]
    if not mech["ci"]:
        rows.append(["CI", f"NONE — nothing reported on {sha7}"])
    labels = mech["labels"]
    merge_labels = [n for n, on in (("squash-valid", labels["squashValid"]), ("rebase-valid", labels["rebaseValid"])) if on]
    if labels["release"]:
        merge_labels.append(f"release:{labels['release']}")
    unused = labels.get("labelsInUse") is False
    commits = mech["commits"]
    ran = (
        f"No check ran: this PR is from a fork or its origin is unknown, and its code is never executed. "
        f"For test results see CI on {sha7}."
        if fork
        else f"Checks ran on the PR head {sha7}, not on a merge with {base}."
    )
    return [
        f"{ran} Base since the branch point: {moved}.",
        "",
        *verify._table(["Check", "Status"], rows),
        "",
        f"Commit lint: rebaseValid {str(commits['rebaseValid']).lower()} · releaseType {commits['releaseType']}"
        f" · merge labels {'not used in this repo' if unused else cell(', '.join(merge_labels)) or 'none'}",
    ]


def _toolchain(
    env: dict, flavors: list[dict], checks: list[dict], limit: str | None = None, in_game: bool = True
) -> list[str]:
    passed = {c["name"] for c in checks if c["status"] == "PASS"}
    out = [
        why
        for key, check, why in (
            ("busted", "test", "busted is not installed: specs cannot run"),
            ("wbt", "toc", "wow-build-tools is not on PATH: TOC checks that need it cannot run"),
            ("deckConfigured", None, "no deck is configured: in-game checks cannot be deployed from here"),
        )
        # No warning that a check cannot run when it passed, or about a stage that is skipped.
        if not env[key] and check not in passed and (in_game or key != "deckConfigured")
    ]
    out += [
        f"the {verify._cell(c['name'])} check counts as not run: `{verify._cell(c['cmd'])}` ended in "
        "exit 127 (usually a command not found)"
        for c in checks
        if c["status"] == C.CHECK_NOT_RUN
    ]
    if limit == C.TIME_ONLY:
        out.append("no process limit could be enforced here: checks ran under the time limit only")
    source = env["wowUiSource"]
    missing = sorted({f["name"] for f in flavors if not source["refs"].get(f["name"])})
    if not source["present"]:
        out.append("wow-ui-source is absent: no API lookup ran against a client")
    elif missing:
        out.append(f"wow-ui-source has no ref for {', '.join(missing)}")
    return out


def _named(paths: list[str]) -> str:
    names = [verify._cell(p) for p in paths]
    kept, size = 0, 0
    while kept < len(names) and size + len(names[kept]) <= _NAMES_CAP:
        size += len(names[kept]) + 2
        kept += 1
    more = f" and {len(names) - kept} more" if kept < len(names) else ""
    return ", ".join(names[:kept]) + more


def _unreviewed_files(files: list[str], skipped: list[dict], new: list[str] | None = None) -> list[str]:
    """The PR's files the logic reviewer did not read this round, as paths."""
    if not any(r["name"] == CORRECTNESS_REVIEWER for r in skipped):
        return []
    rows = review.parse_reviewers(review.ROSTER_PATH.read_text(encoding="utf-8"))
    globs = next(r["globs"] for r in rows if r["name"] == CORRECTNESS_REVIEWER)
    covered = [p for p in files if any(review.glob_match(g, p) for g in globs)]
    return [p for p in covered if p in new] if new is not None else covered


def _no_logic_review(files: list[str], skipped: list[dict], new: list[str] | None = None, structured: bool = False) -> list[str]:
    """Unchecked lines naming the PR's files that nothing reviewed for logic.
    *new* is what this round's reviewers read: the files changed since the last
    review, or None for a full round. With *structured* the ``did not review``
    line is left to the caller, which holds the paths."""
    rows = review.parse_reviewers(review.ROSTER_PATH.read_text(encoding="utf-8"))
    globs = next(r["globs"] for r in rows if r["name"] == CORRECTNESS_REVIEWER)
    covered, rest = [], []
    for path in files:
        if any(review.glob_match(g, path) for g in globs):
            covered.append(path)
        elif not path.lower().endswith(DOC_SUFFIXES) and path.rsplit("/", 1)[-1] not in DOC_NAMES:
            rest.append(path)
    out = [f"{CORRECTNESS} — no reviewer for the logic of: {_named(rest)}"] if rest else []
    # Under the reviewer's name, so it carries until the reviewer reads the whole PR.
    if new is not None:
        covered = [p for p in covered if p in new]
    if covered and not structured and any(r["name"] == CORRECTNESS_REVIEWER for r in skipped):
        out.append(f"{DID_NOT_REVIEW}{_named(covered)}")
    return out


def _unescape(text: str) -> str:
    """What ``verify._cell`` wrote, read back as the file names it came from."""
    return text.replace("&lt;", "<").replace("\\|", "|")


def _split_names(text: str, read: set[str]) -> list[str]:
    """The names in a ``, ``-joined list, less *read*. A name may hold ``, `` itself,
    so one that was read is matched whole before the text is cut at a separator."""
    out, i = [], 0
    while i < len(text):
        hit = next(
            (r for r in sorted(read, key=len, reverse=True) if text.startswith(r, i) and text[i + len(r) :][:2] in ("", ", ")),
            None,
        )  # fmt: skip
        end = i + len(hit) if hit else (text.find(", ", i) if ", " in text[i:] else len(text))
        if not hit:
            out.append(text[i:end])
        i = end + 2
    return out


def _norm(path: str) -> str:
    return " ".join(path.split())


def _merge_structured(carried: list[str], fresh: list[str], read: list[str] | None, ran: bool) -> tuple[str, list[str]]:
    """The ``did not review`` line, or "", and the paths it stands for. Paths are
    kept as paths and escaped once, on output, so the count of those hidden by
    the cap is exact and shrinks as files are read."""
    gone = {_norm(p) for p in read or []} if ran else set()
    names = [n for n in dict.fromkeys(_norm(p) for p in [*carried, *fresh]) if n and n not in gone]
    if not names:
        return "", []
    return f"{DID_NOT_REVIEW}{_named(names)}", names


def _merge_unreviewed(lines: list[str], read: list[str] | None, ran: bool) -> list[str]:
    """One ``did not review`` line, read back from report text, for a report that
    carries no list of paths: earlier rounds' files, less those this round's
    reviewer read (*read*, when it ran), plus the new ones. Names are compared as
    the paths they came from and escaped once, on output. A count of files hidden
    by the cap adds up from several rounds, so it is only about right."""
    gone = {" ".join(p.split()) for p in read or []} if ran else set()
    names, hidden, merged, out = [], 0, False, []
    for line in lines:
        if not line.startswith(DID_NOT_REVIEW):
            out.append(line)
            continue
        text = line[len(DID_NOT_REVIEW) :]
        more = re.search(r" and (?:about )?(\d+) more$", text)
        if more:
            hidden += int(more[1])
            text = text[: more.start()]
        names += [n for n in _split_names(_unescape(text), gone) if n]
        if not merged:
            out.append(DID_NOT_REVIEW)
            merged = True
    if merged:
        approx = hidden > 0
        names = list(dict.fromkeys(names))
        shown = _named(names)
        cut = re.search(r" and (\d+) more$", shown)
        if cut:
            hidden += int(cut[1])
            shown = shown[: cut.start()]
        tail = f" and {'about ' if approx else ''}{hidden} more" if hidden else ""
        if shown or hidden:
            out[out.index(DID_NOT_REVIEW)] = f"{DID_NOT_REVIEW}{shown}{tail}"
        else:
            out.remove(DID_NOT_REVIEW)
    return out


def _in_game_section(work: Path, plan: dict, tree: str) -> str:
    """A link to the verify comment, which holds the plan and its results. A plan
    with no scenario has no comment to link, so it is shown here."""
    if not plan["scenarios"]:
        return verify.render_plan(_clean_plan(plan, tree)).rstrip("\n")
    path = work / "verify-comment.json"
    posted = _load(path) if path.is_file() else {}
    if not posted.get("commentUrl") or (posted.get("pr"), posted.get("sha")) != (plan["pr"], plan["sha"]):
        C.die(
            f"no verify comment holds this plan: run `verify.py post --pr {plan['pr']} --plan WORK/plan.json` "
            "into WORK/verify-comment.json",
            C.USAGE,
        )
    required = ", ".join(f["name"] for f in plan["flavors"] if f["required"]) or "none"
    return "\n".join(
        [
            f"{verify.SECTION} — plan for {plan['sha'][:7]}",
            "",
            f"Plan and per-flavor results: {posted['commentUrl']}",
            "",
            f"Required flavors: {verify._cell(required)}.",
        ]
    )


def render(work: Path) -> dict:
    scope_, mech = _load(work / "scope.json"), _load(work / "mechanical.json")
    in_game = scope_.get("inGame", True)
    if in_game:
        plan = _load(work / "plan.json")
    else:
        plan = {"pr": scope_["pr"], "sha": scope_["sha"], "flavors": [], "scenarios": []}
    errors = verify.check_plan(plan) if in_game else []
    if not errors and (plan["pr"], plan["sha"]) != (scope_["pr"], scope_["sha"]):
        errors = [f"it is for PR #{plan['pr']} at {plan['sha']}, not {scope_['sha']}"]
    if errors:
        C.die(f"plan.json is not this round's plan: {'; '.join(errors)}", C.USAGE)
    if mech["sha"] != scope_["sha"]:
        C.die(f"mechanical.json is for {mech['sha']}, not {scope_['sha']}: run mechanical again", C.USAGE)
    tree = scope_["proposer"]["tree"]
    fanout, results = read_fanouts(work, scope_["passes"], tree)
    own = read_orchestrator(work, tree)
    # Read here, not in `mechanical`: CI may finish while the reviewers run.
    with contextlib.chdir(tree):  # gh takes the repository from here
        mech["ci"] = review.ci_checks(scope_["sha"])
    pending = [c["name"] for c in mech["ci"] if c["status"] == "PENDING"]
    findings, dismissed, notes, last_id = standing_findings(scope_, mech, results, own)

    skipped = fanout["reviewersSkipped"]
    stopped = [r for r in skipped if r["why"] in review._DID_NOT_RUN]
    did_not_run = list(dict.fromkeys(r["name"] for r in stopped))
    # Not a reviewer: it leaves the digest and what was covered alone.
    unrun = [FORK_CHECKS] if mech.get("fork") else []
    unrun += [f"{c['name']} check" for c in mech["checks"] if c["status"] == C.CHECK_NOT_RUN]
    result = review.verdict(findings, plan, did_not_run + unrun, bool(pending), in_game)

    sha, since, zero = scope_["sha"], scope_["since"], scope_["zeroAgent"]
    cell = verify._cell
    count = {s: sum(f["severity"] == s for f in findings) for s in SYMBOLS}
    false_claims = sum(
        f["reviewer"] == CLAIMS_REVIEWER and f["problem"].startswith(FALSE_CLAIM) for f in findings
    )
    # An earlier gap stands until its reviewer has read the whole PR again.
    covered = set(scope_["covered"]) - set(did_not_run)
    prior = scope_["prior"] or {}
    carried = [u for u in prior.get("unchecked", []) if u.split(" — ", 1)[0] not in covered | {CORRECTNESS}]
    # A report that predates the path list is read back from its text.
    listed = prior.get("unreviewedFiles")
    # Whole-PR coverage clears the earlier gap, as it does for the text line.
    if CORRECTNESS_REVIEWER in covered:
        listed = [] if listed is not None else None
    structured = listed is not None or not any(u.startswith(DID_NOT_REVIEW) for u in carried)
    unchecked = _sorted_union(
        [u for u in carried if not (structured and u.startswith(DID_NOT_REVIEW))],
        [f"{cell(u['reviewer'])} — {cell(u['note'])}" for u in fanout["unchecked"]]
        + _no_logic_review(scope_["files"], skipped, scope_.get("sinceFiles"), structured),
    )
    ran_logic = all(r["name"] != CORRECTNESS_REVIEWER for r in skipped)
    unreviewed: list[str] = []
    if structured:
        line, unreviewed = _merge_structured(
            listed or [],
            _unreviewed_files(scope_["files"], skipped, scope_.get("sinceFiles")),
            scope_.get("sinceFiles"),
            ran_logic,
        )
        if line:
            unchecked = _sorted_union(unchecked, [line])
    else:
        unchecked = _merge_unreviewed(unchecked, scope_.get("sinceFiles"), ran_logic)
    # An earlier report may predate the redaction.
    unchecked = [_redact_line(line, tree) for line in unchecked]

    box = [
        f"> **{review._VERDICT_TEXT[result['verdict']]}**",
        f"{count['must']} ⛔",
        f"{count['should']} ⚠️",
        f"reviewed {sha}",
        scope_["mode"] if since is None else f"incremental since {since[:7]}",
    ]
    if did_not_run or unrun:
        box.append(f"did not run: {cell(', '.join(did_not_run + unrun))}")
    if unchecked:
        box.append(f"{len(unchecked)} unchecked")
    if pending:
        box.append(f"CI pending: {_named(pending)}")
    if false_claims:
        box.append(f"{false_claims} false claim{'s' if false_claims > 1 else ''}")
    if dismissed:
        box.append(f"{len(dismissed)} dismissed")
    digest = {"sha": sha, "mode": scope_["mode"], "since": since or "-", "last": last_id, "seen": scope_["seen"]}
    if did_not_run:
        digest["complete"] = "no"

    nothing = f"nothing changed since {since[:7]}" if zero else ""
    table = verify._table(
        ["ID", "Sev", "Where", "Problem", "Fix", "Reviewer"],
        [
            [cell(f["id"]), SYMBOLS[f["severity"]], f["where"], f["problem"], f["fix"], f["reviewer"]]
            for f in findings
        ],
    )
    skipped_lines = [f"{cell(r['name'])} — **did not run**: {cell(r['why'])}" for r in stopped]
    skipped_lines += [
        f"{cell(r['name'])} — {cell(r['why'])}"
        for r in [*(s for s in skipped if s not in stopped), *scope_["skipped"]]
    ]
    if zero:
        skipped_lines = [f"all reviewers — {nothing}"]
        notes.insert(0, f"Nothing changed since {since[:7]}: findings and plan are carried over.")
    notes += [cell(n) for n in own["notes"]]
    if any(r.get("merge", {}).get("status") == "failed" for r in results):
        notes.append("The merge pass failed: findings that share one cause may be listed separately.")
    notes += [
        f"Not adjudicated, so it stands: {cell(u['reviewer'])} — {cell(u['problem'])}"
        for u in fanout["unadjudicated"]
    ]
    if scope_["prior"]:
        notes.append(f"Previous report: {scope_['prior']['url']}")

    sections = {
        "Mechanical": _mechanical_section(mech, scope_),
        "Findings": table if findings else ["No findings."],
        "Dismissed": verify._table(
            ["ID", "Sev", "Where", "Problem", "Fix", "Reviewer", "By", "Reason"],
            [
                [cell(f["id"]), SYMBOLS[f["severity"]], f["where"], f["problem"], f["fix"], f["reviewer"],
                 cell(f["by"]), cell(f["reason"])]
                for f in dismissed
            ],
        ),  # fmt: skip
        "Unchecked": _bullets(unchecked),
        "In-game verification": [],
        "Claims": _claims_section(
            fanout["claims"], cell, f"Not re-run: {nothing}." if zero else "No checkable claims returned."
        ),
        "Refuted": _collapsed(
            "refuted",
            ["Sev", "Where", "Problem", "Reviewer", "Why refuted"],
            [
                [SYMBOLS[f["severity"]], cell(_where(f)), cell(f["problem"]), cell(f["reviewer"]),
                 cell(f["refuter"]["why"])]
                for f in fanout["refuted"]
            ],
        ),  # fmt: skip
        "Out of range": _collapsed(
            "outside the changed lines, not adjudicated",
            ["Sev", "Where", "Problem", "Fix", "Reviewer"],
            [
                [SYMBOLS[f["severity"]], cell(_where(f)), cell(f["problem"]), cell(f["fix"]), cell(f["reviewer"])]
                for f in fanout["outOfRange"]
            ],
        ),
        "Skipped reviewers": _bullets(skipped_lines),
        "Toolchain": _bullets(_toolchain(mech["env"], scope_["proposer"]["flavors"], mech["checks"], mech.get("limit"), in_game), "Nothing missing."),
        "Notes": _bullets(notes),
    }
    head = [
        _markers.render("review-pr"),
        " · ".join(box),
        "",
        _markers.render("reviewed", **digest),
    ]
    # What each merged row stands for, so a dismissal can follow its members next round.
    members = {f["id"]: f["members"] for f in [*findings, *dismissed] if _is_merged(f) and f.get("members")}
    if members:
        try:
            payload = _markers.render_json("merged", members)
        except ValueError:
            payload = ""
        # Too long to carry: the merged rows then carry no dismissal across rounds.
        if payload and len(payload) <= _UNREVIEWED_CAP:
            head.append(payload)
    if unreviewed:
        try:
            payload = _markers.render_json("unreviewed", {"files": unreviewed})
        except ValueError:
            payload = ""
        # Too long to carry: the next round reads the line instead.
        if payload and len(payload) <= _UNREVIEWED_CAP:
            head.append(payload)
    # The proposer writes the plan, so it is cleaned like a row.
    plan_markdown = _in_game_section(work, plan, tree) if in_game else ""

    def assemble() -> str:
        lines = list(head)
        for title, content in sections.items():
            if title == "In-game verification":
                if in_game:
                    lines += ["", plan_markdown]
            elif title == "Dismissed" and not dismissed:
                continue
            else:
                lines += ["", f"### {title}", "", *content]
        return "\n".join(lines) + "\n"

    body = assemble()
    # Drop what is least needed first; findings and the plan always stay.
    for title in ("Out of range", "Refuted", "Claims"):
        if len(body) <= review._COMMENT_CAP:
            break
        sections[title] = ["Left out to fit GitHub's comment size limit."]
        body = assemble()
    if len(body) > review._COMMENT_CAP:
        C.die(f"the report is longer than {review._COMMENT_CAP} characters", C.FAIL)
    (work / "report.md").write_text(body, encoding="utf-8")
    C.write_json(work / "verdict.json", result)
    return {
        "verdict": result["verdict"],
        "sha": sha,
        "report": str(work / "report.md"),
        "didNotRun": did_not_run + unrun,
        "unchecked": unchecked,
        "findings": [{k: f[k] for k in ("id", "severity", "where", "problem", "reviewer")} for f in findings],
        "dismissed": [f["id"] for f in dismissed],
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="report.py", description="One review round, as JSON.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("scope", "mechanical", "render"):
        p = sub.add_parser(name)
        p.add_argument("--work", type=Path, required=True)
        p.add_argument("--root", type=Path, default=None)
        if name != "render":
            p.add_argument("--pr", type=int, required=True)
        if name == "scope":
            p.add_argument("--rescope", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    try:
        if args.command == "render":
            result = render(work)
        else:
            root = C.repo_root(args.root)
            with contextlib.chdir(root):
                if args.command == "scope":
                    result = scope(root, args.pr, work, args.rescope)
                else:
                    result = mechanical(root, args.pr, work)
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        return C.FAIL
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return C.OK


if __name__ == "__main__":
    sys.exit(main())
