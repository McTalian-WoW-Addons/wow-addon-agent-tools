# /// script
# requires-python = ">=3.12"
# ///
"""In-game verification plans: assemble, check, render and read back.

``plan`` turns proposer output (``{"scenarios":[...],"flavors":[...],"reason"}``
or a bare scenario array) plus the repo profile into plan JSON, schema 1.
``render-plan`` makes the report section with the plan embedded; ``extract``
reads it from the own live review report.
Exit codes: 0 ok, 1 fail (invalid plan, no plan found, gh error), 2 usage.
"""

import argparse
import contextlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import _markers
import review

SCHEMA = 1
KINDS = ("scripted", "proposed", "eyeball", "manual")
SCENARIO_KEYS = (
    "id", "title", "kind", "flavors", "tags", "suite", "cases",
    "suggestedStep", "steps", "reason", "source",
)  # fmt: skip
NO_COMMAND_REASON = "the repo has no verify command, so the scripted cases are checked by hand"
NO_SCENARIO_REASON = "the proposer found nothing to check in game"
# LibGameTest NewVerify: `all` picks every step; no typed tag picks the steps tagged core or recent.
ALL_WORD = "all"
DEFAULT_TAGS = ("core", "recent")
WORD_FLAGS = ("all", "list", "noreload")
SECTION = "### In-game verification"
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_PR_URL_RE = re.compile(r"https://[^/]+/([^/]+/[^/]+)/pull/\d+")


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_texts(value: object) -> bool:
    return isinstance(value, list) and bool(value) and all(_is_text(v) for v in value)


# --------------------------------------------------------------------------
# plan
# --------------------------------------------------------------------------


def _command(verify: dict | None) -> dict | None:
    if verify is None:
        return None
    return {
        "base": verify["command"],
        "full": verify["full"],
        "list": verify["list"],
        "noReload": verify["noReload"],
        "endsWith": verify["endsWith"],
    }


def _scenario(raw: object, verify: dict | None) -> object:
    """*raw* with every schema key; anything but an object is left for the check."""
    if not isinstance(raw, dict):
        return raw
    out = {key: raw.get(key) for key in SCENARIO_KEYS}
    if out["tags"] is None:
        out["tags"] = []
    if out["kind"] != "scripted":
        return out
    if verify is None:
        if not out["steps"]:
            cases = out["cases"] if _is_texts(out["cases"]) else []
            out["steps"] = [f"Check by hand: {case}" for case in cases] or [out["title"]]
        out.update(kind="manual", suite=None, cases=None, reason=NO_COMMAND_REASON)
    elif out["suite"] is None:
        out["suite"] = verify["suite"]
    return out


def _listed(scenario: object, key: str) -> list[str]:
    value = scenario.get(key) if isinstance(scenario, dict) else None
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _default_words(scenarios: list, full: str | None) -> str:
    """The union of the scripted tags; the full word (else ``all``) when a scripted scenario has no tag."""
    if any(isinstance(s, dict) and s.get("kind") == "scripted" and not _listed(s, "tags") for s in scenarios):
        return full or ALL_WORD
    scripted = [s for s in scenarios if isinstance(s, dict) and s.get("kind") == "scripted"]
    return " ".join(dict.fromkeys(t for s in scripted for t in _listed(s, "tags")))


def _flavors(raw: list, scenarios: list, verify: dict | None) -> list:
    """The proposer's flavor rows, plus an optional row for any flavor only a scenario names."""
    rows = [dict(r) if isinstance(r, dict) else r for r in raw]
    named = [r.get("name") for r in rows if isinstance(r, dict)]
    for scenario in scenarios:
        for name in _listed(scenario, "flavors"):
            if name not in named:
                named.append(name)
                rows.append({"name": name, "required": False})
    out = []
    for row in rows:
        if not isinstance(row, dict):
            out.append(row)
            continue
        mine = [s for s in scenarios if row.get("name") in _listed(s, "flavors")]
        words = row.get("words")
        if verify is None:
            words = ""
        elif not isinstance(words, str) or not words.strip():
            words = _default_words(mine, verify["full"])
        why = row.get("why")
        if why is None:
            ids = ", ".join(str(s.get("id")) for s in mine)
            why = f"listed by {ids}" if ids else ""
        out.append(
            {"name": row.get("name"), "required": row.get("required", False), "why": why, "words": words}
        )
    return out


