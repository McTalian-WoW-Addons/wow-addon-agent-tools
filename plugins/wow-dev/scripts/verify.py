# /// script
# requires-python = ">=3.12"
# ///
"""In-game verification: plans (assemble, check, render, read back) and their record.

``plan`` turns proposer output (``{"scenarios":[...],"flavors":[...],"reason"}``
or a bare scenario array) plus the repo profile into plan JSON, schema 1.
``render-plan`` makes the report section with the plan embedded; ``extract``
reads it from the own live review report.

One own sticky comment per PR (``<!-- wow-dev:verify -->``) holds the plan and
the results. ``post`` creates or updates it (without ``--plan``: refreshes its
stale marker) and ``show`` reads it against the current head.

``record`` writes to the PR: that comment, with a table per commit, the
``wow-dev/in-game`` status on the graded commit, the ``verify:*`` label and a
one-line link in the body. It takes the plan, ``deck.py check --json`` outputs
and the person's answers for the scenarios no script grades.
Exit codes: 0 ok (``record``: whatever state it recorded), 1 fail (invalid plan,
no plan found, unreadable record comment, gh error), 2 usage (``record``: bad
input file, or a commit that is not the PR head without ``--allow-old``).
"""

import argparse
import collections
import contextlib
import hashlib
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


# A step the proposer already numbered ("1. Exit", "2) Open"); the list numbers it again.
_NUMBER_RE = re.compile(r"^\s*\d+[.)]\s+")


def _evidence(s: dict) -> str:
    if s["kind"] == "scripted":
        return f"{_cell(s['suite'])}: " + "; ".join(_code(c) for c in s["cases"])
    if s["kind"] == "proposed":
        step = s["suggestedStep"]
        cases = "; ".join(_code(a) for a in step["assertions"])
        return f"not graded: proposed step {_code(step['name'])} ({cases})"
    steps = "<br>".join(f"{i}. {_cell(_NUMBER_RE.sub('', step))}" for i, step in enumerate(s["steps"], 1))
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
            f"Run `/wow-dev:flavor-verify --pr {plan['pr']}` (it builds and deploys {sha7}), then per flavor:"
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


def _own_comments(number: int) -> list[dict]:
    """This account's comments, oldest first. Anyone can post a marker; only an
    own comment is read or written."""
    me = _gh.whoami()
    comments = sorted(_gh.issue_comments(number), key=lambda c: (c["createdAt"], c["id"]))
    return [c for c in comments if c["login"] == me]


def _verify_comment(own: list[dict]) -> dict | None:
    return next((c for c in own if _markers.first_line_is(c["body"], "verify")), None)


def _own_comment(number: int) -> dict | None:
    return _verify_comment(_own_comments(number))


def _stored_plan(comment: dict | None, number: int) -> dict | None:
    """The valid plan for this PR held in the verify comment, else None."""
    if comment is None:
        return None
    plan = _markers.parse_json(_plan_section(comment["body"]), "verify-plan")
    if plan is None or check_plan(plan) or plan["pr"] != number:
        return None
    return plan


def extract(number: int) -> tuple[dict | None, str]:
    """``(plan, "")`` from the own verify comment, else from the newest own live
    report (which held the plan before the comment did), else ``(None, why)``."""
    mine = _own_comments(number)
    stored = _stored_plan(_verify_comment(mine), number)
    if stored is not None:
        return stored, ""
    own = [c for c in mine if review.live_report(c) is not None]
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
# record: grade each flavor
# --------------------------------------------------------------------------


