# /// script
# requires-python = ">=3.12"
# ///
"""Detect a WoW addon/lib/go-tool repo's capabilities and emit a JSON profile.

See docs/contract.md for the full schema and detection-rule table.
"""

import argparse
import re
import shutil
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

CI_WORKFLOW_MAP = {
    "pr-checks.yml": "prChecks",
    "release-checks.yml": "releaseChecks",
    "ci.yml": "ci",
    "toc-updater.yml": "tocUpdater",
}
CI_KEYS = ("prChecks", "releaseChecks", "ci", "tocUpdater")

OVERRIDE_KEYS = {
    "kind",
    "addonDir",
    "specDir",
    "flavors",
    "checks",
    "guardPaths",
    "localeVersionStyle",
    "skipChecks",
    "verify",
}

VERIFY_REQUIRED_KEYS = ("command", "suite", "endsWith", "stepsFile")
VERIFY_STRING_KEYS = ("full", "list", "noReload", "doc")
VERIFY_KEYS = {*VERIFY_REQUIRED_KEYS, *VERIFY_STRING_KEYS, "alsoRead"}
VERIFY_ENDS_WITH = ("reload-click", "reload-typed")

_USES_RE = re.compile(
    r"uses:\s*McTalian-WoW-Addons/wow-build-tools/\.github/workflows/([\w.-]+\.yml)@"
)
_TARGET_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:(?!=)")
_INTERFACE_RE = re.compile(r"^##\s*Interface:\s*(.+)$", re.IGNORECASE | re.MULTILINE)


