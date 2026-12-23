import contextlib
import io
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import _helpers
import conflicts

FIXTURES = Path(__file__).parent / "fixtures" / "conflicts"


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True)


def _tree(case: str, side: str) -> dict[str, str]:
    base = FIXTURES / case / side
    return {str(p.relative_to(base)): p.read_text() for p in base.rglob("*") if p.is_file()}


def _clone_case(case: str, overrides: dict[str, dict[str, str]] | None = None) -> Path:
    """origin/main = theirs, origin/pr = ours, both from base; checkout is the pr branch."""
    sides = {s: _tree(case, s) for s in ("base", "ours", "theirs")}
    for side, files in (overrides or {}).items():
        sides[side].update(files)
    root = _helpers.make_temp_repo({}, commits=[{"files": sides["base"], "message": "chore: base"}])
    _git(root, "checkout", "-q", "-b", "pr")
    _commit(root, sides["ours"])
    _git(root, "checkout", "-q", "main")
    _commit(root, sides["theirs"])
    _git(root, "update-ref", "refs/remotes/origin/main", "main")
    _git(root, "update-ref", "refs/remotes/origin/pr", "pr")
    _git(root, "checkout", "-q", "pr")
    return root


def _commit(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "chore: change")


def _pr(fork: bool = False) -> dict:
    return {"headRef": "pr", "baseRef": "main", "isFork": fork}


def _run(root: Path, command: str, fork: bool = False) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    cwd = os.getcwd()  # main() changes into the repo
    with mock.patch.object(conflicts._gh, "pr", return_value=_pr(fork)), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = conflicts.main([command, "--pr", "7", "--root", str(root), "--json"])
        finally:
            os.chdir(cwd)
    return code, out.getvalue(), err.getvalue()


class _Case(unittest.TestCase):
    def repo(self, case: str, overrides=None) -> Path:
        root = _clone_case(case, overrides)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return root

    def classes(self, root: Path) -> dict[str, str]:
        code, out, _ = _run(root, "trial")
        self.assertEqual(code, 0)
        return {f["path"]: f["class"] for f in json.loads(out)["files"]}


class TestTrial(_Case):
    def test_locale_class(self):
        root = self.repo("locale")
        self.assertEqual(self.classes(root), {"Addon/locale/enUS.lua": "locale-next"})

    def test_toc_class(self):
        self.assertEqual(self.classes(self.repo("toc")), {"Addon/Addon.toc": "toc-interface"})

    def test_mixed_reports_other(self):
        self.assertEqual(
            self.classes(self.repo("mixed")),
            {"Addon/Core.lua": "other", "Addon/locale/enUS.lua": "locale-next"},
        )

    def test_clean(self):
        code, out, _ = _run(self.repo("clean"), "trial")
        self.assertEqual((code, json.loads(out)), (0, {"clean": True, "files": []}))

    def test_trial_leaves_tree_alone(self):
        root = self.repo("locale")
        self.classes(root)
        self.assertEqual(_git(root, "status", "--porcelain").stdout, "")

    def test_fork_refused(self):
        code, _, err = _run(self.repo("locale"), "trial", fork=True)
        self.assertEqual(code, 1)
        self.assertIn("fork", err)

    def test_same_key_different_text_is_other(self):
        theirs = (FIXTURES / "locale/theirs/Addon/locale/enUS.lua").read_text()
        clash = {"Addon/locale/enUS.lua": theirs.replace("Theirs text", "other words")}
        root = self.repo("locale", {"ours": clash})
        self.assertEqual(self.classes(root), {"Addon/locale/enUS.lua": "other"})

    def test_conflict_outside_region_next_is_other(self):
        edit = lambda who: {"Addon/locale/enUS.lua": (FIXTURES / "locale/base/Addon/locale/enUS.lua").read_text().replace('"Old"', f'"{who}"')}
        root = self.repo("locale", {"ours": edit("A"), "theirs": edit("B")})
        self.assertEqual(self.classes(root), {"Addon/locale/enUS.lua": "other"})


class TestResolve(_Case):
    def merge(self, root: Path) -> None:
        _git(root, "merge", "--no-commit", "--no-ff", "origin/main", check=False)

    def test_locale_union(self):
        root = self.repo("locale")
        self.merge(root)
        code, _, _ = _run(root, "resolve")
        self.assertEqual(code, 0)
        text = (root / "Addon/locale/enUS.lua").read_text()
        self.assertEqual(
            text,
            'local L = ...\n--#region next\nL["Mine"] = "Mine text"\nL["Theirs"] = "Theirs text"\n'
            '--#endregion\n--#region 1.0.0\nL["Old"] = "Old"\n--#endregion\n',
        )
        self.assertEqual(_git(root, "diff", "--name-only", "--diff-filter=U").stdout, "")

    def test_interface_union(self):
        root = self.repo("toc")
        self.merge(root)
        self.assertEqual(_run(root, "resolve")[0], 0)
        self.assertEqual(
            (root / "Addon/Addon.toc").read_text(),
            "## Interface: 110105, 120001, 120005\n## Title: Addon\nCore.lua\n",
        )

    def test_mixed_refused_and_untouched(self):
        root = self.repo("mixed")
        self.merge(root)
        before = {p: (root / p).read_text() for p in ("Addon/Core.lua", "Addon/locale/enUS.lua")}
        code, _, err = _run(root, "resolve")
        self.assertEqual(code, 1)
        self.assertIn("Addon/Core.lua", err)
        self.assertEqual(before, {p: (root / p).read_text() for p in before})
        self.assertIn("Addon/locale/enUS.lua", _git(root, "diff", "--name-only", "--diff-filter=U").stdout)

    def test_no_merge_in_progress(self):
        code, _, err = _run(self.repo("locale"), "resolve")
        self.assertEqual(code, 1)
        self.assertIn("no merge in progress", err)

    def test_wrong_branch(self):
        root = self.repo("locale")
        _git(root, "checkout", "-q", "main")
        code, _, err = _run(root, "resolve")
        self.assertEqual(code, 1)
        self.assertIn("not PR #7", err)


if __name__ == "__main__":
    unittest.main()
