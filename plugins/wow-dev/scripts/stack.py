# /// script
# requires-python = ">=3.12"
# ///
"""Split a finished branch into stacked PRs: ``commits``, ``build``, ``submit``.

A plan file (JSON) names the units, bottom first:
``{"base","source","sourceSha","units":[{"slug","title","bodyFile","commits":[sha]}]}``.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh
import pr

REMOTE = "origin"
STATE_DIR = "wow-dev-stack"
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
_FOOTER_RE = re.compile(r"Stack created with .{0,120}GitHub Stacks", re.I)
# The whole of what gh stack appends to a body, and nothing else.
_APPENDED_RE = re.compile(r"\s*(?:---\s*)?(?:<sub>)?Stack created with [^\n]{0,120}GitHub Stacks[^\n]*", re.I)
_TEMPLATES = (
    ".github/pull_request_template.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "pull_request_template.md",
    "PULL_REQUEST_TEMPLATE.md",
    "docs/pull_request_template.md",
    "docs/PULL_REQUEST_TEMPLATE.md",
)


def _fail(msg: str) -> None:
    C.die(msg, C.FAIL)


def _git(root: Path, *args: str) -> str:
    proc = C.run(["git", *args], cwd=root)
    if proc.returncode != 0:
        _fail(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.rstrip("\n")


def _resolve(root: Path, ref: str) -> str | None:
    return C.git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=root) or None


def _tree(root: Path, ref: str) -> str:
    return _git(root, "rev-parse", f"{ref}^{{tree}}")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _paths(out: str) -> list[str]:
    """Split ``-z`` output; without it git quotes a non-ASCII name."""
    return [p for p in out.split("\0") if p]


def _state_path(root: Path, source: str) -> Path:
    common = Path(_git(root, "rev-parse", "--git-common-dir"))
    digest = hashlib.sha256(source.encode()).hexdigest()[:8]
    return root / common / STATE_DIR / f"{_slug(source)}-{digest}.json"


def source_commits(root: Path, base: str, source: str, built_on: str | None = None) -> list[str]:
    """The commits *source* adds to ``origin/<base>``, oldest first.

    *built_on* is the base commit a partly submitted stack was built on; with it,
    the source need not contain what the base gained since.
    """
    if base.startswith("-") or C.git("check-ref-format", "--branch", base, cwd=root) != base:
        C.die(f"not a branch name for base: {base}", C.USAGE)
    if source == base:
        _fail(f"the source branch is {base}; give a finished feature branch")
    _git(root, "fetch", "--quiet", REMOTE, base)
    if _resolve(root, f"refs/heads/{source}") is None:
        _fail(f"no local branch {source}")
    upstream = built_on or f"refs/remotes/{REMOTE}/{base}"
    if C.run(["git", "merge-base", "--is-ancestor", upstream, f"refs/heads/{source}"], cwd=root).returncode != 0:
        _fail(f"{source} does not contain the latest {REMOTE}/{base}; rebase it first (this script never rewrites it)")
    span = f"{upstream}..refs/heads/{source}"
    if _git(root, "rev-list", "--merges", span):
        _fail(f"{source} has merge commits; units are built from whole commits, so rebase them away first")
    shas = _git(root, "rev-list", "--reverse", "--topo-order", span).split()
    if not shas:
        _fail(f"{source} has no commits over {REMOTE}/{base}")
    return shas


def _files(root: Path, sha: str) -> list[str]:
    return _paths(_git(root, "diff-tree", "-z", "--no-commit-id", "--name-only", "--no-renames", "-r", sha))


def _subject(root: Path, sha: str) -> str:
    return _git(root, "log", "-1", "--format=%s", sha)


def cmd_commits(args, root: Path) -> int:
    source = args.source or _git(root, "branch", "--show-current")
    if not source:
        _fail("detached HEAD; pass --source <branch>")
    guard_paths = C.load_profile(root)["guardPaths"]
    commits = []
    for sha in source_commits(root, args.base, source):
        files = _files(root, sha)
        m = pr.TITLE_RE.match(_subject(root, sha))
        kind = m.group(1) if m else None
        commits.append(
            {
                "sha": sha,
                "subject": _subject(root, sha),
                "body": _git(root, "log", "-1", "--format=%b", sha).strip(),
                "type": kind,
                "playerFacing": kind in C.PUBLISHING_TYPES if kind else None,
                "packaged": any(pr._is_packaged_path(f, guard_paths) for f in files) if guard_paths else None,
                "files": files,
            }
        )
    result = {
        "base": args.base,
        "source": source,
        "sourceSha": _resolve(root, f"refs/heads/{source}"),
        "commits": commits,
    }

    def _text(obj: dict) -> None:
        print(f"{obj['source']} {obj['sourceSha']} over {obj['base']}")
        for c in obj["commits"]:
            print(f"{c['sha'][:10]} type={c['type']} packaged={c['packaged']} {c['subject']}")
            for f in c["files"]:
                print(f"    {f}")

    C.emit(result, args.json, _text)
    return C.OK


def _template_headings(root: Path) -> list[str]:
    for rel in _TEMPLATES:
        path = root / rel
        if path.is_file():
            text = re.sub(r"<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.S)
            return _headings(text)
    return []


def _headings(text: str) -> list[str]:
    text = pr._FENCE_RE.sub("", text)
    return [line.strip() for line in text.splitlines() if re.match(r"#{1,6}\s", line)]


def _body_errors(body: str, headings: list[str]) -> list[str]:
    errors = list(pr.lint_body(body)["errors"])
    if not body.strip():
        errors.append("the body is empty")
    if _FOOTER_RE.search(body):
        errors.append("the body holds the gh stack footer")
    present = set(_headings(body))
    errors += [f"template heading missing: {h}" for h in headings if h not in present]
    return errors


def load_plan(root: Path, path: Path, resume: dict | None = None) -> dict:
    """The plan with full commit shas and body texts, or exit naming every problem."""
    plan = C.read_json(path)
    if plan is None:
        C.die(f"cannot read a JSON object from {path}", C.USAGE)
    base, source, units = plan.get("base"), plan.get("source"), plan.get("units")
    if not (isinstance(base, str) and isinstance(source, str) and isinstance(units, list)):
        C.die("the plan needs base, source and units", C.USAGE)
    if len(units) < 2:
        _fail("a stack needs two or more units; open one PR with pr.py create instead")
    tip = _resolve(root, f"refs/heads/{source}")
    if resume and base != resume.get("base"):
        _fail(f"this stack was built on {resume.get('base')}, not {base}; use that base, or start over yourself")
    if resume and tip != resume["sourceSha"]:
        _fail(
            f"{source} changed after part of its stack was pushed. To finish that stack, put {source} back at "
            f"{resume['sourceSha']}; to start over, close its PRs and delete its stack/ branches yourself."
        )
    order = source_commits(root, base, source, resume["baseSha"] if resume else None)
    if plan.get("sourceSha") != tip:
        _fail(f"{source} is at {tip}, not the plan's sourceSha; list the commits again and reconfirm the units")

    errors: list[str] = []
    owner: dict[str, str] = {}
    slugs: set[str] = set()
    guard_paths = C.load_profile(root)["guardPaths"]
    headings = _template_headings(root)
    out = []
    for i, unit in enumerate(units, 1):
        if not isinstance(unit, dict):
            C.die(f"unit {i} is not an object", C.USAGE)
        slug, title, commits = unit.get("slug"), unit.get("title"), unit.get("commits")
        if not (isinstance(slug, str) and _SLUG_RE.match(slug)) or slug in slugs:
            errors.append(f"unit {i}: slug must be unique, lowercase letters, digits and dashes")
            slug = f"unit{i}"
        slugs.add(slug)
        if not (isinstance(commits, list) and commits):
            errors.append(f"{slug}: no commits")
            continue
        full = []
        for ref in commits:
            matches = [s for s in order if isinstance(ref, str) and len(ref) >= 7 and s.startswith(ref)]
            if len(matches) != 1:
                errors.append(f"{slug}: {ref} is not one commit of {source}")
            elif matches[0] in owner:
                errors.append(f"{slug}: {ref} is already in {owner[matches[0]]}")
            else:
                owner[matches[0]] = slug
                full.append(matches[0])
        full.sort(key=order.index)

        lint = pr._lint_title(title if isinstance(title, str) else "")
        if not lint["ok"]:
            errors.append(f"{slug}: title: {'; '.join(lint['errors'])}")
        elif lint["type"] in C.PUBLISHING_TYPES and guard_paths:
            if not any(pr._is_packaged_path(f, guard_paths) for s in full for f in _files(root, s)):
                errors.append(f"{slug}: type {lint['type']} publishes, but the unit changes no packaged file")

        body = ""
        body_file = unit.get("bodyFile")
        if not isinstance(body_file, str):
            errors.append(f"{slug}: no bodyFile")
        else:
            try:
                body = (path.parent / body_file).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{slug}: cannot read bodyFile: {exc}")
            else:
                errors += [f"{slug}: {e}" for e in _body_errors(body, headings)]
        out.append({"slug": slug, "title": title, "body": body, "commits": full})

    errors += [f"in no unit: {s[:10]} {_subject(root, s)}" for s in order if s not in owner]
    if errors:
        _fail("\n".join(errors))
    for i, unit in enumerate(out, 1):
        name = _slug(source) or f"src-{hashlib.sha256(source.encode()).hexdigest()[:8]}"
        unit["branch"] = f"stack/{name}/{i:02d}-{unit['slug']}"
    return {"base": base, "source": source, "sourceSha": tip, "order": order, "units": out}


def _grouping(plan: dict) -> list:
    return [[u["branch"], u["commits"]] for u in plan["units"]]


@contextlib.contextmanager
def _scratch_tree(root: Path, start: str) -> Iterator[Path]:
    """A detached worktree of our own, so the user's checkout is never touched."""
    with tempfile.TemporaryDirectory(prefix="wow-dev-stack-") as tmp:
        tree = Path(tmp) / "tree"
        _git(root, "worktree", "add", "--quiet", "--detach", str(tree), start)
        try:
            yield tree
        finally:
            C.run(["git", "worktree", "remove", "--force", str(tree)], cwd=root)