def _key(scenario: dict) -> str:
    """Names what a scenario checks, whatever its id or title in a plan."""
    kind = scenario["kind"]
    if kind == "scripted":
        what = [scenario["suite"], scenario["cases"]]
    elif kind == "proposed":
        what = scenario["suggestedStep"]["assertions"]
    else:
        what = scenario["steps"]
    text = json.dumps([kind, what], ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _grade_scenario(scenario: dict, row: dict, built: bool, answer: dict | None) -> dict:
    kind = scenario["kind"]
    note = (answer or {}).get("note") or ""
    found, cases, skipped = None, [0, 0], False
    if kind == "scripted":
        found = next((s for s in row["scenarios"] if s["id"] == scenario["id"]), None)
        # A check graded from other cases says nothing about these.
        if found is not None and (
            found.get("suite") != scenario["suite"] or [c["name"] for c in found["cases"]] != scenario["cases"]
        ):
            found = None
        passed = sum(c["ok"] is True for c in found["cases"]) if found and built else 0
        cases = [passed, len(scenario["cases"])]
        skipped = bool(found) and found["status"] == "skipped"
    if not built:
        result, note = "unverified", "the build is not this commit"
    elif kind == "scripted":
        if found is None:
            result, note = "unverified", "not graded by this check"
        elif found["status"] in ("pass", "fail"):
            result, note = found["status"], ""
        else:
            result, note = "unverified", found["status"]
    elif answer is None or answer["answer"] == "not-checked":
        result = "unverified"
        note = note or ("not checked" if answer else "no answer")
    else:
        result = answer["answer"]
    return {
        "id": scenario["id"], "title": scenario["title"], "kind": kind, "key": _key(scenario),
        "result": result, "note": note, "cases": cases, "skipped": skipped,
    }  # fmt: skip


def _result(flavor: dict) -> str:
    """It passes only on a build of the commit where every suite passed, no error named
    the addon and every scenario was graded by a check or answered by a person."""
    suites = [s[3] for s in flavor["suites"]]
    scenarios = [s["result"] for s in flavor["scenarios"]]
    if flavor["built"] and ("fail" in suites or "fail" in scenarios or flavor["bugs"]):
        return "fail"
    clean = flavor["built"] and flavor["bugs"] == 0 and all(s == "pass" for s in suites)
    return "pass" if clean and scenarios and all(s == "pass" for s in scenarios) else "unverified"


def grade_row(plan: dict, row: dict, sha: str, since: str | None, answers: dict) -> dict:
    """What one ``check`` flavor row observed; ``manual`` from the check is not a pass."""
    # deck.py imports this module.
    import deck

    name, version = row["flavor"], row["installedVersion"]
    built = version is not None and deck.built_from(version, sha)
    flavor = {
        "flavor": name,
        "since": since,
        "build": version,
        "built": built,
        "ok": row["ok"] is True,
        # Facts from another build count neither way.
        "suites": [
            [n, s["successes"], s["failures"], s["status"]] for n, s in row["suites"].items()
        ] if built else [],
        "bugs": row["bugs"] if built else None,
        "scenarios": [
            _grade_scenario(s, row, built, answers.get((s["id"], name)))
            for s in plan["scenarios"]
            if name in s["flavors"]
        ],
        "reasons": row["reasons"],
    }  # fmt: skip
    flavor["result"] = _result(flavor)
    return flavor


def _identity(scenario: dict) -> tuple:
    return scenario["key"], scenario["id"], scenario["title"]


def _match(new: list[dict], stored: list[dict]) -> list[dict | None]:
    """The stored scenario each of *new* continues: the one with its check, id and
    title, else its check alone when just one on each side has that check. Two
    identical checks are never told apart by a guess."""
    exact = {_identity(s): s for s in stored}
    by_key = {s["key"]: s for s in stored}
    new_keys, stored_keys = (collections.Counter(s["key"] for s in rows) for rows in (new, stored))
    return [
        exact.get(_identity(s)) or (by_key.get(s["key"]) if new_keys[s["key"]] == 1 == stored_keys[s["key"]] else None)
        for s in new
    ]


def _combine(old: dict | None, new: dict) -> dict:
    """*new* plus whatever *old* observed on this commit that *new* did not. A failed
    suite or an addon error is cleared only by a check that is ok. What *new* no longer
    covers is ``held``, unshown and uncounted, for a plan that covers it again."""
    if old is None or not old["built"]:
        return new
    out = dict(new)
    if not out["built"]:
        out.update({k: old[k] for k in ("build", "built", "since", "reasons")}, ok=False)
    stored = list({_identity(s): s for s in [*old.get("held", []), *old["scenarios"]]}.values())
    matches = _match(new["scenarios"], stored)
    scenarios = []
    for s, match in zip(new["scenarios"], matches):
        # Without a build nothing was observed, so the stored note and skip stand too.
        kept = match if match and (not new["built"] or match["result"] != "unverified") else None
        if s["result"] == "unverified" and kept:
            s = {**s, **{k: kept[k] for k in ("result", "note", "cases", "skipped")}}
        elif not new["built"]:
            # The row keeps the stored build, so this note cannot blame the build.
            s = {**s, "note": "not observed"}
        scenarios.append(s)
    matched = {_identity(m) for m in matches if m}
    rest = [s for s in stored if _identity(s) not in matched]
    # A newer plan that dropped a failed scenario observed nothing about it, so the
    # failure stands until every current scenario with its check passes. A failure
    # already held is never carried again; only a match brings it back.
    passing = {k: all(s["result"] == "pass" for s in scenarios if s["key"] == k) for k in {s["key"] for s in scenarios}}
    live = {_identity(s) for s in old["scenarios"]}
    kept = [s for s in rest if s["result"] == "fail" and _identity(s) in live and not passing.get(s["key"])]
    scenarios += kept
    held = [s for s in rest if s not in kept]
    if held:
        out["held"] = held
    else:
        out.pop("held", None)
    suites = {s[0]: s for s in out["suites"]}
    for stored in old["suites"]:
        now = suites.get(stored[0])
        unseen = now is None or now[3] not in ("pass", "fail")
        if unseen or (stored[3] == "fail" and now[3] == "pass" and not out["ok"]):
            suites[stored[0]] = stored
    if out["bugs"] is None or (old["bugs"] and not out["bugs"] and not out["ok"]):
        out["bugs"] = old["bugs"]
    out.update(scenarios=scenarios, suites=list(suites.values()))
    out["result"] = _result(out)
    return out


def _state(required: list[str], flavors: list[dict]) -> str:
    results = {f["flavor"]: f["result"] for f in flavors}
    if "fail" in results.values():
        return "failure"
    if required and all(results.get(name) == "pass" for name in required):
        return "success"
    return "pending"


def _merge(previous: dict | None, plan: dict, sha: str, graded: list[dict]) -> dict:
    """The record for *sha*: what was stored, read against this plan, then each of
    *graded* in order, so a retry wins only for what it observed."""
    flavors: dict[str, dict] = {}
    for stored in (previous or {}).get("flavors", []):
        name = stored["flavor"]
        unrun = {
            "flavor": name, "installedVersion": None, "suites": {}, "scenarios": [],
            "bugs": None, "ok": False, "reasons": [],
        }  # fmt: skip
        # One that never saw this commit holds nothing to read again.
        flavors[name] = _combine(stored, grade_row(plan, unrun, sha, None, {})) if stored["built"] else stored
    for new in graded:
        flavors[new["flavor"]] = _combine(flavors.get(new["flavor"]), new)
    required = [f["name"] for f in plan["flavors"] if f["required"]]
    order = [f["name"] for f in plan["flavors"]]
    rows = sorted(flavors.values(), key=lambda f: order.index(f["flavor"]) if f["flavor"] in order else len(order))
    return {"sha": sha, "state": _state(required, rows), "required": required, "flavors": rows}


def _description(record: dict) -> str:
    """The status text. ``review.py act`` keeps any text that is not one of its own two."""
    results = {f["flavor"]: f["result"] for f in record["flavors"]}
    if record["state"] == "failure":
        return review._clip("failed in game: " + ", ".join(n for n, r in results.items() if r == "fail"))
    if record["state"] == "success":
        return review._clip("verified in game: " + ", ".join(record["required"]))
    missing = [n for n in record["required"] if results.get(n) != "pass"]
    return review._clip("not verified yet: " + (", ".join(missing) or "no flavor is required"))


# --------------------------------------------------------------------------
# record: the sticky comment
# --------------------------------------------------------------------------

_RESULT_TEXT = {"pass": "pass", "fail": "**FAIL**", "unverified": "not verified"}
_STATE_TEXT = {"success": "verified", "failure": "failed", "pending": "not verified"}
_RECORD_HEADER = [
    "Flavor", "Build", "Suites pass/fail", "Plan cases", "Skipped", "Errors naming addon",
    "By hand", "Result",
]  # fmt: skip
# GitHub rejects a longer comment body.
_COMMENT_CAP = 65536


def _by_hand(flavor: dict) -> str:
    mine = [s for s in flavor["scenarios"] if s["kind"] != "scripted"]
    if not mine:
        return "—"
    return f"{sum(s['result'] == 'pass' for s in mine)}/{len(mine)} pass"


def _record_row(flavor: dict) -> list[str]:
    build = flavor["build"] or "none"
    if not flavor["built"]:
        build += " (not this commit)"
    suites = "<br>".join(
        _cell(f"{name} {'—' if ok is None else ok}/{'—' if bad is None else bad}")
        + ("" if status in ("pass", "fail") else f" ({status})")
        for name, ok, bad, status in flavor["suites"]
    )
    passed, total = (sum(s["cases"][i] for s in flavor["scenarios"]) for i in (0, 1))
    result = _RESULT_TEXT[flavor["result"]]
    if flavor["result"] == "pass" and all(s["kind"] != "scripted" for s in flavor["scenarios"]):
        result = "pass (by hand only)"
    return [
        _cell(flavor["flavor"]),
        _cell(build),
        suites or "—",
        f"{passed}/{total}" if total else "—",
        str(sum(s["skipped"] for s in flavor["scenarios"])) if total else "—",
        "not checked" if flavor["bugs"] is None else str(flavor["bugs"]),
        _by_hand(flavor),
        result,
    ]


def _record_tables(record: dict) -> list[str]:
    recorded = {f["flavor"] for f in record["flavors"]}
    rows = [_record_row(f) for f in record["flavors"]]
    rows += [
        [_cell(name), *["—"] * (len(_RECORD_HEADER) - 2), "not verified"]
        for name in record["required"]
        if name not in recorded
    ]
    lines = _table(_RECORD_HEADER, rows)
    scenarios = []
    for flavor in record["flavors"]:
        for s in flavor["scenarios"]:
            how = "saved results" if s["kind"] == "scripted" else "owner's answer"
            evidence = f" ({how})" if s["result"] != "unverified" else ""
            scenarios.append(
                [
                    _cell(s["id"]), _cell(s["title"]), s["kind"], _cell(flavor["flavor"]),
                    _RESULT_TEXT[s["result"]] + evidence, _cell(s["note"]) or "—",
                ]  # fmt: skip
            )
    if scenarios:
        lines += ["", *_table(["ID", "Scenario", "Kind", "Flavor", "Result", "Note"], scenarios)]
    reasons = [f"- {f['flavor']}: {_cell(r)}" for f in record["flavors"] for r in f["reasons"]]
    if reasons:
        lines += ["", "What the check reported:", "", *reasons]
    return lines


def _safe(value: object) -> object:
    """*value* without ``-->``, which would end the hidden block early."""
    if isinstance(value, str):
        while "-->" in value:
            value = value.replace("-->", "->")
        return value
    if isinstance(value, list):
        return [_safe(v) for v in value]
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items()}
    return value


