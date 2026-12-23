# /// script
# requires-python = ">=3.12"
# ///
"""Classify and resolve the two mechanical merge conflicts: ``trial``, ``start``, ``resolve``.

Known classes: ``locale-next`` (hunks only inside ``--#region next`` of a locale
``enUS.lua``) and ``toc-interface`` (hunks only on ``## Interface`` lines of a ``.toc``).
Everything else is ``other`` and is never touched.
Exit codes: 0 ok, 1 fail (an ``other`` file, or nothing safe to do), 2 usage.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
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


def _parse(text: str, eol: str = "\n") -> list | None:
    """Split *text* into ``("text", line)`` and ``("hunk", ours, base, theirs)`` parts.

    Lines have no newline. ``base`` is None unless the hunk has a diff3 section.
    Returns None when the markers are malformed.
    """
    parts: list = []
    lines = text.split(eol)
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


def _union_locale(ours: list[str], theirs: list[str]) -> list[str] | None:
    keyed: dict[str, str] = {}
    out: list[str] = []
    for side in (ours, theirs):
        for line in side:
            m = _KEY_RE.match(line)
            if not m:
                return None
            if m.group(1) in keyed:
                if keyed[m.group(1)] != line:
                    return None  # same key, different text: an owner decision
                continue
            keyed[m.group(1)] = line
            out.append(line)
    return out


def _union_toc(ours: list[str], theirs: list[str]) -> list[str] | None:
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


def _lines(text: str) -> list[str]:
    return re.split(r"\r?\n", text)


def _next_keys(text: str) -> set[str]:
    keys: set[str] = set()
    in_next = False
    for line in _lines(text):
        m = _REGION_RE.match(line)
        if m:
            in_next = m.group(1) == "next"
        elif _ENDREGION_RE.match(line):
            in_next = False
        elif in_next and (k := _KEY_RE.match(line)):
            keys.add(k.group(1))
    return keys


def _interface_numbers(text: str) -> dict[str, set[int]]:
    found: dict[str, set[int]] = {}
    for line in _lines(text):
        if m := _IFACE_RE.match(line):
            found.setdefault(m.group(1), set()).update(int(n) for n in m.group(2).split(","))
    return found


def _nothing_dropped(klass: str, base: str, ours: str, theirs: str) -> bool:
    """False when one side removed what the other kept: a union would bring it back."""
    if klass == LOCALE_NEXT:
        gone = _next_keys(base)
        return not (gone - _next_keys(ours) or gone - _next_keys(theirs))
    b, o, t = (_interface_numbers(x) for x in (base, ours, theirs))
    return all(
        b.get(name, set()) - o.get(name, set()) == b.get(name, set()) - t.get(name, set())
        for name in set(b) | set(o) | set(t)
    )


def resolve_bytes(
    path: str, merged: bytes, base: bytes | None, ours: bytes | None, theirs: bytes | None
) -> tuple[str, bytes | None]:
    """Return ``(class, resolved bytes)``; the bytes are None unless the class is known.

    *merged* is the file with conflict markers; *base*, *ours* and *theirs* are its
    three sides (None when a side has no such file). Anything that cannot be decided
    safely is ``other``.
    """
    if _LOCALE_PATH_RE.search(path):
        klass, union = LOCALE_NEXT, _union_locale
    elif path.endswith(".toc"):
        klass, union = TOC_INTERFACE, _union_toc
    else:
        return OTHER, None
    if ours is None or theirs is None:
        return OTHER, None
    try:
        text = merged.decode("utf-8")
        side_text = [b.decode("utf-8") if b is not None else "" for b in (base, ours, theirs)]
    except UnicodeDecodeError:
        return OTHER, None
    crlf = text.count("\r\n")
    if crlf and crlf != text.count("\n"):
        return OTHER, None  # mixed line endings
    eol = "\r\n" if crlf else "\n"
    parts = _parse(text, eol)
    if parts is None or not any(p[0] == "hunk" for p in parts):
        return OTHER, None
    if not _nothing_dropped(klass, *side_text):
        return OTHER, None
    outside = {m.group(1) for p in parts if p[0] == "text" and (m := _KEY_RE.match(p[1]))}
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
        merged_lines = union(part[1], part[3])
        if merged_lines is None:
            return OTHER, None
        if klass == LOCALE_NEXT and any(_KEY_RE.match(x).group(1) in outside for x in merged_lines):
            return OTHER, None  # the key is already in the file: a union would repeat it
        out.extend(merged_lines)
    if klass == LOCALE_NEXT and in_next:
        return OTHER, None  # the region never closed: not the shape we know
    if len(parts) > 1 and parts[-2][0] == "hunk" and parts[-1] == ("text", ""):
        # The markers end in a newline whether or not the sides did.
        ends = {side.endswith("\n") for side in side_text[1:]}
        if len(ends) > 1:
            return OTHER, None
        if ends == {False}:
            out.pop()
    return klass, eol.join(out).encode("utf-8")


def _fail(msg: str) -> int:
    print(msg, file=sys.stderr)
    return C.FAIL


def _git_bytes(root: Path, *args: str) -> bytes | None:
    proc = subprocess.run(["git", *args], cwd=str(root), capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


def _text(obj: dict) -> None:
    if obj["clean"]:
        print("clean: no conflicts")
    for row in obj["files"]:
        print(f"{row['class']}\t{row['path']}")


def cmd_trial(args, root: Path) -> int:
    info = _gh.pr(args.pr)
    if info["isFork"]:
        return _fail(f"PR #{args.pr} is from a fork; its code is not merged here")
    base, head = f"origin/{info['baseRef']}", f"origin/{info['headRef']}"
    # The head first, so "ours" is the PR branch as in a merge run inside it.
    proc = subprocess.run(
        ["git", "merge-tree", "--write-tree", "-z", head, base], cwd=str(root), capture_output=True
    )
    if proc.returncode == 0:
        C.emit({"clean": True, "files": []}, args.json, _text)
        return C.OK
    if proc.returncode != 1:
        return _fail(f"git merge-tree failed: {proc.stderr.decode(errors='replace').strip()}")
    fields = proc.stdout.split(b"\0")
    tree = fields[0].decode()
    stages: dict[str, dict[int, str]] = {}
    for entry in fields[1:]:
        if not entry:
            break
        meta, _, name = entry.partition(b"\t")
        _, oid, stage = meta.decode().split(" ")
        stages.setdefault(name.decode("utf-8", "surrogateescape"), {})[int(stage)] = oid
    rows = []
    for name in sorted(stages):
        sides = [_git_bytes(root, "cat-file", "blob", stages[name][n]) if n in stages[name] else None for n in (1, 2, 3)]
        merged = _git_bytes(root, "cat-file", "blob", f"{tree}:{name}")
        klass = OTHER if merged is None else resolve_bytes(name, merged, *sides)[0]
        rows.append({"path": name, "class": klass})
    C.emit({"clean": False, "files": rows}, args.json, _text)
    return C.OK


def _on_pr_branch(args, root: Path) -> dict | None:
    info = _gh.pr(args.pr)
    branch = C.git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    if branch != info["headRef"]:
        print(f"checked out {branch or 'no branch'}, not PR #{args.pr}'s branch {info['headRef']}", file=sys.stderr)
        return None
    return info


def cmd_start(args, root: Path) -> int:
    info = _on_pr_branch(args, root)
    if info is None:
        return C.FAIL
    if info["isFork"]:
        return _fail(f"PR #{args.pr} is from a fork; its code is not merged here")
    if C.git("status", "--porcelain", cwd=root):
        return _fail("the working tree is not clean")
    merged = C.run(["git", "merge", "--no-commit", "--no-ff", f"origin/{info['baseRef']}"], cwd=root)
    started = C.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=root).returncode == 0
    if merged.returncode == 0 and not started:
        print("already up to date; nothing to resolve")
        return C.OK
    if merged.returncode not in (0, 1) or not started:
        return _fail(f"git merge did not start: {merged.stderr.strip() or merged.stdout.strip()}")
    print("merged cleanly; nothing to resolve" if merged.returncode == 0 else "merge left conflicts")
    return C.OK


def cmd_resolve(args, root: Path) -> int:
    if _on_pr_branch(args, root) is None:
        return C.FAIL
    if C.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=root).returncode != 0:
        return _fail("no merge in progress; run conflicts.py start first")
    listed = C.run(["git", "diff", "--name-only", "--diff-filter=U", "-z"], cwd=root).stdout
    paths = [p for p in listed.split("\0") if p]
    if not paths:
        print("no conflicts to resolve")
        return C.OK
    resolved: dict[str, bytes] = {}
    refused: list[str] = []
    for path in paths:
        file = root / path
        new = None
        if file.is_file():
            sides = [_git_bytes(root, "show", f":{n}:{path}") for n in (1, 2, 3)]
            new = resolve_bytes(path, file.read_bytes(), *sides)[1]
        if new is None:
            refused.append(path)
        else:
            resolved[path] = new
    if refused:
        return _fail("not a known conflict, nothing changed:\n" + "\n".join(refused))
    for path, new in resolved.items():
        (root / path).write_bytes(new)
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
    for name in ("trial", "start", "resolve"):
        sub.add_parser(name, parents=[common])
    args = parser.parse_args(argv)
    args.json = getattr(args, "json", False)
    root = getattr(args, "root", None)
    root = root.resolve() if root else C.repo_root(Path.cwd())
    os.chdir(root)  # gh resolves the repository from the current directory
    try:
        return {"trial": cmd_trial, "start": cmd_start, "resolve": cmd_resolve}[args.command](args, root)
    except _gh.GhError as exc:
        return _fail(str(exc))


if __name__ == "__main__":
    sys.exit(main())
