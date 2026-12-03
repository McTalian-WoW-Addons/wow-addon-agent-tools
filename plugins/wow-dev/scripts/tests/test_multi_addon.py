"""Repos with several addon folders: profile, locale selector, packaged-dir guard and deploy.

The single-addon behavior is covered by the other test modules; the compatibility cases here
assert that its text output has no multi-addon lines.
"""

from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path

import _helpers
import test_deck

MODULES = ["Addon", "Addon_Bare", "Addon_Mod"]


class MultiRepoMixin:
    def make_repo(self, extra: dict[str, str] | None = None) -> Path:
        root = _helpers.fixture_repo("addon_multi", extra=extra)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        _commit_all(root)
        return root

    def profile(self, root: Path) -> dict:
        cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return _helpers.json_out(cp)


def _commit_all(root: Path) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "--allow-empty", "-m", "chore: fixture")


def _git(root: Path, *args: str) -> None:
    import subprocess

    subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True)


class TestProfile(MultiRepoMixin, unittest.TestCase):
    def test_lists_every_addon_core_first(self):
        profile = self.profile(self.make_repo())
        self.assertEqual([a["name"] for a in profile["addons"]], MODULES)
        self.assertEqual(
            profile["addons"][2],
            {
                "name": "Addon_Mod",
                "dir": "Addon_Mod",
                "toc": "Addon_Mod/Addon_Mod.toc",
                "specDir": "Addon_Mod_spec",
                "localeDir": "Addon_Mod/locale",
                "interfaces": [120100],
            },
        )
        bare = profile["addons"][1]
        self.assertIsNone(bare["specDir"])
        self.assertIsNone(bare["localeDir"])

    def test_singular_fields_describe_the_core(self):
        profile = self.profile(self.make_repo())
        self.assertEqual(profile["addonDir"], "Addon")
        self.assertEqual(profile["toc"], "Addon/Addon.toc")
        self.assertEqual(profile["specDir"], "Addon_spec")
        self.assertEqual(profile["localeDir"], "Addon/locale")
        self.assertEqual(profile["interfaces"], [11509, 20506, 50504, 120100])
        self.assertEqual(profile["warnings"], [])

    def test_guard_paths_cover_every_addon(self):
        profile = self.profile(self.make_repo())
        self.assertEqual(profile["guardPaths"], ["Addon/", "Addon_Bare/", "Addon_Mod/"])

    def test_guard_paths_override_still_replaces(self):
        root = self.make_repo({".claude/repo.json": json.dumps({"guardPaths": ["Addon/"]})})
        self.assertEqual(self.profile(root)["guardPaths"], ["Addon/"])

    def test_i18n_is_detected_from_a_module_alone(self):
        root = self.make_repo()
        shutil.rmtree(root / "Addon" / "locale")
        profile = self.profile(root)
        self.assertIsNone(profile["localeDir"])
        self.assertTrue(profile["has"]["i18n"])
        self.assertIn("i18n", [c["name"] for c in profile["checks"]])

    def test_module_interface_the_core_lacks_warns(self):
        root = self.make_repo({"Addon_Mod/Addon_Mod.toc": "## Interface: 120100, 16000\n"})
        cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        profile = _helpers.json_out(cp)
        self.assertEqual(len(profile["warnings"]), 1)
        self.assertIn("Addon_Mod lists interface 16000", profile["warnings"][0])
        self.assertIn("warning: Addon_Mod", cp.stderr)
        self.assertEqual(profile["interfaces"], [11509, 20506, 50504, 120100])


class TestCoreOverride(MultiRepoMixin, unittest.TestCase):
    """A module whose name sorts before the core is taken for the core until `addonDir` says."""

    FILES = {
        "Zed/Zed.toc": "## Interface: 11509, 120100\n",
        "Zed/locale/enUS.lua": "--#region 1.0.0\n--#endregion\n",
        "Zed_spec/Zed_spec.lua": "-- spec\n",
        "Alpha/Alpha.toc": "## Interface: 120100\n## Dependencies: Zed\n",
    }

    def repo(self, extra: dict[str, str]) -> Path:
        root = _helpers.make_temp_repo({**self.FILES, **extra})
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return root

    def test_without_override_the_first_sorted_folder_is_the_core(self):
        profile = self.profile(self.repo({}))
        self.assertEqual(profile["addonDir"], "Alpha")

    def test_override_moves_the_core_to_the_front(self):
        profile = self.profile(self.repo({".claude/repo.json": json.dumps({"addonDir": "Zed"})}))
        self.assertEqual([a["name"] for a in profile["addons"]], ["Zed", "Alpha"])
        self.assertEqual(profile["addonDir"], "Zed")
        self.assertEqual(profile["toc"], "Zed/Zed.toc")
        self.assertEqual(profile["specDir"], "Zed_spec")
        self.assertEqual(profile["localeDir"], "Zed/locale")
        self.assertEqual(profile["interfaces"], [11509, 120100])
        self.assertEqual(profile["guardPaths"], ["Zed/", "Alpha/"])
        self.assertEqual(profile["warnings"], [])

    def test_override_naming_an_undetected_folder_stands_in_for_the_core(self):
        root = self.repo({".claude/repo.json": json.dumps({"addonDir": "Other"})})
        profile = self.profile(root)
        self.assertEqual(profile["addonDir"], "Other")
        self.assertEqual(profile["toc"], "Alpha/Alpha.toc")
        self.assertEqual([a["name"] for a in profile["addons"]], ["Other", "Zed"])