def render_record(records: list[dict], head: str, plan: dict | None = None) -> str:
    """The comment body: *records*, the one shown open first, then *plan*."""
    sha = records[0]["sha"] if records else plan["sha"]
    sha7, stale = sha[:7], sha != head
    state = _STATE_TEXT[records[0]["state"]] if records else _STATE_TEXT["pending"]
    title = f"## In-game verification — {sha7}: {state}{' (stale)' if stale else ''}"
    lines = [_markers.render("verify"), title, ""]
    if stale:
        lines.append(f"**Stale:** the head is now {head[:7]}, which has no result.")
    elif records:
        lines.append(f"Applies to {sha7} only; a later push needs a new record.")
    else:
        lines.append(f"No result yet for {sha7}.")
    if records:
        lines += ["", *_record_tables(records[0])]
    for record in records[1:]:
        summary = f"{record['sha'][:7]} — {_STATE_TEXT[record['state']]}"
        lines += ["", f"<details><summary>{summary}</summary>", "", *_record_tables(record), "", "</details>"]
    if plan is not None:
        lines += ["", render_plan(plan).rstrip("\n")]
    lines += ["", _markers.render_json("verify-result", {"schema": SCHEMA, "records": records})]
    return "\n".join(lines) + "\n"


def _stored_records(comment: dict) -> list[dict]:
    data = _markers.parse_json(comment["body"], "verify-result")
    if not isinstance(data, dict) or not isinstance(data.get("records"), list):
        C.die(f"cannot read the record in {comment['url']}; delete that comment to start over", C.FAIL)
    return data["records"]