def _conflict(tree: Path, plan: dict, unit: dict, sha: str, applied: set[str], detail: str) -> None:
    clashing = set(_paths(C.git("diff", "-z", "--name-only", "--diff-filter=U", cwd=tree)))
    clashing = clashing or set(_files(tree, sha))
    owner = {s: u["slug"] for u in plan["units"] for s in u["commits"]}
    earlier = plan["order"][: plan["order"].index(sha)]
    needs = [
        f"  {s[:10]} in {owner[s]}: {_subject(tree, s)}"
        for s in earlier
        if s not in applied and clashing & set(_files(tree, s))
    ]
    lines = [
        f"ordering conflict: {sha[:10]} ({_subject(tree, sha)}) in {unit['slug']} does not apply here",
        f"files: {', '.join(sorted(clashing))}",
    ]
    if needs:
        lines += ["earlier commits on the same files that are not below it:", *needs]
    else:
        lines.append(detail)
    lines.append("Reorder or merge the units; nothing was created.")
    _fail("\n".join(lines))


def _apply_units(root: Path, plan: dict) -> list[str]:
    """Cherry-pick each unit onto the one below; return each unit's tip sha."""
    tips: list[str] = []
    applied: set[str] = set()
    with _scratch_tree(root, f"refs/remotes/{REMOTE}/{plan['base']}") as tree:
        for unit in plan["units"]:
            for sha in unit["commits"]:
                proc = C.run(
                    ["git", "-c", "rerere.enabled=false", "cherry-pick", "--allow-empty", sha], cwd=tree
                )
                if proc.returncode != 0:
                    _conflict(tree, plan, unit, sha, applied, proc.stderr.strip())
                applied.add(sha)
            tips.append(_git(tree, "rev-parse", "HEAD"))
    return tips