class TestSingleAddonProfile(MultiRepoMixin, unittest.TestCase):
    def test_has_exactly_one_entry_matching_the_singular_fields(self):
        root = _helpers.fixture_repo("addon_full")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        profile = self.profile(root)
        (entry,) = profile["addons"]
        for singular, plural in (("addonDir", "dir"), ("toc", "toc"), ("specDir", "specDir"),
                                 ("localeDir", "localeDir"), ("interfaces", "interfaces")):
            self.assertEqual(entry[plural], profile[singular])
        self.assertEqual(profile["guardPaths"], ["Addon/"])
        cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--text", cwd=root)
        self.assertNotIn("addons:", cp.stdout)

    def test_non_addon_repo_has_no_addons(self):
        root = _helpers.fixture_repo("gotool")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.assertEqual(self.profile(root)["addons"], [])


class TestI18nSelector(MultiRepoMixin, unittest.TestCase):
    def i18n(self, root: Path, *args: str):
        return _helpers.run_script("i18n.py", *args, "--root", str(root), cwd=root)

    def read(self, root: Path, addon: str) -> str:
        return (root / addon / "locale" / "enUS.lua").read_text(encoding="utf-8")

    def test_add_defaults_to_the_core(self):
        root = self.make_repo()
        before = self.read(root, "Addon_Mod")
        cp = self.i18n(root, "add", "--key", "K", "--text", "v", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(_helpers.json_out(cp)["addon"], "Addon")
        self.assertIn('L["K"]', self.read(root, "Addon"))
        self.assertEqual(self.read(root, "Addon_Mod"), before)

    def test_add_to_a_module(self):
        root = self.make_repo()
        before = self.read(root, "Addon")
        cp = self.i18n(root, "add", "--addon", "Addon_Mod", "--key", "K", "--text", "v", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(_helpers.json_out(cp)["file"], "Addon_Mod/locale/enUS.lua")
        self.assertIn('--#region next\nL["K"] = "v"', self.read(root, "Addon_Mod"))
        self.assertEqual(self.read(root, "Addon"), before)

    def test_translations_and_regions_read_the_selected_addon(self):
        root = self.make_repo()
        cp = self.i18n(root, "translations", "--addon", "Addon_Mod", "--key", "Mod Key")
        self.assertEqual((cp.returncode, cp.stdout.strip()), (1, "deDE"))
        self.assertEqual(self.i18n(root, "translations", "--key", "Mod Key").returncode, 0)
        cp = self.i18n(root, "regions", "--addon", "Addon_Mod")
        self.assertEqual(cp.stdout.strip(), "1.2.0")

    def test_unknown_or_localeless_addon_is_a_usage_error_listing_valid_names(self):
        root = self.make_repo()
        for name in ("Nope", "Addon_Bare"):
            cp = self.i18n(root, "regions", "--addon", name)
            self.assertEqual(cp.returncode, 2, name)
            self.assertIn("valid: Addon, Addon_Mod", cp.stderr)

    def test_core_without_locale_points_at_the_selector(self):
        root = self.make_repo()
        shutil.rmtree(root / "Addon" / "locale")
        cp = self.i18n(root, "regions")
        self.assertEqual(cp.returncode, 2)
        self.assertIn("pass --addon: Addon_Mod", cp.stderr)


class TestPackagedModule(MultiRepoMixin, unittest.TestCase):
    def test_a_module_only_change_is_packaged(self):
        root = self.make_repo()
        cp = _helpers.run_script(
            "pr.py", "touches-packaged", "--files", "Addon_Mod/Mod.lua", "--json", cwd=root
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertTrue(_helpers.json_out(cp)["packaged"])

    def test_a_module_spec_change_is_not_packaged(self):
        root = self.make_repo()
        cp = _helpers.run_script(
            "pr.py", "touches-packaged", "--files", "Addon_Mod_spec/Mod_spec.lua", "--json", cwd=root
        )
        self.assertFalse(_helpers.json_out(cp)["packaged"])

    def test_commit_hook_requires_checks_for_a_staged_module_change(self):
        root = self.make_repo()
        _git(root, "switch", "-c", "feat/mod")
        (root / "Addon_Mod" / "Mod.lua").write_text("return 1\n", encoding="utf-8")
        _git(root, "add", "Addon_Mod/Mod.lua")
        payload = {"tool_name": "Bash", "cwd": str(root), "tool_input": {"command": "git commit -m 'feat: x'"}}
        cp = _helpers.run_script("guard_commit.py", cwd=root, stdin=json.dumps(payload))
        self.assertEqual(cp.returncode, 2, cp.stderr)
        self.assertIn("R4 blocked", cp.stderr)


class MultiDeckCase(test_deck.DeckTestCase):
    def setUp(self):
        super().setUp()
        (self.repo / "Addon_Mod").mkdir()
        (self.repo / "Addon_Mod" / "Addon_Mod.toc").write_text("## Interface: 11509\n", encoding="utf-8")

    def build(self, *names: str):
        for name in names:
            out = self.repo / ".release" / name
            out.mkdir(parents=True)
            (out / f"{name}.toc").write_text(f"## Version: v9-{name}\n", encoding="utf-8")

    def addons_dir(self) -> Path:
        return self.device / test_deck.WOW / "_retail_" / "Interface" / "AddOns"


class TestMultiDeploy(MultiDeckCase):
    def test_syncs_every_addon(self):
        self.build("Addon", "Addon_Mod")
        self.install("_retail_")
        cp = self.run_deck("deploy", "--no-build", "--flavors", "retail", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(_helpers.json_out(cp)["addons"], ["Addon", "Addon_Mod"])
        for name in ("Addon", "Addon_Mod"):
            toc = self.addons_dir() / name / f"{name}.toc"
            self.assertEqual(toc.read_text(encoding="utf-8"), f"## Version: v9-{name}\n")

    def test_one_missing_build_syncs_nothing(self):
        self.build("Addon")
        self.install("_retail_")
        cp = self.run_deck("deploy", "--no-build")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("Addon_Mod", cp.stderr)
        toc = self.addons_dir() / "Addon" / "Addon.toc"
        self.assertEqual(toc.read_text(encoding="utf-8"), "## Version: v1\n")

    def test_status_reports_every_version(self):
        self.install("_retail_")
        cp = self.run_deck("status", "--flavors", "retail", "--json")
        (row,) = _helpers.json_out(cp)["flavors"]
        self.assertEqual(row["addonVersion"], "v1")
        self.assertEqual(
            row["addons"], [{"name": "Addon", "version": "v1"}, {"name": "Addon_Mod", "version": None}]
        )
        text = self.run_deck("status", "--flavors", "retail").stdout.splitlines()
        self.assertEqual(len(text), 2)
        self.assertIn("Addon_Mod: addon not installed", text[1])


class TestMultiBugs(MultiDeckCase):
    def setUp(self):
        super().setUp()
        # A module whose name does not contain the core's.
        (self.repo / "Other").mkdir()
        (self.repo / "Other" / "Other.toc").write_text("## Interface: 11509\n", encoding="utf-8")
        self.install(
            "_retail_",
            sv=test_deck.SAVED,
            bugs=test_deck.bug_db({"message": "Interface/AddOns/Other/x.lua:1: boom", "time": 100}),
        )

    def test_an_error_in_any_addon_counts(self):
        cp = self.run_deck("bugs", "--flavor", "retail", "--json")
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertEqual(len(_helpers.json_out(cp)["matching"]), 1)
        matrix = _helpers.json_out(self.run_deck("matrix", "--flavors", "retail", "--json"))
        self.assertEqual(matrix["flavors"][0]["bugs"], 1)

    def test_match_narrows_to_the_given_text(self):
        cp = self.run_deck("bugs", "--flavor", "retail", "--match", "Addon_Mod", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)


class TestSingleAddonDeckText(test_deck.DeckTestCase):
    def test_status_and_deploy_text_have_no_multi_addon_lines(self):
        self.install("_retail_")
        out = self.repo / ".release" / "Addon"
        out.mkdir(parents=True)
        (out / "Addon.toc").write_text("## Version: v1\n", encoding="utf-8")
        status = self.run_deck("status", "--flavors", "retail").stdout
        self.assertEqual(status, "retail           closed   v1  companions: none\n")
        deploy = self.run_deck("deploy", "--no-build", "--flavors", "retail").stdout
        self.assertEqual(deploy, "retail           synced\n")


if __name__ == "__main__":
    unittest.main()