def _refuse_split_record(number: int, sha: str) -> None:
    """Stop when another account's comment holds the record of *sha*. Its status names
    it, and only someone with write access can set one."""
    url = next(
        (s["targetUrl"] for s in _gh.statuses(sha) if s["context"] == review.IN_GAME_CONTEXT), None
    )
    me = _gh.whoami()
    for c in _gh.issue_comments(number):
        if c["url"] == url and c["login"] != me and _markers.first_line_is(c["body"], "verify"):
            C.die(f"{sha[:7]} was recorded by {c['login']} in {url}; run as that account or delete it", C.FAIL)


def _save(number: int, own: dict | None, records: list[dict], head: str, plan: dict | None, sha: str) -> str:
    """Write the one verify comment, dropping the oldest other records to fit."""
    # The head's record stays on top when an older commit is written late.
    records.sort(key=lambda r: r["sha"] != head)
    keep = {head, sha}
    body = render_record(records, head, plan)
    while len(body) > _COMMENT_CAP:
        older = [i for i, r in enumerate(records) if r["sha"] not in keep]
        if not older:
            C.die("the record is too long for a comment; shorten the notes", C.FAIL)
        del records[older[-1]]
        body = render_record(records, head, plan)
    written = _gh.update_comment(own["id"], body) if own else _gh.create_comment(number, body)
    return written["url"]


