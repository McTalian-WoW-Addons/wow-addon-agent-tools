import json
import shutil
import unittest

import _helpers
import _common as C


class TestAddonFull(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("addon_full", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(self.root), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.profile = _helpers.json_out(cp)

    def test_kind_and_addon_dir(self):
        self.assertEqual(self.profile["kind"], "addon")
        self.assertEqual(self.profile["addonDir"], "Addon")
        self.assertEqual(self.profile["toc"], "Addon/Addon.toc")
        self.assertEqual(self.profile["specDir"], "Addon_spec")
        self.assertEqual(self.profile["localeDir"], "Addon/locale")

    def test_interfaces_and_flavors(self):
        self.assertEqual(self.profile["interfaces"], [11509, 20506, 50504, 120100])
        names = [f["name"] for f in self.profile["flavors"]]
        self.assertEqual(names, ["classic_era", "tbc_anniversary", "mop_classic", "retail"])
        refs = [f["ref"] for f in self.profile["flavors"]]
        self.assertEqual(
            refs, ["classic_era", "origin/classic_anniversary", "classic", "live"]
        )

    def test_has_all_true_except_wbt_binary(self):
        has = self.profile["has"]
        for key in ("tests", "i18n", "trunk", "tocCheck", "untrackedCheck", "allChecks"):
            self.assertTrue(has[key], key)
        self.assertIn("wbtBinary", has)

    def test_no_verify_and_no_ingame_tests(self):
        self.assertIsNone(self.profile["verify"])
        self.assertFalse(self.profile["has"]["ingameTests"])

    def test_ci(self):
        self.assertEqual(
            self.profile["ci"],
            {"prChecks": True, "releaseChecks": True, "ci": False, "tocUpdater": False},
        )

    def test_checks_canonical_order(self):
        self.assertEqual(
            self.profile["checks"],
            [
                {"name": "test", "cmd": "make test"},
                {"name": "i18n", "cmd": "make all_checks"},
                {"name": "toc", "cmd": "make toc_check"},
                {"name": "untracked", "cmd": "make check_untracked_files"},
                {"name": "trunk", "cmd": "./trunk check --no-fix"},
            ],
        )

    def test_guard_paths_and_overrides(self):
        self.assertEqual(self.profile["guardPaths"], ["Addon/"])
        self.assertEqual(self.profile["localeVersionStyle"], "")
        self.assertEqual(self.profile["overrides"], {})


class TestAddonMin(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("addon_min", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(self.root), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.profile = _helpers.json_out(cp)

    def test_one_flavor_retail(self):
        names = [f["name"] for f in self.profile["flavors"]]
        self.assertEqual(names, ["retail"])

    def test_has_flags(self):
        has = self.profile["has"]
        self.assertFalse(has["tests"])
        self.assertFalse(has["i18n"])
        self.assertFalse(has["trunk"])
        self.assertFalse(has["allChecks"])
        self.assertFalse(has["untrackedCheck"])

    def test_checks_only_toc(self):
        self.assertEqual(self.profile["checks"], [{"name": "toc", "cmd": "make toc_check"}])

    def test_spec_and_locale_dir_null(self):
        self.assertIsNone(self.profile["specDir"])
        self.assertIsNone(self.profile["localeDir"])


class TestForeverFlavor(unittest.TestCase):
    def test_forever_and_classic_era_both_detected(self):
        root = _helpers.make_temp_repo(
            {
                "Makefile": "toc_check:\n\t@true\n",
                "Addon/Addon.toc": "## Interface: 11509, 16001, 120100\n## Title: Addon\nCore.lua\n",
                "Addon/Core.lua": "return {}\n",
            },
            commits=[{"message": "chore: init"}],
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        flavors = _helpers.json_out(cp)["flavors"]
        self.assertEqual(
            [(f["interface"], f["name"], f["ref"]) for f in flavors],
            [
                (11509, "classic_era", "classic_era"),
                (16001, "forever", "origin/forever"),
                (120100, "retail", "live"),
            ],
        )


class TestLib(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("lib", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(self.root), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.profile = _helpers.json_out(cp)

    def test_kind_lib(self):
        self.assertEqual(self.profile["kind"], "lib")
        self.assertIsNone(self.profile["addonDir"])
        self.assertIsNone(self.profile["toc"])
        self.assertEqual(self.profile["interfaces"], [])
        self.assertEqual(self.profile["flavors"], [])

    def test_has_tests_true(self):
        self.assertTrue(self.profile["has"]["tests"])

    def test_checks_only_test(self):
        self.assertEqual(self.profile["checks"], [{"name": "test", "cmd": "make test"}])

    def test_guard_paths_empty(self):
        self.assertEqual(self.profile["guardPaths"], [])

    def test_spec_dir_generic(self):
        self.assertEqual(self.profile["specDir"], "LibThing_spec")


class TestLibNoBusted(unittest.TestCase):
    """No .busted file: has.tests/kind=lib come from a *_spec dir + a make test target."""

    def setUp(self):
        self.root = _helpers.fixture_repo("lib_nobusted", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(self.root), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.profile = _helpers.json_out(cp)

    def test_no_busted_file_present(self):
        self.assertFalse((self.root / ".busted").exists())

    def test_kind_lib(self):
        self.assertEqual(self.profile["kind"], "lib")
        self.assertIsNone(self.profile["addonDir"])
        self.assertIsNone(self.profile["toc"])

    def test_has_tests_true_via_widened_rule(self):
        self.assertTrue(self.profile["has"]["tests"])

    def test_spec_dir(self):
        self.assertEqual(self.profile["specDir"], "LibThing_spec")

    def test_checks_only_test(self):
        self.assertEqual(self.profile["checks"], [{"name": "test", "cmd": "make test"}])


LIB_FOLDER = {
    "LibThing/LibThing.lua": "local lib = {}\n",
    "LibThing/lib.xml": "<Ui/>\n",
}


def _profile(name, extra=None, repo_json=None):
    files = dict(extra or {})
    if repo_json is not None:
        files[".claude/repo.json"] = json.dumps(repo_json)
    root = _helpers.fixture_repo(name, extra=files, commits=[{"message": "chore: init"}])
    cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
    shutil.rmtree(root, ignore_errors=True)
    return cp


class TestLibLayout(unittest.TestCase):
    """A toc-less library folder stands in for the addon dir."""

    def test_detected_with_spec_dir(self):
        cp = _profile("lib", {**LIB_FOLDER, "spec/a_spec.lua": "\n"})
        self.assertEqual(cp.returncode, 0, cp.stderr)
        p = _helpers.json_out(cp)
        self.assertEqual(p["kind"], "lib")
        self.assertEqual(p["addonDir"], "LibThing")
        self.assertIsNone(p["toc"])
        self.assertEqual(p["guardPaths"], ["LibThing/"])
        self.assertEqual(p["flavors"], [])
        self.assertEqual(
            p["addons"],
            [
                {
                    "name": "LibThing",
                    "dir": "LibThing",
                    "toc": None,
                    "specDir": "LibThing_spec",
                    "localeDir": None,
                    "interfaces": [],
                }
            ],
        )

    def test_plain_spec_dir(self):
        root = _helpers.fixture_repo(
            "lib", extra={**LIB_FOLDER, "spec/a_spec.lua": "\n"}, commits=[{"message": "x"}]
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        shutil.rmtree(root / "LibThing_spec")
        cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
        p = _helpers.json_out(cp)
        self.assertEqual(p["specDir"], "spec")
        self.assertEqual(p["addons"][0]["specDir"], "spec")

    def test_without_spec_dir(self):
        root = _helpers.fixture_repo("lib", extra=LIB_FOLDER, commits=[{"message": "x"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        shutil.rmtree(root / "LibThing_spec")
        cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
        p = _helpers.json_out(cp)
        self.assertEqual(p["addonDir"], "LibThing")
        self.assertIsNone(p["specDir"])
        self.assertIsNone(p["addons"][0]["specDir"])

    def test_root_level_lib_unchanged(self):
        p = _helpers.json_out(_profile("lib"))
        self.assertIsNone(p["addonDir"])
        self.assertEqual(p["addons"], [])
        self.assertEqual(p["guardPaths"], [])

    def test_folder_with_toc_is_an_addon_not_a_lib(self):
        p = _helpers.json_out(_profile("addon_full"))
        self.assertEqual(p["kind"], "addon")
        self.assertEqual(p["addons"][0]["interfaces"], [11509, 20506, 50504, 120100])


class TestLibOverrides(unittest.TestCase):
    def test_flavors_and_spec_dir_override(self):
        cp = _profile(
            "lib",
            LIB_FOLDER,
            {"specDir": "LibThing_spec", "flavors": [11509, 120100]},
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        p = _helpers.json_out(cp)
        self.assertEqual([f["name"] for f in p["flavors"]], ["classic_era", "retail"])
        self.assertEqual(p["interfaces"], [11509, 120100])
        self.assertEqual(p["addons"][0]["interfaces"], [11509, 120100])
        self.assertEqual(p["specDir"], "LibThing_spec")

    def test_spec_dir_override_reaches_the_entry(self):
        extra = {**LIB_FOLDER, "tests/a_spec.lua": "\n"}
        p = _helpers.json_out(_profile("lib", extra, {"specDir": "tests"}))
        self.assertEqual(p["specDir"], "tests")
        self.assertEqual(p["addons"][0]["specDir"], "tests")

    def test_addon_dir_override_names_the_lib_folder(self):
        extra = {**LIB_FOLDER, "Other/Other.lua": "\n"}
        p = _helpers.json_out(_profile("lib", extra, {"addonDir": "Other"}))
        self.assertEqual(p["addons"][0]["dir"], "Other")
        self.assertEqual(p["addonDir"], "Other")
        self.assertEqual(p["addons"][0]["dir"], "Other")

    def test_flavors_override_on_an_addon(self):
        p = _helpers.json_out(_profile("addon_full", None, {"flavors": [11509]}))
        self.assertEqual([f["name"] for f in p["flavors"]], ["classic_era"])
        self.assertEqual(p["addons"][0]["interfaces"], [11509])

    def test_bad_flavors_exit_usage(self):
        for bad in ("11509", ["classic_era"], [True], [], [-11509], [0]):
            cp = _profile("lib", LIB_FOLDER, {"flavors": bad})
            self.assertEqual(cp.returncode, C.USAGE, bad)
            self.assertIn("flavors must be a non-empty list of positive interface", cp.stderr)

    def test_unknown_flavor_number_names_it(self):
        cp = _profile("lib", LIB_FOLDER, {"flavors": [11509, 99999]})
        self.assertEqual(cp.returncode, C.USAGE)
        self.assertIn("unknown interface number: 99999", cp.stderr)



class TestLibKindAndPick(unittest.TestCase):
    def test_kind_override_lib_triggers_detection(self):
        # No tests, so the kind is detected as unknown; the override makes it a lib.
        root = _helpers.fixture_repo("lib", extra=LIB_FOLDER, commits=[{"message": "x"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for name in ("Makefile", ".busted"):
            (root / name).unlink(missing_ok=True)
        shutil.rmtree(root / "LibThing_spec")
        (root / ".claude").mkdir(exist_ok=True)
        (root / ".claude" / "repo.json").write_text('{"kind": "lib"}', encoding="utf-8")
        p = _helpers.json_out(
            _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
        )
        self.assertEqual(p["kind"], "lib")
        self.assertEqual(p["addonDir"], "LibThing")
        self.assertEqual(p["guardPaths"], ["LibThing/"])
        self.assertEqual(p["addons"][0]["dir"], "LibThing")

    def test_kind_override_lib_leaves_an_addon_repo_alone(self):
        base = _helpers.json_out(_profile("addon_full"))
        p = _helpers.json_out(_profile("addon_full", None, {"kind": "lib"}))
        self.assertEqual(p["addons"], base["addons"])
        self.assertEqual(p["addonDir"], base["addonDir"])
        self.assertEqual(p["guardPaths"], base["guardPaths"])

    def test_embeds_folder_is_never_the_library(self):
        extra = {"Libs/lib.xml": "<Ui/>\n", "Libs/Libs.lua": "\n", "tools/lib.xml": "\n"}
        p = _helpers.json_out(_profile("lib", extra))
        self.assertIsNone(p["addonDir"])
        self.assertEqual(p["addons"], [])
        self.assertEqual(p["guardPaths"], [])

    def test_embeds_beside_the_library(self):
        extra = {**LIB_FOLDER, "Libs/lib.xml": "<Ui/>\n"}
        self.assertEqual(_helpers.json_out(_profile("lib", extra))["addonDir"], "LibThing")

    def test_several_candidates_without_a_name_match_give_none(self):
        extra = {**LIB_FOLDER, "Other/Other.lua": "\n"}
        p = _helpers.json_out(_profile("lib", extra))
        self.assertIsNone(p["addonDir"])

    def test_package_as_picks_among_candidates(self):
        extra = {
            **LIB_FOLDER,
            "Other/Other.lua": "\n",
            ".pkgmeta": "package-as: Other\n\nignore:\n  - spec\n",
        }
        p = _helpers.json_out(_profile("lib", extra))
        self.assertEqual(p["addonDir"], "Other")
        self.assertEqual(p["guardPaths"], ["Other/"])


class TestLibAddonDirOverride(unittest.TestCase):
    def test_two_unnamed_candidates(self):
        extra = {**LIB_FOLDER, "Other/Other.lua": "\n"}
        p = _helpers.json_out(_profile("lib", extra, {"addonDir": "Other"}))
        self.assertEqual(p["addonDir"], "Other")
        self.assertEqual(p["guardPaths"], ["Other/"])
        self.assertEqual(p["addons"][0]["dir"], "Other")

    def test_embeds_named_folder(self):
        extra = {"Libs/Libs.lua": "\n", "Libs/lib.xml": "<Ui/>\n"}
        p = _helpers.json_out(_profile("lib", extra, {"addonDir": "Libs"}))
        self.assertEqual(p["addonDir"], "Libs")
        self.assertEqual(p["guardPaths"], ["Libs/"])
        self.assertEqual(p["addons"][0]["dir"], "Libs")

    def test_addon_repo_with_the_override_stays_as_before(self):
        base = _helpers.json_out(_profile("addon_full", None, {"addonDir": "Addon"}))
        self.assertEqual(base["guardPaths"], ["Addon/"])
        self.assertEqual(base["addons"][0]["toc"], "Addon/Addon.toc")
        cp = _profile("addon_full", None, {"addonDir": "Missing"})
        self.assertEqual(cp.returncode, 0, cp.stderr)



def _forms_repo(name, repo_json):
    """A repo with the folders, files and symlinks the path-form tests name."""
    extra = {
        **LIB_FOLDER,
        "LibThing/sub/x.lua": "\n",
        "Libs/lib.xml": "<Ui/>\n",
        "spec/sub/a.lua": "\n",
        "afile": "x\n",
        ".hidden/h.lua": "\n",
    }
    root = _helpers.fixture_repo(name, extra=extra, commits=[{"message": "x"}])
    (root / ".git" / "x").mkdir()
    (root / "outlink").symlink_to("/tmp")
    (root / "inlink").symlink_to("LibThing/sub")
    (root / "gitlink").symlink_to(".git/x")
    (root / "speclink").symlink_to("spec")
    (root / "spec" / "slink").symlink_to("sub")
    (root / ".claude").mkdir(exist_ok=True)
    (root / ".claude" / "repo.json").write_text(json.dumps(repo_json), encoding="utf-8")
    cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
    shutil.rmtree(root, ignore_errors=True)
    return cp


# value -> None for an error, else the expected guardPaths (addonDir) or specDir.
ADDON_DIR_FORMS = {
    ".": None,
    "": None,
    "LibThing": ["LibThing/"],
    "Libs": ["Libs/"],
    "LibThing/": None,
    "./LibThing": None,
    "LibThing/sub": None,
    "sub/deep": None,
    "../LibThing": None,
    "/tmp": None,
    "outlink": None,
    "inlink": None,
    "gitlink": None,  # symlink to .git/x
    "speclink": None,  # symlink to spec
    "afile": None,
    "LibThing ": None,
    "LibThing\\": None,
    "libthing": None,  # exact name; only repo-name matching ignores case
    "spec": None,
    "LibThing_spec": None,
    ".hidden": None,
    "missing": None,
    "a\x00b": None,
}

SPEC_DIR_FORMS = {
    ".": None,
    "": None,
    "spec": "spec",
    "spec/": None,
    "./spec": None,
    "spec/sub": "spec/sub",
    "sub/deep": None,
    "../spec": None,
    "/tmp": None,
    "outlink": None,
    "inlink": None,
    "gitlink": None,
    "speclink": None,
    "spec/slink": None,  # symlink inside the path
    "afile": None,
    "spec ": None,
    "Spec": None,
    "Libs": "Libs",
    "LibThing_spec": "LibThing_spec",
    "missing": None,
    "a\x00b": None,
}


class TestPathForms(unittest.TestCase):
    def test_addon_dir_forms_in_a_lib_repo(self):
        for value, want in ADDON_DIR_FORMS.items():
            with self.subTest(addonDir=value):
                cp = _forms_repo("lib", {"addonDir": value})
                if want is None:
                    self.assertEqual(cp.returncode, C.USAGE, cp.stdout)
                    self.assertIn(f"addonDir is not an allowed existing folder: {value!r}", cp.stderr)
                else:
                    self.assertEqual(cp.returncode, 0, cp.stderr)
                    p = _helpers.json_out(cp)
                    self.assertEqual(p["guardPaths"], want)
                    self.assertEqual(p["addonDir"], value)
                    self.assertEqual(p["addons"][0]["dir"], value)

    def test_spec_dir_forms(self):
        for value, want in SPEC_DIR_FORMS.items():
            with self.subTest(specDir=value):
                cp = _forms_repo("lib", {"specDir": value})
                if want is None:
                    self.assertEqual(cp.returncode, C.USAGE, cp.stdout)
                    self.assertIn(f"specDir is not an allowed existing folder: {value!r}", cp.stderr)
                else:
                    self.assertEqual(cp.returncode, 0, cp.stderr)
                    p = _helpers.json_out(cp)
                    self.assertEqual(p["specDir"], want)
                    self.assertEqual(p["addons"][0]["specDir"], want)

    def test_addon_dir_forms_in_a_toc_repo_are_not_validated(self):
        base = _helpers.json_out(_forms_repo("addon_full", {}))
        for value in ADDON_DIR_FORMS:
            with self.subTest(addonDir=value):
                cp = _forms_repo("addon_full", {"addonDir": value})
                self.assertEqual(cp.returncode, 0, cp.stderr)
                self.assertEqual(_helpers.json_out(cp)["guardPaths"], base["guardPaths"])

    def test_spec_dir_forms_in_a_toc_repo_are_validated(self):
        # LibThing_spec exists only in the lib fixture.
        for value, want in SPEC_DIR_FORMS.items():
            if value == "LibThing_spec":
                continue
            with self.subTest(specDir=value):
                cp = _forms_repo("addon_full", {"specDir": value})
                self.assertEqual(cp.returncode == 0, want is not None, cp.stderr)


class TestPlainSpecInGoTool(unittest.TestCase):
    def test_go_tool_with_plain_spec_gets_spec_dir_and_tests(self):
        extra = {"spec/a_spec.lua": "\n"}
        root = _helpers.fixture_repo("gotool", extra=extra, commits=[{"message": "x"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        p = _helpers.json_out(
            _helpers.run_script("repo_profile.py", "--root", str(root), "--json", cwd=root)
        )
        self.assertEqual(p["kind"], "go-tool")
        self.assertEqual(p["specDir"], "spec")
        self.assertTrue(p["has"]["tests"])


class TestGoTool(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("gotool", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(self.root), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.profile = _helpers.json_out(cp)

    def test_kind_go_tool(self):
        self.assertEqual(self.profile["kind"], "go-tool")

    def test_checks(self):
        self.assertEqual(
            self.profile["checks"],
            [{"name": "test", "cmd": "make test"}, {"name": "trunk", "cmd": "./trunk check --no-fix"}],
        )

    def test_guard_paths(self):
        self.assertEqual(
            self.profile["guardPaths"], ["cmd/", "internal/", "go.mod", "go.sum"]
        )


class TestOverride(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("override", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(self.root), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.profile = _helpers.json_out(cp)

    def test_checks_replaced(self):
        self.assertEqual(self.profile["checks"], [{"name": "only", "cmd": "make test"}])

    def test_guard_paths_and_style(self):
        self.assertEqual(self.profile["guardPaths"], ["Addon/", "extras/"])
        self.assertEqual(self.profile["localeVersionStyle"], "v")

    def test_overrides_field(self):
        self.assertEqual(
            self.profile["overrides"],
            {
                "checks": [{"name": "only", "cmd": "make test"}],
                "guardPaths": ["Addon/", "extras/"],
                "localeVersionStyle": "v",
                "skipChecks": ["toc"],
            },
        )

    def test_unknown_override_key_exits_usage(self):
        (self.root / ".claude" / "repo.json").write_text('{"nope": 1}\n', encoding="utf-8")
        cp = _helpers.run_script(
            "repo_profile.py", "--root", str(self.root), "--json", cwd=self.root
        )
        self.assertEqual(cp.returncode, C.USAGE)
        self.assertIn("unknown key in .claude/repo.json: nope", cp.stderr)


VERIFY = {
    "command": "/addon verify",
    "suite": "Verify",
    "alsoRead": ["Smoke Test", "Integration Test"],
    "full": "all",
    "list": "list",
    "noReload": "noreload",
    "endsWith": "reload-click",
    "stepsFile": "Addon/GameTesting/VerifyAll.lua",
    "doc": "docs/agent/verification.md",
}


class TestVerify(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("verify", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def _run(self):
        return _helpers.run_script(
            "repo_profile.py", "--root", str(self.root), "--json", cwd=self.root
        )

    def _write(self, config):
        (self.root / ".claude" / "repo.json").write_text(json.dumps(config), encoding="utf-8")

    def _profile(self):
        cp = self._run()
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return _helpers.json_out(cp)

    def _assert_rejected(self, verify, message):
        self._write({"verify": verify})
        cp = self._run()
        self.assertEqual(cp.returncode, C.USAGE, cp.stdout)
        self.assertIn(message, cp.stderr)

    def test_fixture_profile(self):
        profile = self._profile()
        self.assertEqual(profile["verify"], VERIFY)
        self.assertTrue(profile["has"]["ingameTests"])

    def test_optional_keys_default_to_empty(self):
        required = {k: VERIFY[k] for k in ("command", "suite", "endsWith", "stepsFile")}
        self._write({"verify": required})
        self.assertEqual(
            self._profile()["verify"],
            {**required, "full": None, "list": None, "noReload": None, "doc": None, "alsoRead": []},
        )

    def test_reload_typed_accepted(self):
        self._write({"verify": {**VERIFY, "endsWith": "reload-typed"}})
        self.assertEqual(self._profile()["verify"]["endsWith"], "reload-typed")

    def test_unknown_sub_key(self):
        self._assert_rejected(
            {**VERIFY, "nope": 1}, "unknown key in .claude/repo.json: verify.nope"
        )

    def test_not_an_object(self):
        for value in ("/addon verify", None):
            self._assert_rejected(value, "verify must be an object")

    def test_missing_required_key(self):
        for key in ("command", "suite", "endsWith", "stepsFile"):
            partial = {k: v for k, v in VERIFY.items() if k != key}
            self._assert_rejected(partial, f"verify.{key} is required")

    def test_command_must_start_with_slash(self):
        for value in ("addon verify", "", 1):
            self._assert_rejected({**VERIFY, "command": value}, "verify.command must start with /")

    def test_suite_non_empty(self):
        for value in ("", "  ", 1):
            self._assert_rejected({**VERIFY, "suite": value}, "verify.suite must be a non-empty")

    def test_ends_with_enum(self):
        self._assert_rejected({**VERIFY, "endsWith": "logout"}, "verify.endsWith must be one of")

    def test_steps_file_must_exist(self):
        for value in ("Addon/GameTesting/Missing.lua", "Addon/GameTesting", ""):
            self._assert_rejected(
                {**VERIFY, "stepsFile": value}, "verify.stepsFile does not exist"
            )

    def test_steps_file_absolute_rejected(self):
        inside = str(self.root.resolve() / VERIFY["stepsFile"])
        self._assert_rejected({**VERIFY, "stepsFile": inside}, "verify.stepsFile must be repo-relative")

    def test_steps_file_outside_repo_rejected(self):
        outside = self.root.parent / f"{self.root.name}-outside.lua"
        outside.write_text("", encoding="utf-8")
        self.addCleanup(outside.unlink)
        link = self.root / "Addon" / "GameTesting" / "Link.lua"
        link.symlink_to(outside)
        for value in (f"../{outside.name}", "Addon/GameTesting/Link.lua"):
            self._assert_rejected(
                {**VERIFY, "stepsFile": value}, "verify.stepsFile resolves outside the repo"
            )

    def test_optional_strings_typed(self):
        for key in ("full", "list", "noReload", "doc"):
            self._assert_rejected({**VERIFY, key: ""}, f"verify.{key} must be a non-empty string")

    def test_also_read_typed(self):
        for value in ("Smoke Test", ["Smoke Test", ""], [1]):
            self._assert_rejected({**VERIFY, "alsoRead": value}, "verify.alsoRead must be a list")

    def test_ingame_tests_follows_core_override(self):
        module = self.root / "Zed"
        (module / "GameTesting").mkdir(parents=True)
        (module / "Zed.toc").write_text("## Interface: 120100\n", encoding="utf-8")
        shutil.rmtree(self.root / "Addon" / "GameTesting")
        self._write({})
        self.assertFalse(self._profile()["has"]["ingameTests"])
        self._write({"addonDir": "Zed"})
        self.assertTrue(self._profile()["has"]["ingameTests"])


class TestTextOutput(unittest.TestCase):
    def test_text_smoke(self):
        root = _helpers.fixture_repo("addon_full", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(root), "--text", cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("kind: addon", cp.stdout)
        self.assertIn("addonDir: Addon", cp.stdout)

    def test_default_is_text(self):
        root = _helpers.fixture_repo("addon_min", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("repo_profile.py", "--root", str(root), cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("kind: addon", cp.stdout)


if __name__ == "__main__":
    unittest.main()


class TestTrunkFallback(unittest.TestCase):
    def test_trunk_yaml_without_launcher_uses_global_cli(self):
        import shutil, tempfile
        from pathlib import Path
        src = Path(__file__).parent / "fixtures" / "addon_full"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            shutil.copytree(src, root)
            (root / "trunk").unlink()
            (root / ".trunk").mkdir(exist_ok=True)
            (root / ".trunk" / "trunk.yaml").write_text("version: 0.1\n")
            import repo_profile
            profile = repo_profile.build_profile(root)
            self.assertTrue(profile["has"]["trunk"])
            trunk = [c for c in profile["checks"] if c["name"] == "trunk"]
            self.assertEqual(trunk, [{"name": "trunk", "cmd": "trunk check --no-fix"}])