def _check_tree(root: Path, plan: dict, tip: str) -> None:
    if _tree(root, tip) != _tree(root, plan["sourceSha"]):
        files = _paths(C.git("diff", "-z", "--name-only", plan["sourceSha"], tip, cwd=root))
        _fail(
            f"the stack tip's tree differs from {plan['source']}'s: {', '.join(files)}\n"
            "Nothing was pushed."
        )


def _remote_heads(root: Path, branches: list[str]) -> dict[str, str]:
    out = _git(root, "ls-remote", REMOTE, *[f"refs/heads/{b}" for b in branches])
    return {ref.removeprefix("refs/heads/"): sha for sha, ref in (line.split("\t") for line in out.splitlines())}


def cmd_build(args, root: Path) -> int:
    plan = load_plan(root, args.plan)
    state_path = _state_path(root, plan["source"])
    ours = {b["name"]: b["sha"] for b in (C.read_json(state_path) or {}).get("branches", [])}
    names = [u["branch"] for u in plan["units"]]
    remote = _remote_heads(root, sorted(set(names) | set(ours)))
    if remote:
        _fail(
            f"already on {REMOTE}: {', '.join(sorted(remote))}; this script never rewrites a pushed branch. "
            "Run submit with the same units, or remove that stack yourself first."
        )
    for name in sorted(set(names) | set(ours)):
        at = _resolve(root, f"refs/heads/{name}")
        if at is not None and at != ours.get(name):
            _fail(f"branch {name} exists and was not left there by this script; rename or delete it yourself")

    tips = _apply_units(root, plan)
    _check_tree(root, plan, tips[-1])
    for name in ours:
        if _resolve(root, f"refs/heads/{name}") is not None:
            _git(root, "branch", "--quiet", "-D", name)
    branches = [{"name": n, "sha": s} for n, s in zip(names, tips)]
    # Written first, so a failure among the branches leaves each one recognised as ours.
    C.write_json(
        state_path,
        {
            "grouping": _grouping(plan),
            "sourceSha": plan["sourceSha"],
            "base": plan["base"],
            "baseSha": _resolve(root, f"refs/remotes/{REMOTE}/{plan['base']}"),
            "branches": branches,
            "opened": {},
        },
    )
    for branch in branches:
        _git(root, "branch", "--no-track", branch["name"], branch["sha"])

    def _text(obj: dict) -> None:
        for b in obj["branches"]:
            print(f"{b['sha'][:10]} {b['name']}")
        print("tree check: the stack tip equals the source branch")

    C.emit({"branches": branches, "treeMatches": True}, args.json, _text)
    return C.OK