def build_plan(profile: dict, repo: str, number: int, sha: str, proposal: object) -> dict:
    """Assemble plan JSON; it is not checked here."""
    if isinstance(proposal, list):
        proposal = {"scenarios": proposal}
    if not isinstance(proposal, dict) or not isinstance(proposal.get("scenarios"), list):
        C.die("--scenarios must hold a scenario array or an object with a scenarios array")
    raw_flavors = proposal.get("flavors") or []
    if not isinstance(raw_flavors, list):
        C.die("--scenarios: flavors must be an array")
    verify = profile.get("verify")
    scenarios = [_scenario(s, verify) for s in proposal["scenarios"]]
    plan = {
        "schema": SCHEMA,
        "repo": repo,
        "pr": number,
        "sha": sha,
        "command": _command(verify),
        "suite": verify["suite"] if verify else None,
        "alsoRead": verify["alsoRead"] if verify else [],
        "flavors": _flavors(raw_flavors, scenarios, verify),
        "scenarios": scenarios,
    }
    if not scenarios:
        plan["reason"] = proposal.get("reason") or NO_SCENARIO_REASON
    return plan


# --------------------------------------------------------------------------
# plan-check
# --------------------------------------------------------------------------


def _strings(value: object, where: str):
    """Yield ``(where, string)`` for every key and value string under *value*."""
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from _strings(item, f"{where}[{i}]")
    elif isinstance(value, dict):
        for key, item in value.items():
            yield f"{where} key", key
            yield from _strings(item, f"{where}.{key}")


def _check_header(plan: dict, errors: list[str]) -> None:
    if type(plan.get("schema")) is not int or plan["schema"] != SCHEMA:
        errors.append(f"schema must be {SCHEMA}")
    if not _is_text(plan.get("repo")):
        errors.append("repo must be a non-empty string")
    if type(plan.get("pr")) is not int or plan["pr"] < 1:
        errors.append("pr must be a positive integer")
    if not isinstance(plan.get("sha"), str) or not _SHA_RE.fullmatch(plan["sha"]):
        errors.append("sha must be a full 40-character commit sha")
    command = plan.get("command")
    if "command" not in plan:
        errors.append("command is required (null without a verify command)")
    elif command is not None:
        if not isinstance(command, dict) or not _is_text(command.get("base")):
            errors.append("command.base must be a non-empty string")
        elif "\n" in command["base"] or "\r" in command["base"]:
            errors.append("command.base must be one line")
        if isinstance(command, dict) and command.get("endsWith") not in ("reload-click", "reload-typed"):
            errors.append("command.endsWith must be reload-click or reload-typed")
        if not _is_text(plan.get("suite")):
            errors.append("suite must be a non-empty string when there is a command")
    also_read = plan.get("alsoRead")
    if not isinstance(also_read, list) or not all(_is_text(s) for s in also_read):
        errors.append("alsoRead must be a list of suite names")


def _selects(words: str, full: str | None, tags: list[str]) -> bool:
    """Whether NewVerify would run a scripted scenario with *tags* when *words* is typed."""
    typed = {w for w in words.lower().split() if w not in WORD_FLAGS}
    if {w.lower() for w in words.split()} & {ALL_WORD, (full or ALL_WORD).lower()}:
        return True
    wanted = typed or set(DEFAULT_TAGS)
    return bool(wanted & {t.lower() for t in tags})


def _check_words(plan: dict, errors: list[str]) -> None:
    """A required flavor's words must run every scripted scenario listed for it."""
    command = plan.get("command")
    if not isinstance(command, dict) or not isinstance(plan.get("flavors"), list):
        return
    full = command.get("full") if isinstance(command.get("full"), str) else None
    for row in plan["flavors"]:
        if not (isinstance(row, dict) and row.get("required") is True and isinstance(row.get("words"), str)):
            continue
        for s in plan.get("scenarios") or []:
            if not (isinstance(s, dict) and s.get("kind") == "scripted"):
                continue
            if row.get("name") in _listed(s, "flavors") and not _selects(row["words"], full, _listed(s, "tags")):
                errors.append(
                    f"flavors {row['name']}: words {row['words']!r} do not run scripted scenario "
                    f"{s.get('id')} (tags {_listed(s, 'tags')}); type the full word or one of its tags"
                )