def _shown_plan(new: dict | None, stored: dict | None, head: str) -> dict | None:
    """*new*, unless it is for an older commit and the stored one is for the head."""
    if new is None or (stored is not None and stored["sha"] == head != new["sha"]):
        return stored
    return new


def _write_record(number: int, head: str, plan: dict, sha: str, graded: list[dict], shown: dict) -> tuple[str, dict]:
    own = _own_comment(number)
    old = _stored_records(own) if own else []
    record = _safe(_merge(next((r for r in old if r["sha"] == sha), None), plan, sha, graded))
    records = [record, *(r for r in old if r["sha"] != sha)]
    url = _save(number, own, records, head, _shown_plan(shown, _stored_plan(own, number), head), sha)
    return url, record


# --------------------------------------------------------------------------
# post, show: the comment without a new result
# --------------------------------------------------------------------------


def post(number: int, plan: dict | None) -> dict:
    """Create or update the verify comment with *plan*; without one, only mark it
    against the current head. A plan with no scenario creates no comment."""
    head = _gh.pr(number)["headSha"]
    own = _own_comment(number)
    stored = _stored_plan(own, number)
    shown = _shown_plan(plan, stored, head)
    out = {"commentUrl": None, "pr": number, "head": head, "sha": (plan or stored or {}).get("sha")}
    out["stale"] = out["sha"] is not None and out["sha"] != head
    if own is None and (shown is None or not shown["scenarios"]):
        return out
    records = _stored_records(own) if own else []
    if not records and shown is None:
        C.die(f"cannot read the record in {own['url']}; delete that comment to start over", C.FAIL)
    if plan is not None:
        # What was observed stays; what it now has to cover is the new plan's.
        records = [_safe(_merge(r, plan, r["sha"], [])) if r["sha"] == plan["sha"] else r for r in records]
    out["commentUrl"] = _save(number, own, records, head, shown, out["sha"])
    record = next((r for r in records if r["sha"] == out["sha"]), None)
    if record:
        _restate(number, record, out["commentUrl"])
    return out


