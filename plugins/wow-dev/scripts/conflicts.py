# /// script
# requires-python = ">=3.12"
# ///
"""Classify and resolve the two mechanical merge conflicts: ``trial``, ``resolve``.

Known classes: ``locale-next`` (hunks only inside ``--#region next`` of a locale
``enUS.lua``) and ``toc-interface`` (hunks only on ``## Interface`` lines of a ``.toc``).
Everything else is ``other`` and is never touched.
Exit codes: 0 ok, 1 fail (an ``other`` file, or nothing safe to do), 2 usage.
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

LOCALE_NEXT = "locale-next"
TOC_INTERFACE = "toc-interface"
OTHER = "other"

_LOCALE_PATH_RE = re.compile(r"(?:^|/)locale/enUS\.lua\Z")
_REGION_RE = re.compile(r"^\s*--#region\s+(.*\S)\s*$")
_ENDREGION_RE = re.compile(r"^\s*--#endregion\s*$")
_KEY_RE = re.compile(r'^\s*L\[\s*("(?:[^"\\]|\\.)*")\s*\]\s*=')
_IFACE_RE = re.compile(r"^(## Interface(?:-[A-Za-z]+)?):[ \t]*(\d+(?:[ \t]*,[ \t]*\d+)*)[ \t]*$")


def _parse(text: str) -> list | None:
    """Split *text* into ``("text", line)`` and ``("hunk", ours, base, theirs)`` parts.

    Lines have no newline. ``base`` is None unless the hunk has a diff3 section.
    Returns None when the markers are malformed.
    """
    parts: list = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("<<<<<<< "):
            parts.append(("text", line))
            i += 1
            continue
        ours: list[str] = []
        base: list[str] | None = None
        theirs: list[str] = []
        side = ours
        i += 1
        while i < len(lines) and not lines[i].startswith(">>>>>>> "):
            cur = lines[i]
            if cur.startswith("||||||| ") and side is ours:
                base = side = []
            elif cur == "=======" and side is not theirs:
                side = theirs
            elif cur.startswith(("<<<<<<< ", "||||||| ")):
                return None
            else:
                side.append(cur)
            i += 1
        if i >= len(lines) or side is not theirs:
            return None
        parts.append(("hunk", ours, base, theirs))
        i += 1
    return parts


def _union_locale(ours: list[str], base: list[str] | None, theirs: list[str]) -> list[str] | None:
    keyed: dict[str, str] = {}
    out: list[str] = []
    sides = []
    for side in (ours, theirs):
        names = []
        for line in side:
            m = _KEY_RE.match(line)
            if not m:
                return None
            names.append(m.group(1))
        sides.append(names)
    if base is not None:
        gone = {m.group(1) for m in map(_KEY_RE.match, base) if m}
        if len(gone) != len(base) or any(not gone <= set(names) for names in sides):
            return None
    for side, names in zip((ours, theirs), sides):
        for line, name in zip(side, names):
            if name in keyed:
                if keyed[name] != line:
                    return None  # same key, different text: an owner decision
                continue
            keyed[name] = line
            out.append(line)
    return out


def _union_toc(ours: list[str], base: list[str] | None, theirs: list[str]) -> list[str] | None:
    sides = []
    for side in (ours, theirs):
        rows = [_IFACE_RE.match(line) for line in side]
        if not rows or not all(rows):
            return None
        sides.append([(m.group(1), {int(n) for n in m.group(2).split(",")}) for m in rows])
    if [k for k, _ in sides[0]] != [k for k, _ in sides[1]]:
        return None
    return [
        f"{key}: {', '.join(map(str, sorted(a | b)))}"
        for (key, a), (_, b) in zip(*sides)
    ]


def resolve_text(path: str, text: str) -> tuple[str, str | None]:
    """Return ``(class, resolved text)``; the text is None unless the class is known."""
    parts = _parse(text)
    if parts is None or not any(p[0] == "hunk" for p in parts):
        return OTHER, None
    if _LOCALE_PATH_RE.search(path):
        klass, union = LOCALE_NEXT, _union_locale
    elif path.endswith(".toc"):
        klass, union = TOC_INTERFACE, _union_toc
    else:
        return OTHER, None
    out: list[str] = []
    in_next = False
    for part in parts:
        if part[0] == "text":
            line = part[1]
            m = _REGION_RE.match(line)
            if m:
                in_next = m.group(1) == "next"
            elif _ENDREGION_RE.match(line):
                in_next = False
            out.append(line)
            continue
        if klass == LOCALE_NEXT and not in_next:
            return OTHER, None
        merged = union(part[1], part[2], part[3])
        if merged is None:
            return OTHER, None
        out.extend(merged)
    if klass == LOCALE_NEXT and in_next:
        return OTHER, None  # the region never closed: not the shape we know
    return klass, "\n".join(out)


def _fail(msg: str) -> int:
    print(msg, file=sys.stderr)
    return C.FAIL


def _classify_all(blobs: dict[str, str | None]) -> list[dict]:
    rows = []
    for path in sorted(blobs):
        text = blobs[path]
        rows.append({"path": path, "class": OTHER if text is None else resolve_text(path, text)[0]})
    return rows


def cmd_trial(args, root: Path) -> int:
    info = _gh.pr(args.pr)
    if info["isFork"]:
        return _fail(f"PR #{args.pr} is from a fork; its code is not merged here")
    base, head = f"origin/{info['baseRef']}", f"origin/{info['headRef']}"
    proc = C.run(["git", "merge-tree", "--write-tree", "--name-only", "-z", base, head], cwd=root)
    if proc.returncode == 0:
        C.emit({"clean": True, "files": []}, args.json, _text)
        return C.OK
    if proc.returncode != 1:
        return _fail(f"git merge-tree failed: {proc.stderr.strip() or proc.stdout.strip()}")
    fields = proc.stdout.split("\0")
    tree, names = fields[0], []
    for name in fields[1:]:
        if not name:
            break
        names.append(name)
    blobs: dict[str, str | None] = {}
    for name in names:
        shown = C.run(["git", "show", f"{tree}:{name}"], cwd=root)
        blobs[name] = shown.stdout if shown.returncode == 0 else None
    C.emit({"clean": False, "files": _classify_all(blobs)}, args.json, _text)
    return C.OK


def _text(obj: dict) -> None:
    if obj["clean"]:
        print("clean: no conflicts")
    for row in obj["files"]:
        print(f"{row['class']}\t{row['path']}")


def cmd_resolve(args, root: Path) -> int:
    info = _gh.pr(args.pr)
    branch = C.git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    if branch != info["headRef"]:
        return _fail(f"checked out {branch or 'no branch'}, not PR #{args.pr}'s branch {info['headRef']}")
    if C.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=root).returncode != 0:
        return _fail("no merge in progress; run git merge origin/<base> first")
    listed = C.run(["git", "diff", "--name-only", "--diff-filter=U", "-z"], cwd=root).stdout
    paths = [p for p in listed.split("\0") if p]
    if not paths:
        print("no conflicts to resolve")
        return C.OK
    resolved: dict[str, str] = {}
    refused: list[str] = []
    for path in paths:
        file = root / path
        text = file.read_text(encoding="utf-8") if file.is_file() else None
        klass, new = (OTHER, None) if text is None else resolve_text(path, text)
        if new is None:
            refused.append(path)
        else:
            resolved[path] = new
    if refused:
        return _fail("not a known conflict, nothing changed:\n" + "\n".join(refused))
    for path, new in resolved.items():
        (root / path).write_text(new, encoding="utf-8")
        added = C.run(["git", "add", "--", path], cwd=root)
        if added.returncode != 0:
            return _fail(f"git add {path} failed: {added.stderr.strip()}")
    C.emit({"resolved": sorted(resolved)}, args.json, lambda o: print("\n".join(f"resolved\t{p}" for p in o["resolved"])))
    return C.OK


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--pr", type=int, required=True)
    common.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    parser = argparse.ArgumentParser(prog="conflicts.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("trial", parents=[common])
    sub.add_parser("resolve", parents=[common])
    args = parser.parse_args(argv)
    args.json = getattr(args, "json", False)
    root = getattr(args, "root", None)
    root = root.resolve() if root else C.repo_root(Path.cwd())
    os.chdir(root)  # gh resolves the repository from the current directory
    try:
        return {"trial": cmd_trial, "resolve": cmd_resolve}[args.command](args, root)
    except _gh.GhError as exc:
        return _fail(str(exc))


if __name__ == "__main__":
    sys.exit(main())
