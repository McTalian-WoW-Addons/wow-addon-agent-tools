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
    return {str(p.relative_to(base)): p.read_bytes().decode() for p in base.rglob("*") if p.is_file()}


LOCALE = "Addon/locale/enUS.lua"


def _locale(*keys: str, tail: str = "") -> str:
    lines = ["local L = ...", "--#region next", *(f'L["{k}"] = "{k} text"' for k in keys)]
    return "\n".join([*lines, "--#endregion", "--#region 1.0.0", 'L["Old"] = "Old"', "--#endregion"]) + "\n" + tail


def _clone_case(case: str, overrides: dict[str, dict[str, str]] | None = None) -> Path:
    """origin/main = theirs, origin/pr = ours, both from base; checkout is the pr branch."""
    sides = {s: _tree(case, s) for s in ("base", "ours", "theirs")}
    for side, files in (overrides or {}).items():
        sides[side].update(files)
    root = _helpers.make_temp_repo({}, commits=[])
    _commit(root, sides["base"])
    _git(root, "checkout", "-q", "-b", "pr")
    _commit(root, sides["ours"])
    _git(root, "checkout", "-q", "main")
    _commit(root, sides["theirs"])
    _git(root, "update-ref", "refs/remotes/origin/main", "main")
    _git(root, "update-ref", "refs/remotes/origin/pr", "pr")
    _git(root, "checkout", "-q", "pr")
    return root


def _commit(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text if isinstance(text, bytes) else text.encode())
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

    def test_deleted_key_is_not_brought_back(self):
        # default-style markers: ours replaces Gone, theirs keeps it and adds one
        root = self.repo("locale", {
            "base": {LOCALE: _locale("Gone")},
            "ours": {LOCALE: _locale("Mine")},
            "theirs": {LOCALE: _locale("Gone", "Theirs")},
        })
        self.assertEqual(self.classes(root), {LOCALE: "other"})
        self.merge(root)
        before = (root / LOCALE).read_bytes()
        self.assertEqual(_run(root, "resolve")[0], 1)
        self.assertEqual((root / LOCALE).read_bytes(), before)

    def test_removed_interface_number_is_not_brought_back(self):
        toc = lambda n: {"Addon/Addon.toc": f"## Interface: {n}\n## Title: Addon\n"}
        root = self.repo("toc", {"base": toc("110105"), "ours": toc("110107"), "theirs": toc("110105, 120000")})
        self.assertEqual(self.classes(root), {"Addon/Addon.toc": "other"})

    def test_crlf_and_missing_final_newline_kept(self):
        crlf = lambda text: text.replace("\n", "\r\n")
        for tail in ("", "-- end"):
            sides = {
                "base": {LOCALE: crlf(_locale(tail=tail)), "Addon/Addon.toc": crlf("## Interface: 1\n## Title: A\n")},
                "ours": {LOCALE: crlf(_locale("Mine", tail=tail)), "Addon/Addon.toc": crlf("## Interface: 2\n## Title: A\n")},
                "theirs": {LOCALE: crlf(_locale("Theirs", tail=tail)), "Addon/Addon.toc": crlf("## Interface: 3\n## Title: A\n")},
            }
            root = self.repo("locale", sides)
            self.merge(root)
            self.assertEqual(_run(root, "resolve")[0], 0, tail)
            self.assertEqual((root / LOCALE).read_bytes(), crlf(_locale("Mine", "Theirs", tail=tail)).encode())
            self.assertEqual(
                (root / "Addon/Addon.toc").read_bytes(), b"## Interface: 2, 3\r\n## Title: A\r\n"
            )

    def test_not_utf8_is_other_not_a_crash(self):
        bad = lambda keys: {LOCALE: _locale(*keys).replace("Old text", "Old").replace('"Old"', '"Old \udcff"').encode("utf-8", "surrogateescape")}
        root = self.repo("locale", {"base": bad([]), "ours": bad(["Mine"]), "theirs": bad(["Theirs"])})
        self.assertEqual(self.classes(root), {LOCALE: "other"})
        self.merge(root)
        code, _, err = _run(root, "resolve")
        self.assertEqual(code, 1)
        self.assertIn(LOCALE, err)

    def test_region_created_by_both_sides_is_one_region(self):
        old = 'local L = ...\n--#region 1.0.0\nL["Old"] = "Old"\n--#endregion\n'
        root = self.repo("locale", {"base": {LOCALE: old}, "ours": {LOCALE: _locale("Mine")}, "theirs": {LOCALE: _locale("Theirs")}})
        self.assertEqual(self.classes(root), {LOCALE: "locale-next"})
        self.merge(root)
        self.assertEqual(_run(root, "resolve")[0], 0)
        self.assertEqual((root / LOCALE).read_text(), _locale("Mine", "Theirs"))

    def test_malformed_markers_are_other(self):
        for text in ("<<<<<<< a\nL[\"A\"] = \"a\"\n", "<<<<<<< a\nx\n=======\ny\n", "=======\n>>>>>>> b\n"):
            self.assertEqual(conflicts.resolve_bytes(LOCALE, text.encode(), b"", b"x", b"y"), ("other", None))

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

    def test_start_merges_the_base(self):
        root = self.repo("locale")
        code, _, _ = _run(root, "start")
        self.assertEqual(code, 0)
        self.assertEqual(_run(root, "resolve")[0], 0)

    def test_start_fails_when_the_merge_never_started(self):
        root = self.repo("locale")
        _git(root, "update-ref", "-d", "refs/remotes/origin/main")
        code, _, err = _run(root, "start")
        self.assertEqual((code, "did not start" in err), (1, True))

    def test_toc_last_line_keeps_final_newline_state(self):
        for eol in ("\n", "\r\n"):
            fix = lambda n, end: {"Addon/Addon.toc": f"## Title: A{eol}## Interface: {n}{end}"}
            for end, want in ((eol, eol), ("", "")):
                root = self.repo("toc", {"base": fix(1, end), "ours": fix(2, end), "theirs": fix(3, end)})
                self.merge(root)
                self.assertEqual(_run(root, "resolve")[0], 0)
                self.assertEqual((root / "Addon/Addon.toc").read_bytes(), f"## Title: A{eol}## Interface: 2, 3{want}".encode())
        root = self.repo("toc", {"base": fix(1, ""), "ours": fix(2, ""), "theirs": fix(3, "\n")})
        self.assertEqual(self.classes(root), {"Addon/Addon.toc": "other"})

    def test_key_already_elsewhere_in_the_file_is_other(self):
        root = self.repo("locale", {
            "base": {LOCALE: _locale()},
            "ours": {LOCALE: _locale("Dup")},
            "theirs": {LOCALE: _locale("Theirs").replace('L["Old"] = "Old"', 'L["Old"] = "Old"\nL["Dup"] = "Dup text"')},
        })
        self.assertEqual(self.classes(root), {LOCALE: "other"})

    def test_start_refuses_wrong_branch_and_dirty_tree(self):
        root = self.repo("locale")
        (root / "stray.txt").write_text("x")
        code, _, err = _run(root, "start")
        self.assertEqual((code, "not clean" in err), (1, True))
        (root / "stray.txt").unlink()
        _git(root, "checkout", "-q", "main")
        code, _, err = _run(root, "start")
        self.assertEqual((code, "not PR #7" in err), (1, True))
        self.assertFalse((root / ".git/MERGE_HEAD").exists())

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