def _check_flavor_names(names: object, where: str, known: list[str] | None, errors: list[str]) -> None:
    if not _is_texts(names):
        errors.append(f"{where} must be a non-empty list of flavor names")
        return
    if known is not None:
        errors.extend(f"{where}: flavor not in the profile: {n}" for n in names if n not in known)


def _check_flavors(plan: dict, known: list[str] | None, errors: list[str]) -> list[str]:
    rows = plan.get("flavors")
    if not isinstance(rows, list):
        errors.append("flavors must be a list")
        return []
    names: list[str] = []
    for i, row in enumerate(rows):
        where = f"flavors[{i}]"
        if not isinstance(row, dict) or not _is_text(row.get("name")):
            errors.append(f"{where}.name must be a non-empty string")
            continue
        name = row["name"]
        if name in names:
            errors.append(f"duplicate flavor: {name}")
        names.append(name)
        if known is not None and name not in known:
            errors.append(f"{where}: flavor not in the profile: {name}")
        if not isinstance(row.get("required"), bool):
            errors.append(f"{where}.required must be true or false")
        elif row["required"] and plan.get("scenarios") == []:
            errors.append(f"{where}: a plan without scenarios cannot require a flavor")
        if not isinstance(row.get("why"), str):
            errors.append(f"{where}.why must be a string")
        words = row.get("words")
        if not isinstance(words, str) or "\n" in words or "\r" in words:
            errors.append(f"{where}.words must be a one-line string")
    return names


def _check_scenario(s: dict, where: str, plan: dict, errors: list[str]) -> None:
    if not _is_text(s.get("title")):
        errors.append(f"{where}: title must be a non-empty string")
    tags = s.get("tags")
    if tags is not None and not (isinstance(tags, list) and all(_is_text(t) for t in tags)):
        errors.append(f"{where}: tags must be a list of strings")
    kind = s.get("kind")
    if kind not in KINDS:
        errors.append(f"{where}: kind must be one of: {', '.join(KINDS)}")
        return
    if kind == "scripted":
        if plan.get("command") is None:
            errors.append(f"{where}: scripted needs a verify command")
        if not _is_text(s.get("suite")):
            errors.append(f"{where}: scripted needs a suite")
        if not _is_texts(s.get("cases")):
            errors.append(f"{where}: scripted needs a non-empty cases list")
    elif s.get("cases") not in (None, []):
        errors.append(f"{where}: only a scripted scenario may have cases")
    if kind == "proposed":
        step = s.get("suggestedStep")
        if not isinstance(step, dict):
            errors.append(f"{where}: proposed needs suggestedStep")
        elif not _is_text(step.get("name")) or not _is_texts(step.get("assertions")):
            errors.append(f"{where}: suggestedStep needs a name and assertions")
    if kind in ("eyeball", "manual"):
        if not _is_text(s.get("reason")):
            errors.append(f"{where}: {kind} needs a reason")
        if not _is_texts(s.get("steps")):
            errors.append(f"{where}: {kind} needs steps")


def check_plan(plan: object, known_flavors: list[str] | None = None) -> list[str]:
    """Every problem with *plan*; flavor names are matched when *known_flavors* is given."""
    if not isinstance(plan, dict):
        return ["the plan must be an object"]
    errors = [f"{where} contains '-->'" for where, text in _strings(plan, "plan") if "-->" in text]
    _check_header(plan, errors)
    listed = _check_flavors(plan, known_flavors, errors)
    scenarios = plan.get("scenarios")
    if not isinstance(scenarios, list):
        return [*errors, "scenarios must be a list"]
    _check_words(plan, errors)
    seen: set[str] = set()
    for i, s in enumerate(scenarios):
        if not isinstance(s, dict) or not _is_text(s.get("id")):
            errors.append(f"scenarios[{i}].id must be a non-empty string")
            continue
        where = s["id"]
        if where in seen:
            errors.append(f"duplicate scenario id: {where}")
        seen.add(where)
        _check_scenario(s, where, plan, errors)
        _check_flavor_names(s.get("flavors"), f"{where}.flavors", known_flavors, errors)
        errors.extend(
            f"{where}.flavors: no flavors entry for {name}"
            for name in _listed(s, "flavors")
            if name not in listed
        )
        step = s.get("suggestedStep")
        if isinstance(step, dict) and step.get("flavors") is not None:
            _check_flavor_names(step["flavors"], f"{where}.suggestedStep.flavors", known_flavors, errors)
    return errors