def _to_posix(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _find_addon_dirs(root: Path) -> list[str]:
    """Every top-level ``<Name>/`` holding ``<Name>/<Name>.toc``, sorted by name."""
    candidates = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        toc = child / f"{child.name}.toc"
        if toc.is_file():
            candidates.append(child.name)
    return candidates


EMBEDS_DIRS = {
    "lib", "libs", "library", "libraries", "embeds", "embed", "vendor", "external",
    "tool", "tools", "script", "scripts",
}


def _check_folder(key: str, root: Path, value: object, top_level: bool = False) -> str:
    """Exit USAGE unless *value* is a normalized name of an existing folder inside the repo.

    Normalized means ``PurePosixPath`` leaves it unchanged: no ``./`` prefix, no trailing
    or doubled ``/``, no ``.`` or ``..`` segment, no backslash, no edge whitespace, not
    absolute. With *top_level* the value is also one visible segment that is not a spec
    folder. Returns *value*, which is then safe to build paths from.
    """

    def fail(why: str):
        C.die(f"{C.PROFILE_REL}: {key} {why}: {value!r}", C.USAGE)

    if not _is_text(value):
        C.die(f"{C.PROFILE_REL}: {key} must be a folder name: {value!r}", C.USAGE)
    if value != value.strip() or "\\" in value:
        fail("must not have edge whitespace or a backslash")
    if value.startswith("/") or PurePosixPath(value).is_absolute():
        fail("must be repo-relative")
    parts = value.split("/")
    if value != PurePosixPath(value).as_posix() or any(p in ("", ".", "..") for p in parts):
        fail("must be a plain folder path, with no ., .., empty or trailing / segment")
    if top_level:
        if len(parts) != 1:
            fail("must be one top-level folder name, not a path")
        if value.startswith("."):
            fail("must not be a hidden folder")
        if value == "spec" or value.endswith("_spec"):
            fail("must not be a spec folder; use specDir")
    if not (root / value).resolve().is_relative_to(root.resolve()):
        fail("resolves outside the repo")
    if not (root / value).is_dir():
        fail("does not exist as a folder")
    return value


def _find_lib_dirs(root: Path) -> list[str]:
    """Candidate library folders: ``<Name>/`` holding ``<Name>.lua`` or ``lib.xml``, no toc.

    Spec and embeds-style folders never qualify. The folder named like the repo (its
    directory name or the ``package-as`` of ``.pkgmeta``) comes first. With no such
    folder, a lone candidate is the library; several give none, since the first in
    sorted order would be a guess.
    """
    found = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if child.name == "spec" or child.name.endswith("_spec"):
            continue
        if child.name.lower() in EMBEDS_DIRS:
            continue
        if (child / f"{child.name}.toc").is_file():
            continue
        if (child / f"{child.name}.lua").is_file() or (child / "lib.xml").is_file():
            found.append(child.name)
    wanted = {root.name.lower()}
    try:
        pkgmeta = (root / ".pkgmeta").read_text(encoding="utf-8", errors="replace")
    except OSError:
        pkgmeta = ""
    m = re.search(r"^package-as:\s*(\S+)\s*$", pkgmeta, re.MULTILINE)
    if m:
        wanted.add(m.group(1).lower())
    named = [n for n in found if n.lower() in wanted]
    if named:
        return named + [n for n in found if n not in named]
    return found if len(found) == 1 else []


def _parse_make_targets(makefile_path: Path) -> list[str]:
    if not makefile_path.is_file():
        return []
    targets: list[str] = []
    try:
        text = makefile_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        if line.startswith(("\t", " ")):
            continue
        m = _TARGET_RE.match(line)
        if m:
            name = m.group(1)
            if name not in targets:
                targets.append(name)
    return targets


def _parse_interfaces(toc_path: Path) -> list[int]:
    try:
        text = toc_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    m = _INTERFACE_RE.search(text)
    if not m:
        return []
    out: list[int] = []
    for tok in m.group(1).split(","):
        tok = tok.strip()
        if tok.isdigit():
            out.append(int(tok))
    return out


def _addon_entry(root: Path, name: str) -> dict:
    """The ``addons`` entry for one detected addon folder."""
    addon_path = root / name
    toc_path = addon_path / f"{name}.toc"
    spec_path = root / f"{name}_spec"
    locale_path = addon_path / "locale"
    return {
        "name": name,
        "dir": name,
        "toc": _to_posix(root, toc_path),
        "specDir": _to_posix(root, spec_path) if spec_path.is_dir() else None,
        "localeDir": _to_posix(root, locale_path) if locale_path.is_dir() else None,
        "interfaces": _parse_interfaces(toc_path),
    }


def _lib_entry(name: str, spec_dir: str | None) -> dict:
    """The ``addons`` entry for a library folder: no toc, no locale, no interfaces."""
    return {
        "name": name,
        "dir": name,
        "toc": None,
        "specDir": spec_dir,
        "localeDir": None,
        "interfaces": [],
    }


def _interface_warnings(addons: list[dict]) -> list[str]:
    """Module interfaces the core does not list: the module can never load there."""
    if not addons or not addons[0]["interfaces"]:
        return []
    core = addons[0]
    warnings = []
    for addon in addons[1:]:
        extra = [str(i) for i in addon["interfaces"] if i not in core["interfaces"]]
        if extra:
            warnings.append(
                f"{addon['name']} lists interface {', '.join(extra)} that the core addon "
                f"{core['name']} does not; it cannot load there"
            )
    return warnings


def _has_trunk(root: Path) -> bool:
    return (root / "trunk").is_file() or (root / ".trunk" / "trunk.yaml").is_file()


def _find_generic_spec_dir(root: Path) -> str | None:
    """The first top-level ``*_spec`` folder, else a plain ``spec/``."""
    for child in sorted(root.iterdir()):
        if child.is_dir() and not child.name.startswith(".") and child.name.endswith("_spec"):
            return child.name
    return "spec" if (root / "spec").is_dir() else None


def _detect_ci(root: Path) -> dict:
    ci = {key: False for key in CI_KEYS}
    workflows_dir = root / ".github" / "workflows"
    if not workflows_dir.is_dir():
        return ci
    for yml in sorted(workflows_dir.glob("*.yml")):
        try:
            text = yml.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _USES_RE.finditer(text):
            key = CI_WORKFLOW_MAP.get(m.group(1))
            if key:
                ci[key] = True
    return ci


def _load_override(root: Path) -> dict:
    override_path = root / C.PROFILE_REL
    obj = C.read_json(override_path)
    if obj is None:
        return {}
    for key in obj:
        if key not in OVERRIDE_KEYS:
            C.die(f"unknown key in {C.PROFILE_REL}: {key}", C.USAGE)
    if "flavors" in obj:
        nums = obj["flavors"]
        if not isinstance(nums, list) or not nums or not all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in nums
        ):
            C.die(
                f"{C.PROFILE_REL}: flavors must be a non-empty list of positive interface numbers",
                C.USAGE,
            )
        for n in nums:
            if C.flavor_for(n)["band"] is None:
                C.die(f"{C.PROFILE_REL}: flavors lists an unknown interface number: {n}", C.USAGE)
    if "specDir" in obj:
        _check_folder("specDir", root, obj["specDir"])
    return obj


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _load_verify(root: Path, verify: object) -> dict:
    """Validate the ``verify`` override and return it with every key present."""

    def fail(message: str):
        C.die(f"{C.PROFILE_REL}: {message}", C.USAGE)

    if not isinstance(verify, dict):
        fail("verify must be an object")
    for key in verify:
        if key not in VERIFY_KEYS:
            C.die(f"unknown key in {C.PROFILE_REL}: verify.{key}", C.USAGE)
    for key in VERIFY_REQUIRED_KEYS:
        if key not in verify:
            fail(f"verify.{key} is required")
    if not _is_text(verify["command"]) or not verify["command"].startswith("/"):
        fail("verify.command must start with /")
    if not _is_text(verify["suite"]):
        fail("verify.suite must be a non-empty string")
    if verify["endsWith"] not in VERIFY_ENDS_WITH:
        fail(f"verify.endsWith must be one of: {', '.join(VERIFY_ENDS_WITH)}")
    steps = verify["stepsFile"]
    if not _is_text(steps):
        fail(f"verify.stepsFile does not exist: {steps}")
    if Path(steps).is_absolute():
        fail(f"verify.stepsFile must be repo-relative: {steps}")
    if not (root / steps).resolve().is_relative_to(root):
        fail(f"verify.stepsFile resolves outside the repo: {steps}")
    if not (root / steps).is_file():
        fail(f"verify.stepsFile does not exist: {steps}")
    for key in VERIFY_STRING_KEYS:
        if key in verify and not _is_text(verify[key]):
            fail(f"verify.{key} must be a non-empty string")
    also_read = verify.get("alsoRead", [])
    if not isinstance(also_read, list) or not all(_is_text(s) for s in also_read):
        fail("verify.alsoRead must be a list of suite names")
    return {
        **{key: verify[key] for key in VERIFY_REQUIRED_KEYS},
        **{key: verify.get(key) for key in VERIFY_STRING_KEYS},
        "alsoRead": also_read,
    }