def _pushed_state(root: Path, path: Path) -> dict | None:
    """The build record of the plan's source, when any of its branches is on the remote."""
    source = (C.read_json(path) or {}).get("source")
    state = C.read_json(_state_path(root, source)) if isinstance(source, str) else None
    if not state or not state.get("branches"):
        return None
    remote = _remote_heads(root, [b["name"] for b in state["branches"]])
    return state if any(remote.get(b["name"]) == b["sha"] for b in state["branches"]) else None


def _built(root: Path, plan: dict) -> dict:
    state = C.read_json(_state_path(root, plan["source"]))
    if not state or state.get("grouping") != _grouping(plan) or state.get("sourceSha") != plan["sourceSha"]:
        _fail("no build matches this plan; run build first")
    for branch in state["branches"]:
        if _resolve(root, f"refs/heads/{branch['name']}") != branch["sha"]:
            _fail(f"branch {branch['name']} is not where build left it; nothing was pushed")
    _check_tree(root, plan, state["branches"][-1]["sha"])
    return state


def _push(root: Path, branches: list[dict]) -> None:
    remote = _remote_heads(root, [b["name"] for b in branches])
    for branch in branches:
        if remote.get(branch["name"], branch["sha"]) != branch["sha"]:
            _fail(f"{REMOTE}/{branch['name']} exists at another commit; nothing was pushed")
    missing = [f"{b['sha']}:refs/heads/{b['name']}" for b in branches if b["name"] not in remote]
    if missing:
        # No force flag: a ref that appeared meanwhile and is not behind ours rejects the whole push.
        # The user's push config must not add tags or submodule commits.
        _git(root, "push", "--quiet", "--atomic", "--no-follow-tags", "--recurse-submodules=no", REMOTE, *missing)


def _same_text(a: str, b: str) -> bool:
    def norm(text: str) -> str:
        return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").split("\n")).strip()

    return norm(a) == norm(b)


def _differences(seen: dict, unit: dict, base: str, sha: str) -> list[str]:
    checks = {
        "title": seen["title"] == unit["title"],
        "body": _same_text(seen["body"], unit["body"]),
        "base": seen["baseRefName"] == base,
        "head": seen["headRefOid"] == sha,
    }
    return [name for name, ok in checks.items() if not ok]


def _only_footer_added(seen: dict, unit: dict) -> bool:
    body, planned = (t.replace("\r\n", "\n").strip() for t in (seen["body"], unit["body"]))
    return body.startswith(planned) and bool(_APPENDED_RE.fullmatch(body[len(planned) :]))


def _report(number: int, names: list[str]) -> str:
    return f"#{number}: {', '.join(names)} differ from the plan; not edited"


def _pr_to_adopt(plan: dict, unit: dict, branch: dict, base: str, ours: int | None) -> int | None:
    """The open PR to reuse for *branch*, None to open one, or exit when neither is safe."""
    name, sha = branch["name"], branch["sha"]
    # A fork's branch of the same name is not this one.
    found = [p for p in _gh.prs_for_head(name) if not p.get("isCrossRepository")]
    opened = [p for p in found if p["state"] == "OPEN"]
    opened = [p for p in opened if p["number"] == ours] or opened
    if not opened:
        merged = [f"#{p['number']}" for p in found if p["state"] == "MERGED" and p["headRefOid"] == sha]
        if merged:
            _fail(f"{', '.join(merged)} already merged {name} at this commit; nothing was pushed")
        return None
    if len(opened) > 1:
        _fail(f"{name} has several open PRs: {', '.join(f'#{p['number']}' for p in opened)}; nothing was pushed")
    number = opened[0]["number"]
    seen = _gh.pr_text(number)
    differs = _differences(seen, unit, base, sha)
    if number == ours and differs == ["body"] and _only_footer_added(seen, unit):
        differs = []
    if differs:
        _fail(
            f"{_report(number, differs)}. Nothing was pushed.\n"
            "Change the PR or the plan so they agree, then run submit again."
        )
    return number