def _decides(record: dict) -> bool:
    """Whether *record* says anything about the in-game status of its commit."""
    return record["state"] == "failure" or bool(record["required"])


def _restate(number: int, record: dict, url: str) -> None:
    """Set the status and label from *record* when the status names this comment.
    Every post does: a repeat is harmless and repairs a write that failed."""
    sha, state = record["sha"], record["state"]
    if any(s["context"] == review.IN_GAME_CONTEXT and s["targetUrl"] == url for s in _gh.statuses(sha)):
        _gh.set_status(sha, review.IN_GAME_CONTEXT, state, _description(record), url)
        _label(number, sha, state)


def show(number: int) -> dict:
    """What the verify comment says about the current head. ``verified`` is true
    only for a successful record of that commit."""
    head = _gh.pr(number)["headSha"]
    own = _own_comment(number)
    plan = _stored_plan(own, number)
    records = _stored_records(own) if own else []
    record = next((r for r in records if r["sha"] == head), records[0] if records else None)
    current = record is not None and record["sha"] == head
    recorded = record["sha"] if record else None
    shown = recorded or (plan["sha"] if plan else None)
    return {
        "commentUrl": own["url"] if own else None,
        "head": head,
        "planSha": plan["sha"] if plan else None,
        "recordedSha": recorded,
        "stale": shown is not None and shown != head,
        "state": record["state"] if current else None,
        "verified": current and record["state"] == "success",
        "required": [f["name"] for f in plan["flavors"] if f["required"]] if plan else [],
        "flavors": [{"flavor": f["flavor"], "result": f["result"]} for f in record["flavors"]] if record else [],
    }


def recorded_status(number: int, sha: str) -> tuple[str, str, str] | None:
    """``(state, description, comment url)`` the verify comment gives *sha*, when
    it has a record of it that decides anything."""
    own = _own_comment(number)
    if own is None:
        return None
    record = next((r for r in _stored_records(own) if r["sha"] == sha), None)
    if record is None or not _decides(record):
        return None
    return record["state"], _description(record), own["url"]


def _link_body(number: int, url: str) -> bool:
    """Keep one link line, pointing at *url*; the rest of the body is the author's."""
    body = _gh.pr(number)["body"]
    marker = _markers.render("verify-link")
    lines = body.splitlines(keepends=True)
    seen = 0
    for i, line in enumerate(lines):
        # The line counts when it adds to the unfenced text.
        count = len(review._unfenced_lines("".join(lines[: i + 1])))
        unfenced, seen = count > seen, count
        if not (unfenced and line.rstrip().endswith(marker)):
            continue
        updated = re.sub(rf"https?://\S+(?=[ \t]*{re.escape(marker)})", lambda _: url, line)
        if updated == line:
            return False
        lines[i] = updated
        _gh.set_body(number, "".join(lines))
        return True
    # The marker ends the line: GitHub does not link a URL on a line that starts with HTML.
    link = f"In-game verification: {url} {marker}"
    new = f"{body.rstrip()}\n\n{link}\n" if body.strip() else f"{link}\n"
    # Inside a fence left open it would be code, and never found again.
    if link not in review._unfenced_lines(new):
        new = f"{link}\n\n{body}"
    _gh.set_body(number, new)
    return True


