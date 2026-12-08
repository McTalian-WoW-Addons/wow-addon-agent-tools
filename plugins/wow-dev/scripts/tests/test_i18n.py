"""Tests for i18n.py (the enUS.lua `--#region` locale-key manager).

Note: this script lives at scripts/i18n.py, not scripts/locale.py, because
the scripts dir sits at sys.path[0] for every script in this directory and
shadowing the stdlib `locale` module breaks argparse's gettext usage in
every other script. Fixture assets still live under fixtures/locale/.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

import _helpers

MAKEFILE_ALL = """FAIL_TARGETS ?=
RUN = @case " $(FAIL_TARGETS) " in *" $@ "*) echo "boom $@" >&2; exit 1 ;; esac; echo "ok $@"

help:
\t@echo "fixture makefile"

all_checks:
\t$(RUN)

i18n_check:
\t$(RUN)

i18n_fmt:
\t$(RUN)
"""

MAKEFILE_I18N_CHECK_ONLY = """FAIL_TARGETS ?=
RUN = @case " $(FAIL_TARGETS) " in *" $@ "*) echo "boom $@" >&2; exit 1 ;; esac; echo "ok $@"

help:
\t@echo "fixture makefile"

i18n_check:
\t$(RUN)
"""

TOC = "## Interface: 120100\n## Title: Addon\nCore.lua\n"
CORE = "local addonName, ns = ...\nreturn ns\n"


def _locale_text(name: str) -> str:
    return (_helpers.FIXTURES / "locale" / name).read_text(encoding="utf-8")


def _tag(root: Path, name: str) -> None:
    subprocess.run(
        ["git", "tag", name],
        cwd=str(root),
        check=True,
        capture_output=True,
    )


class LocaleRepoMixin:
    def make_repo(
        self,
        locale_text: str,
        *,
        makefile: str = MAKEFILE_ALL,
        repo_json: dict | None = None,
    ) -> Path:
        files = {
            "Makefile": makefile,
            "Addon/Addon.toc": TOC,
            "Addon/Core.lua": CORE,
            "Addon/locale/enUS.lua": locale_text,
        }
        if repo_json is not None:
            files[".claude/repo.json"] = json.dumps(repo_json)
        root = _helpers.make_temp_repo(
            files, commits=[{"message": "chore: init"}]
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return root


def _add(root: Path, key: str, text: str, *extra: str):
    return _helpers.run_script(
        "i18n.py", "add", "--root", str(root), "--key", key, "--text", text, *extra,
        "--json", cwd=root,
    )


def _lines(root: Path) -> list[str]:
    return (root / "Addon" / "locale" / "enUS.lua").read_text(encoding="utf-8").splitlines()


class TestAddNextRegion(LocaleRepoMixin, unittest.TestCase):
    """New keys go in `--#region next`, created above the versioned regions."""

    def test_creates_next_region_at_top_when_missing(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))
        _tag(root, "1.25.0")  # tags are no longer consulted
        cp = _add(root, "NewKey", "New Text")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertEqual(out["version"], "next")
        self.assertTrue(out["created_region"])
        lines = _lines(root)
        start = lines.index("--#region next")
        end = lines.index("--#endregion", start)
        self.assertEqual(lines[start + 1 : end], ['L["NewKey"] = "New Text"'])
        self.assertLess(start, lines.index("--#region 1.2.0"))

    def test_appends_to_existing_next_region(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))
        self.assertEqual(_add(root, "First", "One").returncode, 0)
        cp = _add(root, "Second2", "Two")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertFalse(out["created_region"])
        lines = _lines(root)
        self.assertEqual(lines.count("--#region next"), 1)
        start = lines.index("--#region next")
        end = lines.index("--#endregion", start)
        self.assertEqual(lines[start + 1 : end], ['L["First"] = "One"', 'L["Second2"] = "Two"'])

    def test_mixed_prefix_style_is_ignored(self):
        root = self.make_repo(
            _locale_text("enUS_vprefix.lua"), repo_json={"localeVersionStyle": "v"}
        )
        out = _helpers.json_out(_add(root, "K", "V"))
        self.assertEqual(out["version"], "next")

    def test_explicit_version_still_targets_that_region(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))
        cp = _add(root, "Fresh", "Fresh Text", "--version", "1.2.0")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertEqual(out["version"], "1.2.0")
        self.assertFalse(out["created_region"])
        self.assertNotIn("--#region next", _lines(root))


class TestTranslations(LocaleRepoMixin, unittest.TestCase):
    def _repo(self) -> Path:
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))
        loc = root / "Addon" / "locale"
        (loc / "deDE.lua").write_text(
            '--#region 1.2.0\nL["Newest"] = "Neueste"\n-- L["Second"] = "Second"\n--#endregion\n',
            encoding="utf-8",
        )
        (loc / "frFR.lua").write_text(
            '--#region 1.2.0\n-- L["Newest"] = "Newest"\n--#endregion\n', encoding="utf-8"
        )
        return root

    def _run(self, root: Path, key: str):
        return _helpers.run_script(
            "i18n.py", "translations", "--root", str(root), "--key", key, "--json", cwd=root
        )

    def test_translated_key_lists_locale_and_exits_1(self):
        cp = self._run(self._repo(), "Newest")
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertEqual(json.loads(cp.stdout)["translated"], ["deDE"])

    def test_commented_translation_does_not_count(self):
        cp = self._run(self._repo(), "Second")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(json.loads(cp.stdout)["translated"], [])

    def test_unknown_key(self):
        cp = self._run(self._repo(), "Nope")
        self.assertEqual(cp.returncode, 0)


class TestAddDuplicateKey(LocaleRepoMixin, unittest.TestCase):
    def test_duplicate_key_fails_and_leaves_file_unchanged(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))
        before = (root / "Addon" / "locale" / "enUS.lua").read_text(encoding="utf-8")

        cp = _helpers.run_script(
            "i18n.py",
            "add",
            "--root",
            str(root),
            "--key",
            "Newest",
            "--text",
            "Whatever",
            cwd=root,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("Newest", cp.stderr)

        after = (root / "Addon" / "locale" / "enUS.lua").read_text(encoding="utf-8")
        self.assertEqual(before, after)

    def test_idempotence_second_add_of_same_key_fails(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))

        cp1 = _helpers.run_script(
            "i18n.py",
            "add",
            "--root",
            str(root),
            "--key",
            "OnceOnly",
            "--text",
            "Text",
            cwd=root,
        )
        self.assertEqual(cp1.returncode, 0, cp1.stderr)
        after_first = (root / "Addon" / "locale" / "enUS.lua").read_text(encoding="utf-8")

        cp2 = _helpers.run_script(
            "i18n.py",
            "add",
            "--root",
            str(root),
            "--key",
            "OnceOnly",
            "--text",
            "Text",
            cwd=root,
        )
        self.assertEqual(cp2.returncode, 1)

        after_second = (root / "Addon" / "locale" / "enUS.lua").read_text(encoding="utf-8")
        self.assertEqual(after_first, after_second)
        self.assertEqual(after_second.count('L["OnceOnly"]'), 1)


class TestAddEscaping(LocaleRepoMixin, unittest.TestCase):
    def test_quotes_and_backslashes_are_escaped(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))
        raw_text = r'He said "hi" \ bye'
        cp = _helpers.run_script(
            "i18n.py",
            "add",
            "--root",
            str(root),
            "--key",
            "Quoted",
            "--text",
            raw_text,
            cwd=root,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)

        text = (root / "Addon" / "locale" / "enUS.lua").read_text(encoding="utf-8")
        self.assertIn(r'L["Quoted"] = "He said \"hi\" \\ bye"', text)


class TestRegions(LocaleRepoMixin, unittest.TestCase):
    def test_json(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))
        cp = _helpers.run_script(
            "i18n.py", "regions", "--root", str(root), "--json", cwd=root
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = json.loads(cp.stdout)
        self.assertEqual(
            out,
            [
                {"version": "1.2.0", "keys": 2},
                {"version": "1.1.0", "keys": 1},
            ],
        )

    def test_text(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"))
        cp = _helpers.run_script("i18n.py", "regions", "--root", str(root), cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(cp.stdout.strip(), "1.2.0, 1.1.0")


class TestCheck(LocaleRepoMixin, unittest.TestCase):
    def test_uses_all_checks_when_present(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"), makefile=MAKEFILE_ALL)
        cp = _helpers.run_script("i18n.py", "check", "--root", str(root), cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("ok all_checks", cp.stdout)

    def test_falls_back_to_i18n_check(self):
        root = self.make_repo(
            _locale_text("enUS_noprefix.lua"), makefile=MAKEFILE_I18N_CHECK_ONLY
        )
        cp = _helpers.run_script("i18n.py", "check", "--root", str(root), cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("ok i18n_check", cp.stdout)

    def test_failure_propagates_as_exit_1(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"), makefile=MAKEFILE_ALL)
        env = dict(os.environ, FAIL_TARGETS="all_checks")
        cp = _helpers.run_script(
            "i18n.py", "check", "--root", str(root), cwd=root, env=env
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("boom all_checks", cp.stderr)
        self.assertNotIn("limit:", cp.stdout)

    def test_capped_says_which_limit_held(self):
        root = self.make_repo(_locale_text("enUS_noprefix.lua"), makefile=MAKEFILE_ALL)
        cp = _helpers.run_script("i18n.py", "check", "--capped", "--root", str(root), cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("ok all_checks", cp.stdout)
        self.assertIn("limit: ", cp.stdout)


class TestNoLocaleDir(unittest.TestCase):
    def test_add_exits_2_without_locale_dir(self):
        root = _helpers.fixture_repo("addon_min", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script(
            "i18n.py",
            "add",
            "--root",
            str(root),
            "--key",
            "K",
            "--text",
            "T",
            cwd=root,
        )
        self.assertEqual(cp.returncode, 2)
        self.assertIn("no localeDir in profile", cp.stderr)

    def test_regions_exits_2_without_locale_dir(self):
        root = _helpers.fixture_repo("addon_min", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("i18n.py", "regions", "--root", str(root), cwd=root)
        self.assertEqual(cp.returncode, 2)
        self.assertIn("no localeDir in profile", cp.stderr)


if __name__ == "__main__":
    unittest.main()
