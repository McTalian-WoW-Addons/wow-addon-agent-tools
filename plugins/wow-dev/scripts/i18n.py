# /// script
# requires-python = ">=3.12"
# ///
"""Manage `--#region`-versioned `enUS.lua` locale keys.

See docs/contract.md for the profile schema (``localeDir``, ``addons``,
``localeVersionStyle``) this depends on, and PLAN.md §4.2 for the CLI
contract this implements.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

_REGION_RE = re.compile(r"^\s*--#region\s+(.*\S)\s*$")
_ENDREGION_RE = re.compile(r"^\s*--#endregion\s*$")
_KEY_LINE_RE = re.compile(r'^\s*L\[\s*"(?:[^"\\]|\\.)*"\s*\]\s*=')
PLACEHOLDER = "next"


def _to_posix(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _addons_with_locale(root: Path, profile: dict) -> dict[str, str]:
    """Map addon name to localeDir for every addon that has an ``enUS.lua``."""
    return {
        a["name"]: a["localeDir"]
        for a in profile.get("addons") or []
        if a["localeDir"] and (root / a["localeDir"] / "enUS.lua").is_file()
    }


def _locale_file(root: Path, profile: dict, addon: str | None = None) -> Path:
    """``enUS.lua`` of *addon*, or of the core addon when no name is given."""
    if addon is None:
        locale_dir = profile.get("localeDir")
        if not locale_dir:
            others = ", ".join(_addons_with_locale(root, profile))
            hint = f" (pass --addon: {others})" if others else ""
            C.die(f"no localeDir in profile{hint}", C.USAGE)
    else:
        valid = _addons_with_locale(root, profile)
        if addon not in valid:
            C.die(
                f"no locale/enUS.lua for addon {addon!r}; valid: {', '.join(valid) or 'none'}",
                C.USAGE,
            )
        locale_dir = valid[addon]
    path = root / locale_dir / "enUS.lua"
    if not path.is_file():
        C.die(f"locale file not found: {path}", C.USAGE)
    return path


def _parse_regions(lines: list[str]) -> list[dict]:
    """Return regions top-to-bottom: [{"version", "start", "end", "keys"}].

    ``start``/``end`` are line indexes (into *lines*) of the ``--#region`` and
    matching ``--#endregion`` markers. Regions are flat (never nested).
    """
    regions: list[dict] = []
    current: dict | None = None
    for i, line in enumerate(lines):
        if current is None:
            m = _REGION_RE.match(line)
            if m:
                current = {"version": m.group(1), "start": i, "end": None, "keys": 0}
            continue
        if _ENDREGION_RE.match(line):
            current["end"] = i
            regions.append(current)
            current = None
            continue
        if _KEY_LINE_RE.match(line):
            current["keys"] += 1
    return regions


def _escape_lua_string(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _key_exists(text: str, key: str) -> bool:
    return f'L["{key}"]' in text


def _target_version(args) -> str:
    """New keys go in the placeholder region unless a version is forced.

    ``next`` is rewritten to the real version by ``wbt locale resolve`` once the
    PR and its ``release:*`` label exist (see skills/git-workflow).
    """
    return args.version or PLACEHOLDER


def cmd_add(args, root: Path) -> int:
    C.refuse_in_fork_tree(root, "i18n add")
    profile = C.load_profile(root)
    path = _locale_file(root, profile, args.addon)
    text = path.read_text(encoding="utf-8")

    if _key_exists(text, args.key):
        C.die(f"key already exists: {args.key}", C.FAIL)

    trailing_nl = text.endswith("\n")
    lines = text.splitlines()
    regions = _parse_regions(lines)
    top_version = regions[0]["version"] if regions else None

    target_version = _target_version(args)
    escaped_text = _escape_lua_string(args.text)
    key_line = f'L["{args.key}"] = "{escaped_text}"'

    created_region = top_version is None or target_version != top_version

    if created_region:
        insert_at = regions[0]["start"] if regions else len(lines)
        new_block = [f"--#region {target_version}", key_line, "--#endregion"]
        lines[insert_at:insert_at] = new_block
    else:
        insert_at = regions[0]["end"]
        lines.insert(insert_at, key_line)

    new_text = "\n".join(lines)
    if trailing_nl or not new_text.endswith("\n"):
        new_text += "\n"
    path.write_text(new_text, encoding="utf-8")

    make_targets = profile.get("makeTargets") or []
    if "i18n_fmt" in make_targets:
        C.run(["make", "i18n_fmt"], cwd=root)

    result = {
        "ok": True,
        "addon": args.addon or profile.get("addonDir"),
        "key": args.key,
        "version": target_version,
        "created_region": created_region,
        "file": _to_posix(root, path),
    }

    def _text(obj: dict) -> None:
        action = "created region" if obj["created_region"] else "added to region"
        print(f"{action} {obj['version']}: {obj['key']} -> {obj['file']}")

    C.emit(result, args.json, _text)
    return C.OK


def cmd_check(args, root: Path) -> int:
    C.refuse_in_fork_tree(root, "the i18n check")
    profile = C.load_profile(root)
    make_targets = profile.get("makeTargets") or []
    cmd = ["make", "all_checks"] if "all_checks" in make_targets else ["make", "i18n_check"]

    limit = None
    if args.capped:
        proc, limit = C.run_capped(" ".join(cmd), cwd=root)
    else:
        proc = C.run(cmd, cwd=root)
    ok = proc.returncode == 0

    if args.json:
        result = {
            "ok": ok,
            "cmd": " ".join(cmd),
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
        if limit:
            result["limit"] = limit
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        if limit:
            print(f"limit: {limit}")

    return C.OK if ok else C.FAIL


def cmd_regions(args, root: Path) -> int:
    profile = C.load_profile(root)
    path = _locale_file(root, profile, args.addon)
    lines = path.read_text(encoding="utf-8").splitlines()
    regions = _parse_regions(lines)
    result = [{"version": r["version"], "keys": r["keys"]} for r in regions]

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(", ".join(r["version"] for r in result))

    return C.OK


def _translated_locales(locale_dir: Path, key: str) -> list[str]:
    """Locales (other than enUS) with an uncommented ``L["key"] =`` line."""
    needle = re.compile(r'^\s*L\[\s*"' + re.escape(_escape_lua_string(key)) + r'"\s*\]\s*=')
    found = []
    for path in sorted(locale_dir.glob("*.lua")):
        if path.stem in ("enUS", "main"):
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        if any(needle.match(line) for line in lines):
            found.append(path.stem)
    return found


def cmd_translations(args, root: Path) -> int:
    profile = C.load_profile(root)
    path = _locale_file(root, profile, args.addon)
    locales = _translated_locales(path.parent, args.key)
    result = {"key": args.key, "translated": locales, "locales": len(locales)}

    def _text(obj: dict) -> None:
        print(", ".join(obj["translated"]) if obj["translated"] else "none")

    C.emit(result, args.json, _text)
    # Exit 1 when translations exist so a caller can branch on it.
    return C.FAIL if locales else C.OK


def _add_common(p: argparse.ArgumentParser) -> None:
    # Text is always the default output mode, so the only switch that
    # matters is --json. ("add" also has its own --text argument for the
    # locale string value, so a placeholder --text flag here — as pr.py
    # carries for symmetry — would collide with it.)
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--json", action="store_true")


def _add_addon(p: argparse.ArgumentParser) -> None:
    p.add_argument("--addon", default=None, help="addon folder name (default: the core addon)")


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="i18n.py", description="Manage --#region-versioned enUS.lua locale keys."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add")
    p_add.add_argument("--key", required=True)
    p_add.add_argument("--text", required=True)
    p_add.add_argument("--version", default=None)
    _add_addon(p_add)
    _add_common(p_add)

    p_tr = sub.add_parser("translations")
    p_tr.add_argument("--key", required=True)
    _add_addon(p_tr)
    _add_common(p_tr)

    p_check = sub.add_parser("check")
    p_check.add_argument("--capped", action="store_true", help="limit processes too: for reviewing a PR")
    _add_common(p_check)

    p_regions = sub.add_parser("regions")
    _add_addon(p_regions)
    _add_common(p_regions)

    args = parser.parse_args()
    root = args.root.resolve() if args.root else C.repo_root(Path.cwd())

    if args.command == "add":
        return cmd_add(args, root)
    if args.command == "translations":
        return cmd_translations(args, root)
    if args.command == "check":
        return cmd_check(args, root)
    if args.command == "regions":
        return cmd_regions(args, root)
    return C.USAGE  # pragma: no cover - argparse `required=True` prevents this


if __name__ == "__main__":
    sys.exit(main())