def _label(number: int, sha: str, state: str) -> dict:
    data = _gh.pr(number)
    # Labels are PR-wide: past a head move they would speak for another commit.
    if data["headSha"] != sha:
        return {"add": [], "remove": []}
    label = review._VERIFY_LABEL[state]
    present = data["labels"]
    add = [] if label in present else [label]
    remove = [n for n in review.VERDICT_LABELS if n.startswith("verify:") and n != label and n in present]
    for name in add:
        _gh.ensure_label(name, *review.VERDICT_LABELS[name])
    _gh.add_labels(number, add)
    for name in remove:
        _gh.remove_label(number, name)
    return {"add": add, "remove": remove}


def record(
    number: int, sha: str, plan: dict, checks: list[dict], answers: dict, allow_old: bool, shown: dict
) -> dict:
    """Record the graded flavors for *sha* on the PR. Safe to run again."""
    head = _gh.pr(number)["headSha"]
    if head != sha and not allow_old:
        C.die(f"{sha[:7]} is not the head of PR #{number} ({head[:7]}); pass --allow-old to record it", C.USAGE)
    _refuse_split_record(number, sha)
    graded = [
        grade_row(plan, row, sha, check["since"], answers) for check in checks for row in check["flavors"]
    ]
    pending = ["comment", "status", "labels", "body link"]
    try:
        url, result = _write_record(number, head, plan, sha, graded, shown)
        pending.remove("comment")
        state = result["state"]
        _gh.set_status(sha, review.IN_GAME_CONTEXT, state, _description(result), url)
        pending.remove("status")
        labels = _label(number, sha, state)
        pending.remove("labels")
        linked = _link_body(number, url)
    except _gh.GhError as exc:
        done = ["comment", "status", "labels"][: 4 - len(pending)]
        C.die(
            f"{exc}\nwritten: {', '.join(done) or 'nothing'}; not written: {', '.join(pending)}. "
            "What is on the PR may disagree: run the same command again.",
            C.FAIL,
        )
    return {
        "commentUrl": url,
        "state": state,
        "status": {"context": review.IN_GAME_CONTEXT, "state": state},
        "labels": labels,
        "bodyLinkUpdated": linked,
    }


# --------------------------------------------------------------------------
# record: inputs
# --------------------------------------------------------------------------

ANSWERS = ("pass", "fail", "not-checked")


def _read_record_plan(path: Path, number: int, sha: str) -> dict:
    plan = _load_json(path)
    errors = check_plan(plan)
    if errors:
        C.die(f"--plan is not a valid verification plan: {'; '.join(errors)}", C.USAGE)
    if (plan["pr"], plan["sha"]) != (number, sha):
        C.die(f"--plan is for PR #{plan['pr']} at {plan['sha']}", C.USAGE)
    if not plan["scenarios"]:
        C.die("--plan has no scenario: there is nothing to record", C.USAGE)
    return plan


def _read_check(path: Path, number: int, sha: str) -> dict:
    check = _load_json(path)
    try:
        graded_for, commit, since = check["pr"], check["sha"], check["since"]
        for row in check["flavors"]:
            _ = (row["flavor"], row["installedVersion"], row["bugs"], row["ok"], list(row["reasons"]))
            _ = [(s["successes"], s["failures"], s["status"]) for s in row["suites"].values()]
            _ = [(s["id"], s["status"], [(c["name"], c["ok"]) for c in s["cases"]]) for s in row["scenarios"]]
    except (KeyError, TypeError, AttributeError):
        C.die(f"{path} is not the output of `deck.py check --json`", C.USAGE)
    if graded_for != number or not isinstance(commit, str) or not commit or not sha.startswith(commit):
        C.die(f"{path} grades PR #{graded_for} at {commit}, not PR #{number} at {sha[:7]}", C.USAGE)
    if not since:
        C.die(f"{path} was graded without --since, so its errors are not those of this run", C.USAGE)
    return check


