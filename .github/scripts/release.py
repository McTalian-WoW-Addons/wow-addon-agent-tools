# /// script
# requires-python = ">=3.12"
# ///
"""Release mechanics for the wow-dev plugin: plan, apply, guard.

Rules mirror wow-build-tools: conventional-commit subjects, feat -> minor,
fix/perf -> patch, everything else -> none. A breaking change (`!`) is major,
or minor while the version is 0.x. Only commits touching plugins/wow-dev/
count. Stdlib only; the repo is squash-merge only, so one subject per PR.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

PLUGIN_DIR = "plugins/wow-dev"
MANIFEST = f"{PLUGIN_DIR}/.claude-plugin/plugin.json"
TAG_PREFIX = "wow-dev--v"
RELEASE_SUBJECT = "chore(release): "
SUBJECT_RE = re.compile(
    r"^(?P<type>feat|fix|perf|locale|toc|build|chore|ci|docs|refactor|style|test|revert)"
    r"(\((?P<scope>[a-z0-9._-]+)\))?(?P<bang>!)?: (?P<desc>[a-z0-9`'\"].*)$"
)
RANK = {"none": 0, "patch": 1, "minor": 2, "major": 3}
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def git(*args: str, root: Path | None = None) -> str:
    out = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    )
    return out.stdout.strip()


def parse_subject(subject: str) -> dict | None:
    m = SUBJECT_RE.match(subject)
    if not m:
        return None
    return {"type": m["type"], "breaking": bool(m["bang"]), "desc": m["desc"]}


def commit_level(subject: str, version: str) -> str:
    """Release level one subject implies at `version`; unparsable -> none."""
    p = parse_subject(subject)
    if not p:
        return "none"
    if p["breaking"]:
        return "minor" if version.startswith("0.") else "major"
    return {"feat": "minor", "fix": "patch", "perf": "patch"}.get(p["type"], "none")


def top_level(subjects: list[str], version: str) -> str:
    return max((commit_level(s, version) for s in subjects), key=RANK.__getitem__, default="none")


def bump(version: str, level: str) -> str:
    m = VERSION_RE.match(version)
    if not m:
        raise SystemExit(f"error: version {version!r} is not X.Y.Z")
    major, minor, patch = map(int, m.groups())
    if level == "major":
        return f"{major + 1}.0.0"
    if level == "minor":
        return f"{major}.{minor + 1}.0"
    if level == "patch":
        return f"{major}.{minor}.{patch + 1}"
    return version


def last_tag(ref: str, root: Path | None) -> str | None:
    try:
        return git("describe", "--tags", "--abbrev=0", "--match", f"{TAG_PREFIX}*", ref, root=root)
    except subprocess.CalledProcessError:
        return None


def pending_subjects(tag: str | None, ref: str, root: Path | None) -> list[str]:
    """Subjects of plugin-touching commits in tag..ref, oldest first, release commits dropped."""
    rng = f"{tag}..{ref}" if tag else ref
    out = git("log", "--reverse", "--format=%s", rng, "--", PLUGIN_DIR, root=root)
    return [s for s in out.splitlines() if s and not s.startswith(RELEASE_SUBJECT)]


def manifest_version(ref: str | None, root: Path | None) -> str:
    text = git("show", f"{ref}:{MANIFEST}", root=root) if ref else (Path(root or ".") / MANIFEST).read_text()
    return json.loads(text)["version"]


def notes(subjects: list[str]) -> str:
    groups = {"feat": "Features", "fix": "Bug fixes", "perf": "Performance"}
    lines: list[str] = []
    for t, title in groups.items():
        items = [s for s in subjects if (p := parse_subject(s)) and p["type"] == t]
        if items:
            lines += [f"### {title}", *[f"- {s}" for s in items], ""]
    other = [s for s in subjects if commit_level(s, "1.0.0") == "none" and parse_subject(s)]
    if other:
        lines += ["### Other changes", *[f"- {s}" for s in other], ""]
    return "\n".join(lines).strip() + "\n"


def plan(ref: str, root: Path | None) -> dict:
    tag = last_tag(ref, root)
    base = tag[len(TAG_PREFIX):] if tag else manifest_version(ref, root)
    subjects = pending_subjects(tag, ref, root)
    level = top_level(subjects, base)
    nxt = bump(base, level)
    return {
        "lastTag": tag,
        "currentVersion": base,
        "releaseType": level,
        "nextVersion": nxt,
        "tag": f"{TAG_PREFIX}{nxt}",
        "subjects": subjects,
        "notes": notes(subjects),
    }


def write_version(version: str, root: Path | None) -> bool:
    path = Path(root or ".") / MANIFEST
    text = path.read_text()
    new = re.sub(r'("version"\s*:\s*")[^"]*(")', rf"\g<1>{version}\g<2>", text, count=1)
    if new == text:
        return False
    path.write_text(new)
    return True


def guard(base: str, head: str, title: str, root: Path | None) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for a PR; `title` is the future squash subject."""
    errors: list[str] = []
    warnings: list[str] = []
    if not parse_subject(title):
        errors.append(
            f"PR title {title!r} is not a conventional commit (type(scope)?: description); "
            "it becomes the squash commit subject and the release note."
        )
    mb = git("merge-base", base, head, root=root)
    tag = last_tag(mb, root)
    cur = tag[len(TAG_PREFIX):] if tag else manifest_version(mb, root)
    touched = bool(git("diff", "--name-only", mb, head, "--", PLUGIN_DIR, root=root))
    subjects = pending_subjects(tag, mb, root) + ([title] if touched else [])
    level = top_level(subjects, cur)
    expected = bump(cur, level)
    base_v = manifest_version(mb, root)
    head_v = manifest_version(head, root)
    if head_v != base_v and head_v != expected:
        errors.append(
            f"{MANIFEST} version {base_v} -> {head_v} does not match the computed bump "
            f"({cur} + {level} = {expected}). The release workflow owns this field; drop the edit."
        )
    elif head_v != base_v:
        warnings.append(
            f"version already set to {expected}; the release workflow will tag it without a bump commit."
        )
    if level != "none" and not (Path(root or ".") / ".github/workflows/release.yml").exists():
        errors.append("release-worthy change but .github/workflows/release.yml is missing: nothing would release it.")
    if touched and level == "none" and parse_subject(title):
        warnings.append(
            f"touches {PLUGIN_DIR}/ but type {parse_subject(title)['type']!r} releases nothing; "
            "use feat/fix/perf if consumers should get this change."
        )
    return errors, warnings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="print the release plan as JSON")
    p.add_argument("--ref", default="HEAD")
    p = sub.add_parser("apply", help="write nextVersion into plugin.json")
    p.add_argument("--version", required=True)
    p = sub.add_parser("guard", help="PR check")
    p.add_argument("--base", required=True)
    p.add_argument("--head", default="HEAD")
    p.add_argument("--title", required=True)
    args = ap.parse_args()
    if args.cmd == "plan":
        print(json.dumps(plan(args.ref, None), indent=2))
    elif args.cmd == "apply":
        print("changed" if write_version(args.version, None) else "unchanged")
    else:
        errors, warnings = guard(args.base, args.head, args.title, None)
        for w in warnings:
            print(f"::warning::{w}")
        for e in errors:
            print(f"::error::{e}")
        return 1 if errors else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