def _profile_flavors(profile: dict) -> list[str]:
    return [f["name"] for f in profile["flavors"]]


# --------------------------------------------------------------------------
# render-plan
# --------------------------------------------------------------------------


def _cell(text: str) -> str:
    """Plain text for one table cell: one line, no column break, no HTML."""
    return " ".join(text.split()).replace("<", "&lt;").replace("|", "\\|")


def _code(text: str) -> str:
    """A code span inside a table cell."""
    flat = " ".join(text.split()).replace("|", "\\|")
    if "`" not in flat:
        return f"`{flat}`"
    fence = "`" * (max(len(run) for run in re.findall(r"`+", flat)) + 1)
    return f"{fence} {flat} {fence}"


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    return [_row(header), _row(["---"] * len(header)), *(_row(r) for r in rows)]


def _flavor_row(flavor: dict, plan: dict) -> list[str]:
    command = plan["command"]
    required = flavor["required"]
    cells = [_cell(flavor["name"]), "yes" if required else "no", _cell(flavor["why"]) or "—"]
    if not required or command is None:
        return [*cells, "—", "—", "—"]
    typed = f"{command['base']} {flavor['words']}".strip()
    then = "click **Reload**" if command["endsWith"] == "reload-click" else "type `/reload`"
    suites = ", ".join(dict.fromkeys([plan["suite"], *plan["alsoRead"]]))
    return [*cells, _code(typed), then, _cell(suites)]


def _evidence(s: dict) -> str:
    if s["kind"] == "scripted":
        return f"{_cell(s['suite'])}: " + "; ".join(_code(c) for c in s["cases"])
    if s["kind"] == "proposed":
        step = s["suggestedStep"]
        cases = "; ".join(_code(a) for a in step["assertions"])
        return f"not graded: proposed step {_code(step['name'])} ({cases})"
    steps = "<br>".join(f"{i}. {_cell(step)}" for i, step in enumerate(s["steps"], 1))
    return f"your answer<br>{steps}<br>Why: {_cell(s['reason'])}"


def render_plan(plan: dict) -> str:
    """The report section for a checked *plan*, with its JSON embedded."""
    sha7 = plan["sha"][:7]
    lines = [f"{SECTION} — plan for {sha7}", ""]
    if not plan["scenarios"]:
        reason = " ".join(str(plan.get("reason") or NO_SCENARIO_REASON).split())
        lines.append(f"No in-game check needed: {reason.replace('<', '&lt;')}")
    else:
        lines.append(
            f"Check out {sha7}, run `/wow-dev:flavor-verify` (it builds and deploys that tree), then per flavor:"
        )
        lines.append("")
        lines += _table(
            ["Flavor", "Required", "Why", "Type in chat (own line)", "Then", "Agent reads"],
            [_flavor_row(f, plan) for f in plan["flavors"]],
        )
        lines.append("")
        lines += _table(
            ["ID", "Scenario", "Kind", "Flavors", "Evidence the agent checks"],
            [
                [_cell(s["id"]), _cell(s["title"]), s["kind"], _cell(", ".join(s["flavors"])), _evidence(s)]
                for s in plan["scenarios"]
            ],
        )
    lines += ["", _markers.render_json("verify-plan", plan)]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# extract
# --------------------------------------------------------------------------


def _plan_section(body: str) -> str:
    """The first unfenced in-game verification section of a report, or ""."""
    section: list[str] = []
    for line in review._unfenced_lines(body):
        if section:
            if line.startswith(("## ", "### ")):
                break
            section.append(line)
        elif line.startswith(SECTION):
            section.append(line)
    return "\n".join(section)