def _read_answers(paths: list[Path], plan: dict, checked: set[str]) -> dict:
    """``{(scenario, flavor): answer}``; a row that could not apply is an error, not ignored."""
    scenarios = {s["id"]: s for s in plan["scenarios"]}
    answers: dict = {}
    for path in paths:
        data = _load_json(path)
        if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
            C.die('--eyeball must hold {"pr", "sha", "answers": [...]}', C.USAGE)
        # Nobody looked at this build unless the answers say they are for it.
        if (data.get("pr"), data.get("sha")) != (plan["pr"], plan["sha"]):
            C.die(f"{path} answers PR #{data.get('pr')} at {str(data.get('sha'))[:7]}, not this commit", C.USAGE)
        for i, row in enumerate(data["answers"]):
            where = f"{path} answers[{i}]"
            if not isinstance(row, dict) or row.get("answer") not in ANSWERS:
                C.die(f"{where}: answer must be one of: {', '.join(ANSWERS)}", C.USAGE)
            scenario, flavor = scenarios.get(str(row.get("scenario"))), row.get("flavor")
            if scenario is None or flavor not in scenario["flavors"]:
                C.die(f"{where}: the plan has no scenario {row.get('scenario')} on {flavor}", C.USAGE)
            if scenario["kind"] == "scripted":
                C.die(f"{where}: {scenario['id']} is scripted; only its saved results grade it", C.USAGE)
            if flavor not in checked:
                C.die(f"{where}: no --check graded {flavor}, so its build is unknown", C.USAGE)
            if row.get("note") is not None and not isinstance(row["note"], str):
                C.die(f"{where}: note must be a string", C.USAGE)
            if (scenario["id"], flavor) in answers:
                C.die(f"{where}: {scenario['id']} on {flavor} is answered twice", C.USAGE)
            answers[(scenario["id"], flavor)] = row
    return answers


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


def _cmd_record(args: argparse.Namespace) -> int:
    plan = _read_record_plan(args.plan, args.pr, args.sha)
    checks = [_read_check(path, args.pr, args.sha) for path in args.check]
    checked = {row["flavor"] for check in checks for row in check["flavors"]}
    if not checked:
        C.die("--check graded no flavor", C.USAGE)
    answers = _read_answers(args.eyeball, plan, checked)
    root = C.repo_root(args.root)
    with contextlib.chdir(root):
        result = record(args.pr, args.sha, plan, checks, answers, args.allow_old, _public(plan, root))
    _print_json(result)
    return C.OK


def _public(plan: dict, root: Path) -> dict:
    """*plan* as it may be posted: private paths replaced in its prose."""
    # report.py imports this module.
    import report

    return report._clean_plan(plan, str(root))


def _cmd_post(args: argparse.Namespace) -> int:
    root = C.repo_root(args.root)
    plan = None
    if args.plan is not None:
        plan = _load_json(args.plan)
        errors = check_plan(plan)
        if not errors and plan["pr"] != args.pr:
            errors = [f"the plan is for PR #{plan['pr']}"]
        if errors:
            C.die(f"--plan is not a valid verification plan: {'; '.join(errors)}", C.USAGE)
        plan = _public(plan, root)
    with contextlib.chdir(root):
        _print_json(post(args.pr, plan))
    return C.OK


def _cmd_show(args: argparse.Namespace) -> int:
    with contextlib.chdir(C.repo_root(args.root)):
        _print_json(show(args.pr))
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
    p_post = sub.add_parser("post", parents=[_common_parser()])
    p_post.add_argument("--pr", type=int, required=True)
    p_post.add_argument("--plan", type=Path)
    p_post.set_defaults(func=_cmd_post)
    p_show = sub.add_parser("show", parents=[_common_parser()])
    p_show.add_argument("--pr", type=int, required=True)
    p_show.set_defaults(func=_cmd_show)
    p_rec = sub.add_parser("record", parents=[_common_parser()])
    p_rec.add_argument("--pr", type=int, required=True)
    p_rec.add_argument("--sha", type=_sha, required=True)
    p_rec.add_argument("--plan", type=Path, required=True)
    p_rec.add_argument("--check", type=Path, action="append", required=True)
    p_rec.add_argument("--eyeball", type=Path, action="append", default=[])
    p_rec.add_argument("--allow-old", action="store_true")
    p_rec.set_defaults(func=_cmd_record)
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