def trunk_launcher(root: Path) -> str:
    """Repo-local launcher when present, else the global CLI."""
    return "./trunk" if (root / "trunk").is_file() else "trunk"


def _build_checks(root: Path, kind: str, make_targets: list[str], has: dict) -> list[dict]:
    checks: list[dict] = []
    if "test" in make_targets:
        checks.append({"name": "test", "cmd": "make test"})
    if kind == "addon":
        if has["i18n"]:
            if "all_checks" in make_targets:
                checks.append({"name": "i18n", "cmd": "make all_checks"})
            elif "i18n_check" in make_targets:
                checks.append({"name": "i18n", "cmd": "make i18n_check"})
        if "toc_check" in make_targets:
            checks.append({"name": "toc", "cmd": "make toc_check"})
        if "check_untracked_files" in make_targets:
            checks.append({"name": "untracked", "cmd": "make check_untracked_files"})
    if has["trunk"]:
        checks.append({"name": "trunk", "cmd": f"{trunk_launcher(root)} check --no-fix"})
    return checks


def build_profile(root: Path) -> dict:
    """Detect the repo at *root* and return the repo_profile.py schema dict."""
    root = Path(root).resolve()

    overrides = _load_override(root)
    verify = _load_verify(root, overrides["verify"]) if "verify" in overrides else None

    is_go_tool = (root / "go.mod").is_file()
    addon_names = [] if is_go_tool else _find_addon_dirs(root)
    # The core addon is first. An `addonDir` override naming a detected folder picks it.
    core_override = overrides.get("addonDir")
    if core_override in addon_names:
        addon_names.remove(core_override)
        addon_names.insert(0, core_override)
    addon_dir = addon_names[0] if addon_names else None
    has_busted = (root / ".busted").is_file()
    make_targets = _parse_make_targets(root / "Makefile")
    generic_spec_dir = _find_generic_spec_dir(root)
    has_tests = has_busted or (generic_spec_dir is not None and "test" in make_targets)

    if is_go_tool:
        kind = "go-tool"
    elif addon_dir is not None:
        kind = "addon"
    elif has_tests:
        kind = "lib"
    else:
        kind = "unknown"

    addons = [_addon_entry(root, name) for name in addon_names] if kind == "addon" else []
    toc = None
    interfaces: list[int] = []
    flavors: list[dict] = []
    spec_dir = None
    locale_dir = None

    if addons:
        core = addons[0]
        toc, interfaces = core["toc"], core["interfaces"]
        spec_dir, locale_dir = core["specDir"], core["localeDir"]
        for i in interfaces:
            f = C.flavor_for(i)
            flavors.append(
                {"interface": i, "name": f["name"], "ref": f["ref"], "product": f["product"]}
            )
    elif generic_spec_dir is not None:
        spec_dir = generic_spec_dir

    # A library has no toc: a folder holding <Name>.lua or lib.xml stands in for the addon dir.
    lib_mode = kind == "lib" or overrides.get("kind") == "lib"
    lib_names = _find_lib_dirs(root) if lib_mode and not addon_names else []
    if lib_mode and not addon_names and core_override is not None:
        # The override is the way to name a folder detection skips; it must be a real folder.
        lib_names = [_check_folder("addonDir", root, core_override, top_level=True)]
    if core_override in lib_names:
        lib_names.remove(core_override)
        lib_names.insert(0, core_override)
    if lib_names and (core_override is None or core_override in lib_names):
        addon_dir = lib_names[0]
        addons = [_lib_entry(lib_names[0], spec_dir)]

    has_i18n = any(
        a["localeDir"] and (root / a["localeDir"] / "enUS.lua").is_file() for a in addons
    )

    has_trunk = _has_trunk(root)

    has = {
        "tests": has_tests,
        "i18n": has_i18n,
        "trunk": has_trunk,
        "tocCheck": "toc_check" in make_targets,
        "untrackedCheck": "check_untracked_files" in make_targets,
        "allChecks": "all_checks" in make_targets,
        "wbtBinary": shutil.which("wow-build-tools") is not None,
    }

    ci = _detect_ci(root)

    if kind == "addon" or (lib_mode and addons and not addon_names):
        guard_paths = [f"{a['dir']}/" for a in addons]
    elif kind == "go-tool":
        guard_paths = ["cmd/", "internal/", "go.mod", "go.sum"]
    else:
        guard_paths = []

    checks = _build_checks(root, kind, make_targets, has)
    locale_version_style = ""

    if "kind" in overrides:
        kind = overrides["kind"]
    if "addonDir" in overrides:
        addon_dir = overrides["addonDir"]
    if "specDir" in overrides:
        spec_dir = overrides["specDir"]
    if "flavors" in overrides:
        interfaces = list(overrides["flavors"])
        flavors = []
        for i in interfaces:
            f = C.flavor_for(i)
            flavors.append(
                {"interface": i, "name": f["name"], "ref": f["ref"], "product": f["product"]}
            )
    if "checks" in overrides:
        checks = overrides["checks"]
    if "guardPaths" in overrides:
        guard_paths = overrides["guardPaths"]
    if "localeVersionStyle" in overrides:
        locale_version_style = overrides["localeVersionStyle"]
    if "skipChecks" in overrides:
        skip = set(overrides["skipChecks"])
        checks = [c for c in checks if c.get("name") not in skip]

    # Set after the overrides, so it follows the final core addon folder.
    has["ingameTests"] = addon_dir is not None and (root / addon_dir / "GameTesting").is_dir()

    # An override naming a folder detection did not find stands in for the core entry.
    if kind in ("addon", "lib") and addon_dir is not None and addon_dir not in addon_names + lib_names:
        override_entry = {
            "name": addon_dir,
            "dir": addon_dir,
            "toc": toc,
            "specDir": spec_dir,
            "localeDir": locale_dir,
            "interfaces": interfaces,
        }
        addons = [override_entry, *addons[1:]]
    # The overrides that describe the core follow it into its entry, which review globs read.
    if addons and ("specDir" in overrides or "flavors" in overrides):
        addons[0] = addons[0] | {
            "specDir": spec_dir if "specDir" in overrides else addons[0]["specDir"],
            "interfaces": interfaces if "flavors" in overrides else addons[0]["interfaces"],
        }

    return {
        "root": str(root),
        "kind": kind,
        "addonDir": addon_dir,
        "toc": toc,
        "specDir": spec_dir,
        "localeDir": locale_dir,
        "addons": addons,
        "interfaces": interfaces,
        "flavors": flavors,
        "makeTargets": make_targets,
        "has": has,
        "ci": ci,
        "checks": checks,
        "guardPaths": guard_paths,
        "localeVersionStyle": locale_version_style,
        "verify": verify,
        "warnings": _interface_warnings(addons),
        "overrides": overrides,
    }


def _print_text(profile: dict) -> None:
    print(f"root: {profile['root']}")
    print(f"kind: {profile['kind']}")
    print(f"addonDir: {profile['addonDir']}")
    if len(profile["addons"]) > 1:
        print("addons: " + ", ".join(a["name"] for a in profile["addons"]))
    if profile["flavors"]:
        names = ", ".join(f["name"] for f in profile["flavors"])
        print(f"flavors: {names}")
    else:
        print("flavors: (none)")
    print("has:")
    for key, value in profile["has"].items():
        print(f"  {key}: {value}")
    print("checks:")
    if profile["checks"]:
        for check in profile["checks"]:
            print(f"  {check['name']}: {check['cmd']}")
    else:
        print("  (none)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect repo capabilities and emit JSON profile.")
    parser.add_argument("--root", type=Path, default=None)
    fmt = parser.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--text", action="store_true")
    args = parser.parse_args()

    root = args.root.resolve() if args.root else C.repo_root(Path.cwd())
    profile = build_profile(root)
    C.emit(profile, args.json, _print_text)
    for warning in profile["warnings"]:
        print(f"warning: {warning}", file=sys.stderr)
    return C.OK


if __name__ == "__main__":
    sys.exit(main())