def extract(number: int) -> tuple[dict | None, str]:
    """``(plan, "")`` from the newest own live report, else ``(None, why)``."""
    me = _gh.whoami()
    comments = sorted(_gh.issue_comments(number), key=lambda c: (c["createdAt"], c["id"]))
    own = [c for c in comments if c["login"] == me and review.live_report(c) is not None]
    if not own:
        return None, f"no live review report of yours on PR #{number}"
    url = own[-1]["url"]
    plan = _markers.parse_json(_plan_section(own[-1]["body"]), "verify-plan")
    if plan is None:
        return None, f"no verification plan in {url}"
    errors = check_plan(plan)
    if not errors and plan["pr"] != number:
        errors = [f"the plan is for PR #{plan['pr']}"]
    if errors:
        return None, f"invalid verification plan in {url}: {'; '.join(errors)}"
    return plan, ""


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _load_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        C.die(f"cannot read JSON from {path}: {exc}")


def _repo_name(number: int) -> str:
    url = _gh.pr(number)["url"]
    match = _PR_URL_RE.fullmatch(url)
    if match is None:
        raise _gh.GhError(["gh", "pr", "view", str(number)], 0, f"unexpected PR url: {url}")
    return match.group(1)


def _fail(errors: list[str]) -> int:
    for error in errors:
        print(error, file=sys.stderr)
    return C.FAIL


def _print_json(obj: dict) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _print_check(result: dict) -> None:
    print("ok" if result["ok"] else "\n".join(result["errors"]))


def _cmd_plan(args: argparse.Namespace) -> int:
    proposal = _load_json(args.scenarios)
    root = C.repo_root(args.root)
    profile = C.load_profile(root)
    with contextlib.chdir(root):
        repo = _repo_name(args.pr)
    plan = build_plan(profile, repo, args.pr, args.sha, proposal)
    errors = check_plan(plan, _profile_flavors(profile))
    if errors:
        return _fail(errors)
    _print_json(plan)
    return C.OK


def _cmd_plan_check(args: argparse.Namespace) -> int:
    plan = _load_json(args.file)
    profile = C.load_profile(C.repo_root(args.root))
    errors = check_plan(plan, _profile_flavors(profile))
    C.emit({"ok": not errors, "errors": errors}, args.json, _print_check)
    return C.FAIL if errors else C.OK


def _cmd_render_plan(args: argparse.Namespace) -> int:
    plan = _load_json(args.file)
    errors = check_plan(plan)
    if errors:
        return _fail(errors)
    markdown = render_plan(plan)
    C.emit({"markdown": markdown}, args.json, lambda r: print(r["markdown"], end=""))
    return C.OK


def _cmd_extract(args: argparse.Namespace) -> int:
    with contextlib.chdir(C.repo_root(args.root)):
        plan, why = extract(args.pr)
    if plan is None:
        return _fail([why])
    _print_json(plan)
    return C.OK


def _sha(value: str) -> str:
    if not _SHA_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"not a full 40-character commit sha: {value}")
    return value


def _common_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    return p


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify.py", description="In-game verification plans.", parents=[_common_parser()]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_plan = sub.add_parser("plan", parents=[_common_parser()])
    p_plan.add_argument("--pr", type=int, required=True)
    p_plan.add_argument("--sha", type=_sha, required=True)
    p_plan.add_argument("--scenarios", type=Path, required=True)
    p_plan.set_defaults(func=_cmd_plan)
    for name, func in (("plan-check", _cmd_plan_check), ("render-plan", _cmd_render_plan)):
        p = sub.add_parser(name, parents=[_common_parser()])
        p.add_argument("file", type=Path)
        p.set_defaults(func=func)
    p_ex = sub.add_parser("extract", parents=[_common_parser()])
    p_ex.add_argument("--pr", type=int, required=True)
    p_ex.set_defaults(func=_cmd_extract)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.root = getattr(args, "root", None)
    args.json = getattr(args, "json", False)
    try:
        return args.func(args)
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        return C.FAIL


if __name__ == "__main__":
    sys.exit(main())