def _stack_of(numbers: list[int]) -> dict | None:
    """The one open stack holding exactly *numbers* bottom first, or None."""
    stacks = [s for s in _gh.stacks_for_pr(numbers[0]) if s.get("open")]
    for stack in stacks:
        if [p["number"] for p in stack.get("pull_requests", [])] == numbers:
            return stack
    return None


def cmd_submit(args, root: Path) -> int:
    resume = _pushed_state(root, args.plan)
    plan = load_plan(root, args.plan, resume)
    state = _built(root, plan)
    branches = state["branches"]
    opened: dict[str, int] = state.setdefault("opened", {})
    bases = [plan["base"], *[b["name"] for b in branches[:-1]]]
    rows = list(zip(plan["units"], branches, bases))
    numbers: list[int] = []
    try:
        # Everything that can refuse does so before the push.
        try:
            _gh.stack_check()
        except _gh.GhError as exc:
            _fail(f"gh stack link is not available; install github/gh-stack. Nothing was pushed.\n{exc}")
        adopt = [_pr_to_adopt(plan, u, b, base, opened.get(b["name"])) for u, b, base in rows]
        _push(root, branches)
        created: list[int] = []
        for (unit, branch, base), number in zip(rows, adopt):
            if number is None:
                number = _gh.create_pr(branch["name"], base, unit["title"], unit["body"])
                created.append(number)
                opened[branch["name"]] = number
                C.write_json(_state_path(root, plan["source"]), state)
            numbers.append(number)

        link_error = ""
        if _stack_of(numbers) is None:
            try:
                _gh.stack_link(numbers, plan["base"])
            except _gh.GhError as exc:
                link_error = str(exc)
        stack = _stack_of(numbers)
        if stack is None:
            listed = " ".join(f"#{n}" for n in numbers)
            _fail(
                f"the PRs {listed} are open, but GitHub shows no stack of them in that order. {link_error}\n"
                "Run submit again; it reuses these PRs."
            )

        # gh stack can append its footer to a body. Only that, and only on a PR
        # opened here, is undone; anything else is reported.
        problems: list[str] = []
        for number, (unit, branch, base) in zip(numbers, rows):
            ours = opened.get(branch["name"]) == number
            seen = _gh.pr_text(number)
            differs = _differences(seen, unit, base, branch["sha"])
            if ours and differs == ["body"] and _only_footer_added(seen, unit):
                _gh.set_body(number, unit["body"])
                seen = _gh.pr_text(number)
                differs = _differences(seen, unit, base, branch["sha"])
            if number in created and seen["isDraft"] is not True:
                differs.append("draft state")
            if differs:
                problems.append(_report(number, differs))
    except _gh.GhError as exc:
        listed = " ".join(f"#{n}" for n in numbers) or "none"
        _fail(f"{exc}\nPRs so far: {listed}. Run submit again; it reuses them.")
    if problems:
        _fail("\n".join(problems))
    result = {"stack": stack["number"], "prs": numbers}

    def _text(obj: dict) -> None:
        print(f"stack #{obj['stack']} verified: {' '.join(f'#{n}' for n in obj['prs'])} (bottom first)")

    C.emit(result, args.json, _text)
    return C.OK


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    parser = argparse.ArgumentParser(prog="stack.py", description=__doc__.splitlines()[0], parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)
    p_co = sub.add_parser("commits", parents=[common])
    p_co.add_argument("--base", default="main")
    p_co.add_argument("--source", help="default: the current branch")
    for name in ("build", "submit"):
        sub.add_parser(name, parents=[common]).add_argument("--plan", required=True, type=Path)
    args = parser.parse_args(argv)
    args.json = getattr(args, "json", False)
    root = getattr(args, "root", None)
    root = root.resolve() if root else C.repo_root(Path.cwd())
    if getattr(args, "plan", None):
        args.plan = args.plan.resolve()
    os.chdir(root)  # gh resolves the repository from the current directory
    return {"commits": cmd_commits, "build": cmd_build, "submit": cmd_submit}[args.command](args, root)


if __name__ == "__main__":
    sys.exit(main())
