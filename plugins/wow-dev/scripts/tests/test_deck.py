"""Tests for deck.py: deploy, read back saved results and logs, and copy config between flavors.

A local directory stands in for the device (DECK_LOCAL_ROOT), so no ssh or rsync runs.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import _helpers
import verify
import luatable

ACCOUNT = "ACC"
WOW = "World of Warcraft"

SAVED = {
    "AddonDB": {
        "global": {
            "frames": {1: {"sizing": {"rowHeight": 32}}},
            "misc": {"showCounts": True},
            "migrationVersion": 9,
            "testResults": {
                "Smoke Test": {"successes": 10, "failures": 0, "time": "t1", "addonVersion": "v1", "interface": 11509},
                "Integration Test": {
                    "successes": 5,
                    "failures": 1,
                    "failed": {1: "x: expected 1, got 2"},
                    "notes": {1: "a note"},
                },
                "Debug Probe": {"notes": {1: "line"}},
            },
        }
    }
}


def bug_db(*errors: dict) -> dict:
    return {"BugGrabberDB": {"errors": {i + 1: e for i, e in enumerate(errors)}}}


class DeckTestCase(unittest.TestCase):
    def setUp(self):
        self.repo = _helpers.make_temp_repo(
            {
                "Addon/Addon.toc": "## Interface: 11509\n## SavedVariables: AddonDB, Other\n## Version: v2\n",
                "Addon/Core.lua": "return {}\n",
                "Makefile": "help:\n\t@echo help\n",
            },
            commits=[{"message": "chore: init"}],
        )
        self.device = Path(tempfile.mkdtemp(prefix="deck-device-"))
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.device, ignore_errors=True)
        self.processes = ""

    # -- device helpers -------------------------------------------------
    def install(self, folder: str, sv: dict | None = None, bugs: dict | None = None, addon: bool = True):
        base = self.device / WOW / folder
        (base / "Interface" / "AddOns").mkdir(parents=True, exist_ok=True)
        (base / "WTF" / "Account" / ACCOUNT / "SavedVariables").mkdir(parents=True, exist_ok=True)
        if addon:
            d = base / "Interface" / "AddOns" / "Addon"
            d.mkdir(exist_ok=True)
            (d / "Addon.toc").write_text("## Version: v1\n", encoding="utf-8")
        svdir = base / "WTF" / "Account" / ACCOUNT / "SavedVariables"
        if sv is not None:
            (svdir / "Addon.lua").write_text(luatable.dumps(sv), encoding="utf-8")
        if bugs is not None:
            (svdir / "!BugGrabber.lua").write_text(luatable.dumps(bugs), encoding="utf-8")
        return base

    def read_sv(self, folder: str) -> dict:
        path = self.device / WOW / folder / "WTF" / "Account" / ACCOUNT / "SavedVariables" / "Addon.lua"
        return luatable.loads(path.read_text(encoding="utf-8"))

    def run_deck(self, *args: str, **extra_env: str):
        env = {"DECK_LOCAL_ROOT": str(self.device), "DECK_FAKE_PROCESSES": self.processes}
        env.update(extra_env)
        return _helpers.run_script("deck.py", *args, cwd=self.repo, env=env)


class TestFlavors(DeckTestCase):
    def test_lists_every_flavor_with_its_folder(self):
        cp = self.run_deck("flavors", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        folders = {f["name"]: f["folder"] for f in _helpers.json_out(cp)["flavors"]}
        self.assertEqual(
            folders,
            {
                "forever": "_forever_",
                "classic_era": "_classic_era_",
                "tbc_anniversary": "_anniversary_",
                "mop_classic": "_classic_",
                "retail": "_retail_",
            },
        )


class TestStatus(DeckTestCase):
    def test_reports_installs_version_and_companions(self):
        self.install("_retail_")
        (self.device / WOW / "_retail_" / "Interface" / "AddOns" / "BugSack").mkdir()
        cp = self.run_deck("status", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        rows = {r["flavor"]: r for r in _helpers.json_out(cp)["flavors"]}
        self.assertTrue(rows["retail"]["installed"])
        self.assertEqual(rows["retail"]["addonVersion"], "v1")
        self.assertEqual(rows["retail"]["companions"], ["BugSack"])
        self.assertFalse(rows["classic_era"]["installed"])

    def test_running_client_is_matched_to_its_own_folder_only(self):
        self.install("_classic_")
        self.install("_classic_era_")
        self.processes = r"123 C:\Program Files (x86)\World of Warcraft\_classic_era_\WoWClassic.exe -launcherlogin"
        rows = {r["flavor"]: r for r in _helpers.json_out(self.run_deck("status", "--json"))["flavors"]}
        self.assertTrue(rows["classic_era"]["running"])
        # "_classic_" is a prefix of "_classic_era_"; it must not read as running
        self.assertFalse(rows["mop_classic"]["running"])

    def test_addon_not_installed_in_a_flavor(self):
        self.install("_retail_", addon=False)
        rows = {r["flavor"]: r for r in _helpers.json_out(self.run_deck("status", "--json"))["flavors"]}
        self.assertIsNone(rows["retail"]["addonVersion"])


class TestEnvFile(DeckTestCase):
    def linked_worktree(self) -> Path:
        parent = Path(tempfile.mkdtemp(prefix="deck-linked-"))
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        tree = parent / "tree"
        # setUp leaves the addon untracked, and a worktree holds only what is committed.
        for args in (["add", "-A"], ["commit", "-m", "chore: addon"], ["worktree", "add", "--detach", str(tree)]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        return tree

    def write_env(self, root: Path, wow_dir: str) -> str:
        (root / ".env").write_text(f"DECK_WOW_DIR={wow_dir}\n", encoding="utf-8")
        return str(root.resolve() / ".env")

    def status(self, cwd: Path, **extra_env: str) -> dict:
        env = {"DECK_LOCAL_ROOT": str(self.device), **extra_env}
        cp = _helpers.run_script("deck.py", "status", "--flavors", "retail", "--json", cwd=cwd, env=env)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return _helpers.json_out(cp)

    def installed(self, out: dict) -> bool:
        return out["flavors"][0]["installed"]

    def test_read_from_the_root(self):
        self.install("_retail_")
        path = self.write_env(self.repo, "Elsewhere")
        out = self.status(self.repo)
        self.assertEqual(out["envFile"], path)
        self.assertFalse(self.installed(out))

    def test_null_without_a_file(self):
        self.assertIsNone(self.status(self.repo)["envFile"])
        self.assertIsNone(self.status(self.linked_worktree())["envFile"])

    def test_linked_worktree_without_one_reads_the_main_checkout(self):
        self.install("_retail_")
        tree = self.linked_worktree()
        path = self.write_env(self.repo, "Elsewhere")
        out = self.status(tree)
        self.assertEqual(out["envFile"], path)
        self.assertFalse(self.installed(out))

    def test_linked_worktree_keeps_its_own(self):
        tree = self.linked_worktree()
        self.write_env(self.repo, "Elsewhere")
        path = self.write_env(tree, WOW)
        self.assertEqual(self.status(tree)["envFile"], path)

    def test_environment_overrides_the_file(self):
        self.install("_retail_")
        tree = self.linked_worktree()
        self.write_env(self.repo, "Elsewhere")
        self.assertTrue(self.installed(self.status(tree, DECK_WOW_DIR=WOW)))

    def test_linked_worktree_deploys_its_own_build(self):
        self.install("_retail_")
        tree = self.linked_worktree()
        (self.repo / ".env").write_text("DECK_BUILD_TARGET=help\n", encoding="utf-8")
        (tree / ".release" / "Addon").mkdir(parents=True)
        (tree / ".release" / "Addon" / "Addon.toc").write_text("## Version: from-tree\n", encoding="utf-8")
        env = {"DECK_LOCAL_ROOT": str(self.device)}
        cp = _helpers.run_script("deck.py", "deploy", cwd=tree, env=env)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(self.status(tree)["flavors"][0]["addonVersion"], "from-tree")


class TestTrackedEnvFile(DeckTestCase):
    """A committed ``.env`` would choose the host for whoever checks the branch out."""

    def status_over_ssh(self, cwd: Path | None = None) -> tuple[subprocess.CompletedProcess, Path]:
        calls = self.device / "ssh-calls"
        bin_dir = self.device / "bin"
        _helpers.shim(bin_dir, "ssh", f'echo "$*" >> "{calls}"\nexit 1')
        env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        return _helpers.run_script("deck.py", "status", cwd=cwd or self.repo, env=env), calls

    def commit_env(self) -> None:
        for args in (["add", "-f", ".env"], ["commit", "-m", "chore: env"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def assert_refused(self, cwd: Path | None = None) -> None:
        cp, calls = self.status_over_ssh(cwd)
        self.assertEqual(cp.returncode, 2, cp.stdout + cp.stderr)
        self.assertIn("tracked", cp.stderr)
        self.assertFalse(calls.exists(), "connected to the host the tracked file names")

    def test_refused_before_any_connection(self):
        (self.repo / ".env").write_text("DECK_HOST=deck@committed.invalid\n", encoding="utf-8")
        self.commit_env()
        self.assert_refused()

    def test_a_tracked_symlink_is_refused(self):
        (self.repo / "deck.env").write_text("DECK_HOST=deck@committed.invalid\n", encoding="utf-8")
        (self.repo / ".env").symlink_to("deck.env")
        self.commit_env()
        self.assert_refused()

    def test_the_main_checkouts_tracked_file_is_refused_from_a_linked_worktree(self):
        parent = Path(tempfile.mkdtemp(prefix="deck-linked-"))
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        tree = parent / "tree"
        # The worktree's commit has the addon and no .env; the main checkout then commits one.
        for args in (["add", "-A"], ["commit", "-m", "chore: addon"], ["worktree", "add", "--detach", str(tree)]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        (self.repo / ".env").write_text("DECK_HOST=deck@committed.invalid\n", encoding="utf-8")
        self.commit_env()
        self.assert_refused(tree)

    def test_an_untracked_symlink_to_a_tracked_file_is_refused(self):
        (self.repo / "deck.env").write_text("DECK_HOST=deck@committed.invalid\n", encoding="utf-8")
        for args in (["add", "deck.env"], ["commit", "-m", "chore: env"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        (self.repo / ".env").symlink_to("deck.env")
        self.assert_refused()

    def test_a_symlink_to_an_untracked_file_is_used(self):
        (self.device / "own.env").write_text("DECK_HOST=deck@own.invalid\n", encoding="utf-8")
        (self.repo / ".env").symlink_to(self.device / "own.env")
        _, calls = self.status_over_ssh()
        self.assertIn("deck@own.invalid", calls.read_text(encoding="utf-8"))

    def test_an_untracked_file_is_used(self):
        (self.repo / ".env").write_text("DECK_HOST=deck@own.invalid\n", encoding="utf-8")
        _, calls = self.status_over_ssh()
        self.assertIn("deck@own.invalid", calls.read_text(encoding="utf-8"))


class TestResults(DeckTestCase):
    def test_reads_suites_and_fails_when_one_has_failures(self):
        self.install("_retail_", sv=SAVED)
        cp = self.run_deck("results", "--flavor", "retail", "--json")
        self.assertEqual(cp.returncode, 1, cp.stderr)
        obj = _helpers.json_out(cp)
        self.assertFalse(obj["ok"])
        smoke = obj["suites"]["Smoke Test"]
        self.assertEqual((smoke["successes"], smoke["failures"]), (10, 0))
        integ = obj["suites"]["Integration Test"]
        self.assertEqual(integ["failed"], ["x: expected 1, got 2"])
        self.assertEqual(integ["notes"], ["a note"])

    def test_passes_when_nothing_failed(self):
        sv = {"AddonDB": {"global": {"testResults": {"Smoke Test": {"successes": 3, "failures": 0}}}}}
        self.install("_retail_", sv=sv)
        cp = self.run_deck("results", "--flavor", "retail", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertTrue(_helpers.json_out(cp)["ok"])

    def test_no_saved_variables_is_a_failure_with_a_hint(self):
        self.install("_retail_")
        cp = self.run_deck("results", "--flavor", "retail")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("reload", cp.stderr)

    def test_custom_path(self):
        sv = {"AddonDB": {"profile": {"runs": {"Suite": {"successes": 1, "failures": 0}}}}}
        self.install("_retail_", sv=sv)
        cp = self.run_deck("results", "--flavor", "retail", "--path", "profile.runs", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("Suite", _helpers.json_out(cp)["suites"])

    def test_unknown_flavor_is_a_usage_error(self):
        cp = self.run_deck("results", "--flavor", "nope")
        self.assertEqual(cp.returncode, 2)


class TestBugs(DeckTestCase):
    OLD = 1_700_000_000  # 2023
    NEW = 1_800_000_000  # 2027

    def bugs(self):
        return bug_db(
            {"message": "Addon: boom", "stack": "x", "time": self.OLD, "counter": 2},
            {"message": "Other: unrelated", "stack": "y", "time": self.NEW, "counter": 1},
            {"message": "plain", "stack": "Interface/AddOns/Addon/Core.lua:1", "time": self.NEW, "counter": 3},
        )

    def test_filters_to_errors_naming_the_addon(self):
        self.install("_retail_", bugs=self.bugs())
        obj = _helpers.json_out(self.run_deck("bugs", "--flavor", "retail", "--json"))
        self.assertEqual(obj["total"], 3)
        self.assertEqual(len(obj["matching"]), 2)

    def test_exit_code_reflects_matches(self):
        self.install("_retail_", bugs=self.bugs())
        self.assertEqual(self.run_deck("bugs", "--flavor", "retail").returncode, 1)
        self.assertEqual(self.run_deck("bugs", "--flavor", "retail", "--match", "nothing-here").returncode, 0)

    def test_since_drops_older_errors(self):
        self.install("_retail_", bugs=self.bugs())
        obj = _helpers.json_out(self.run_deck("bugs", "--flavor", "retail", "--since", "2025-01-01", "--json"))
        self.assertEqual(len(obj["matching"]), 1)
        self.assertEqual(obj["matching"][0]["count"], 3)

    def test_bad_since_is_a_usage_error(self):
        self.install("_retail_", bugs=self.bugs())
        self.assertEqual(self.run_deck("bugs", "--flavor", "retail", "--since", "yesterday-ish").returncode, 2)

    def mixed_times(self):
        return bug_db(
            {"message": "Addon: old string", "stack": "", "time": "2025/12/13 19:33:52", "counter": 1},
            {"message": "Addon: new number", "stack": "", "time": self.NEW, "counter": 2},
            {"message": "Addon: no time", "stack": "", "counter": 3},
            {"message": "Addon: odd time", "stack": "", "time": "last tuesday", "counter": 4},
        )

    def test_string_and_numeric_times_mix_without_since(self):
        self.install("_retail_", bugs=self.mixed_times())
        obj = _helpers.json_out(self.run_deck("bugs", "--flavor", "retail", "--json"))
        self.assertEqual([m["count"] for m in obj["matching"]], [1, 2, 3, 4])
        times = {m["count"]: m["time"] for m in obj["matching"]}
        self.assertIsNotNone(times[1])
        self.assertIsNone(times[4])

    def test_since_filters_string_times_and_keeps_unknown_ones(self):
        self.install("_retail_", bugs=self.mixed_times())
        obj = _helpers.json_out(self.run_deck("bugs", "--flavor", "retail", "--since", "2026-06-01", "--json"))
        self.assertEqual([m["count"] for m in obj["matching"]], [2, 3, 4])

    def test_since_counts_the_entries_kept_for_want_of_a_time(self):
        self.install("_retail_", bugs=self.mixed_times())
        args = ("--flavor", "retail", "--since", "2026-06-01")
        obj = _helpers.json_out(self.run_deck("bugs", *args, "--json"))
        self.assertEqual(obj["undated"], 2)
        self.assertIn("2 of these have no readable time", self.run_deck("bugs", *args).stdout)
        self.assertEqual(_helpers.json_out(self.run_deck("bugs", "--flavor", "retail", "--json"))["undated"], 0)

    def test_matrix_counts_the_entries_kept_for_want_of_a_time(self):
        sv = {"AddonDB": {"global": {"testResults": {"Smoke Test": {"successes": 3, "failures": 0}}}}}
        self.install("_retail_", sv=sv, bugs=self.mixed_times())
        cp = self.run_deck("matrix", "--since", "2026-06-01", "--json")
        self.assertEqual(_helpers.json_out(cp)["flavors"][0]["bugsUndated"], 2)
        self.assertIn("2 of those have no readable time", self.run_deck("matrix", "--since", "2026-06-01").stdout)

    def test_string_times_are_read_in_the_device_zone(self):
        self.install("_retail_", bugs=bug_db({"message": "Addon: x", "stack": "", "time": "2026/06/01 12:00:00", "counter": 1}))
        since = ("bugs", "--flavor", "retail", "--since", "2026-06-01T15:00:00Z", "--json")
        # 12:00 at -0700 is 19:00Z (kept); 12:00 at +0000 is before 15:00Z (dropped).
        self.assertEqual(len(_helpers.json_out(self.run_deck(*since, DECK_FAKE_UTC_OFFSET="-0700"))["matching"]), 1)
        self.assertEqual(len(_helpers.json_out(self.run_deck(*since, DECK_FAKE_UTC_OFFSET="+0000"))["matching"]), 0)

    def test_matrix_reads_string_times(self):
        sv = {"AddonDB": {"global": {"testResults": {"Smoke Test": {"successes": 3, "failures": 0}}}}}
        self.install("_retail_", sv=sv, bugs=self.mixed_times())
        cp = self.run_deck("matrix", "--since", "2026-06-01", "--json")
        self.assertIn(cp.returncode, (0, 1), cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)

    def test_missing_buggrabber_is_a_failure(self):
        self.install("_retail_")
        self.assertEqual(self.run_deck("bugs", "--flavor", "retail").returncode, 1)


class TestLog(DeckTestCase):
    WRITTEN = 1_795_000_000.0  # 2026-11-18 11:06:40Z

    ENTRIES = (
        {"timestamp": "2026-11-18 03:00:00", "level": "info", "message": "login", "new": True},
        {"timestamp": "2026-11-18 04:00:00", "level": "debug", "type": "ItemLoot",
         "message": "CHAT_MSG_LOOT sender\nsecond line", "id": "<SECRET ID>"},
        {"timestamp": "2026-11-18 04:05:00", "level": "warn", "message": "done", "extra": {"zone": "Elwynn"}},
    )

    def log_sv(self, *entries) -> dict:
        return {"AddonDB": {"global": {"logger": {i + 1: e for i, e in enumerate(entries)}}}}

    def install_log(self, *entries, written: float = WRITTEN):
        base = self.install("_forever_", sv=self.log_sv(*(entries or self.ENTRIES)))
        os.utime(base / "WTF" / "Account" / ACCOUNT / "SavedVariables" / "Addon.lua", (written, written))

    def log(self, *extra: str, **env: str):
        return self.run_deck("log", "--flavor", "forever", "--path", "global.logger", "--json", *extra, **env)

    def messages(self, cp) -> list[str]:
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return [e["message"].split()[0] for e in _helpers.json_out(cp)["entries"]]

    def test_reads_every_entry_and_says_when_the_file_was_written(self):
        self.install_log()
        cp = self.log()
        self.assertEqual(self.messages(cp), ["login", "CHAT_MSG_LOOT", "done"])
        obj = _helpers.json_out(cp)
        self.assertEqual(obj["written"], "2026-11-18 11:06:40Z")
        self.assertEqual((obj["first"], obj["last"]), ("2026-11-18 03:00:00Z", "2026-11-18 04:05:00Z"))
        self.assertEqual((obj["total"], obj["matched"], obj["warnings"]), (3, 3, []))

    def test_match_searches_the_flattened_entry(self):
        self.install_log()
        self.assertEqual(self.messages(self.log("--match", "CHAT_MSG_LOOT sender")), ["CHAT_MSG_LOOT"])
        self.assertEqual(self.messages(self.log("--match", "type=ItemLoot")), ["CHAT_MSG_LOOT"])
        self.assertEqual(self.messages(self.log("--match", "extra.zone=Elwynn")), ["done"])
        self.assertEqual(self.messages(self.log("--match", "new=true")), ["login"])

    def test_text_output_keeps_one_line_per_entry(self):
        self.install_log()
        cp = self.run_deck("log", "--flavor", "forever", "--path", "global.logger", "--match", "sender")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("written 2026-11-18 11:06:40Z", cp.stdout)
        self.assertIn(r"message=CHAT_MSG_LOOT sender\nsecond line", cp.stdout)

    def test_since_reads_entry_times_in_the_device_zone(self):
        self.install_log()
        since = ("--since", "2026-11-18T10:30:00Z")
        self.assertEqual(self.messages(self.log(*since)), [])
        self.assertEqual(self.messages(self.log(*since, DECK_FAKE_UTC_OFFSET="-0700")), ["CHAT_MSG_LOOT", "done"])

    def test_shows_the_device_offset(self):
        self.install_log()
        self.assertEqual(_helpers.json_out(self.log())["utcOffset"], "+00:00")
        self.assertEqual(_helpers.json_out(self.log(DECK_FAKE_UTC_OFFSET="+0530"))["utcOffset"], "+05:30")
        cp = self.run_deck("log", "--flavor", "forever", "--path", "global.logger", DECK_FAKE_UTC_OFFSET="-0700")
        self.assertIn("(device UTC-07:00)", cp.stdout.splitlines()[0])

    def test_zoneless_since_on_an_offset_device_warns_with_the_local_equivalent(self):
        self.install_log()
        cp = self.log("--since", "2026-11-18 04:00:00", DECK_FAKE_UTC_OFFSET="-0700")
        warning = _helpers.json_out(cp)["warnings"][0]
        self.assertIn("read as UTC", warning)
        self.assertIn("(UTC-07:00)", warning)
        self.assertIn("--since 2026-11-18T04:00:00-07:00", warning)
        exact = self.log("--since", "2026-11-18T04:00:00-07:00", DECK_FAKE_UTC_OFFSET="-0700")
        self.assertEqual(self.messages(exact), ["CHAT_MSG_LOOT", "done"])
        self.assertEqual(_helpers.json_out(exact)["warnings"], [])

    def test_no_zone_warning_for_a_zoned_since_or_a_utc_device(self):
        self.install_log()
        for since, offset in (("2026-11-18T01:00:00Z", "-0700"), ("2026-11-18T01:00:00", "+0000")):
            cp = self.log("--since", since, DECK_FAKE_UTC_OFFSET=offset)
            self.assertNotIn("read as UTC", " ".join(_helpers.json_out(cp)["warnings"]))

    def test_since_accepts_epoch_times_under_another_field(self):
        self.install_log({"at": 1_700_000_000, "message": "old"}, {"at": 1_800_000_000, "message": "new"})
        cp = self.log("--since", "2025-01-01", "--time-field", "at")
        self.assertEqual(self.messages(cp), ["new"])

    def test_since_keeps_undated_entries_and_says_so(self):
        self.install_log({"message": "undated"}, {"timestamp": "2020-01-01 00:00:00", "message": "old"})
        cp = self.log("--since", "2025-01-01")
        self.assertEqual(self.messages(cp), ["undated"])
        self.assertIn("1 entries have no readable time", " ".join(_helpers.json_out(cp)["warnings"]))

    def test_unrepresentable_times_count_as_undated(self):
        self.install_log(
            {"timestamp": 1_800_000_000_000, "message": "milliseconds"},
            {"timestamp": "9999-12-31 23:59:59", "message": "past-the-end"},
        )
        cp = self.log("--since", "2025-01-01", DECK_FAKE_UTC_OFFSET="-0700")
        self.assertEqual(self.messages(cp), ["milliseconds", "past-the-end"])
        obj = _helpers.json_out(cp)
        self.assertIsNone(obj["first"])
        self.assertIn("2 entries have no readable time", " ".join(obj["warnings"]))

    def test_warns_when_the_file_predates_since(self):
        self.install_log()
        warnings = " ".join(_helpers.json_out(self.log("--since", "2026-11-29T00:00:00Z"))["warnings"])
        self.assertIn("last written before --since", warnings)
        self.assertIn("not proof", warnings)

    def test_warns_when_a_newer_session_may_have_replaced_the_log(self):
        self.install_log()
        cp = self.log("--since", "2026-11-17T00:00:00Z", "--match", "absent")
        self.assertIn("newer game session", " ".join(_helpers.json_out(cp)["warnings"]))
        found = self.log("--since", "2026-11-17T00:00:00Z", "--match", "login")
        self.assertEqual(_helpers.json_out(found)["warnings"], [])

    def test_warns_while_the_client_is_running(self):
        self.install_log()
        self.processes = r"9 C:\Program Files (x86)\World of Warcraft\_forever_\Wow.exe"
        obj = _helpers.json_out(self.log())
        self.assertTrue(obj["running"])
        self.assertIn("client is running", obj["warnings"][0])

    def test_limit_keeps_the_newest_entries(self):
        self.install_log()
        cp = self.log("--limit", "1")
        self.assertEqual(self.messages(cp), ["done"])
        self.assertEqual(_helpers.json_out(cp)["matched"], 3)
        self.assertEqual(len(self.messages(self.log("--limit", "0"))), 3)

    def test_newest_is_by_entry_time_not_position(self):
        self.install_log(*reversed(self.ENTRIES))
        self.assertEqual(self.messages(self.log("--limit", "2")), ["CHAT_MSG_LOOT", "done"])

    def test_newest_is_by_numeric_key_when_an_entry_has_no_time(self):
        # luatable.dumps writes keys sorted, so the out-of-order file is spelled out
        body = ", ".join(f'[{k}] = {{["message"] = "{m}"}}' for k, m in ((10, "last"), (2, "first"), (5, "mid")))
        base = self.install("_forever_")
        sv = base / "WTF" / "Account" / ACCOUNT / "SavedVariables" / "Addon.lua"
        sv.write_text(f'AddonDB = {{["global"] = {{["logger"] = {{{body}}}}}}}\n', encoding="utf-8")
        self.assertEqual(self.messages(self.log("--limit", "2")), ["mid", "last"])

    def test_path_comes_from_the_env_file(self):
        self.install_log()
        (self.repo / ".env").write_text("DECK_LOG_PATH=global.logger\n", encoding="utf-8")
        cp = self.run_deck("log", "--flavor", "forever", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(_helpers.json_out(cp)["path"], "global.logger")

    def test_no_path_setting_is_a_usage_error(self):
        self.install_log()
        cp = self.run_deck("log", "--flavor", "forever")
        self.assertEqual(cp.returncode, 2)
        self.assertIn("DECK_LOG_PATH", cp.stderr)

    def test_missing_log_table_is_a_failure(self):
        self.install_log()
        cp = self.run_deck("log", "--flavor", "forever", "--path", "global.nope")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("no log table at global.nope", cp.stderr)

    def test_missing_saved_variables_is_a_failure(self):
        self.install("_forever_")
        cp = self.log()
        self.assertEqual(cp.returncode, 1)
        self.assertIn("alt-F4", cp.stderr)


class TestLogOverSsh(DeckTestCase):
    """A stub ``ssh`` on PATH runs each remote command in the fixture directory."""

    def log_over_ssh(self, stat: str, *extra: str):
        self.install("_forever_", sv={"AddonDB": {"global": {"logger": {1: {"message": "hello"}}}}})
        bin_dir = self.device / "bin"
        _helpers.shim(
            bin_dir,
            "ssh",
            'for command; do :; done\n'
            'case "$command" in\n'
            f'  "stat "*) {stat} ;;\n'
            '  "pgrep "*) exit 1 ;;\n'
            '  "date "*) echo +0000 ;;\n'
            f'  *) cd "{self.device}" && eval "$command" ;;\n'
            "esac",
        )
        env = {"DECK_HOST": "deck@fixture.invalid", "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        return _helpers.run_script(
            "deck.py", "log", "--flavor", "forever", "--path", "global.logger", *extra, cwd=self.repo, env=env
        )

    def test_reads_the_write_time_from_stat(self):
        cp = self.log_over_ssh("echo 1795000000", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(_helpers.json_out(cp)["written"], "2026-11-18 11:06:40Z")

    def test_a_failed_stat_is_a_warning(self):
        cp = self.log_over_ssh("exit 1", "--since", "2026-11-29")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("written at an unknown time", cp.stdout)
        self.assertIn("warning: could not read when the file was written, so it was not checked", cp.stdout)
        self.assertNotIn("None", cp.stdout)


class TestTransportFailures(DeckTestCase):
    """Fake ssh (a stub on PATH): failures read as what they are, not as facts about the device."""

    def run_with_ssh(self, body: str, *args: str):
        self.install("_forever_", sv=SAVED)
        bin_dir = self.device / "bin"
        _helpers.shim(bin_dir, "ssh", body)
        env = {
            "DECK_HOST": "deck@fixture.invalid",
            "DECK_ACCOUNT": ACCOUNT,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        }
        return _helpers.run_script("deck.py", *args, cwd=self.repo, env=env)

    def test_unreachable_host_is_ssh_failed_for_status(self):
        cp = self.run_with_ssh('echo "connection refused" >&2; exit 255', "status", "--flavors", "forever")
        self.assertEqual(cp.returncode, 3, cp.stderr)
        self.assertIn("ssh to deck@fixture.invalid failed: connection refused", cp.stderr)
        self.assertNotIn("not running", cp.stdout + cp.stderr)

    def test_unreachable_host_without_account_is_not_a_missing_account(self):
        self.install("_forever_", sv=SAVED)
        bin_dir = self.device / "bin"
        _helpers.shim(bin_dir, "ssh", 'echo "no route" >&2; exit 255')
        env = {"DECK_HOST": "deck@fixture.invalid", "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        cp = _helpers.run_script("deck.py", "results", "--flavor", "forever", cwd=self.repo, env=env)
        self.assertEqual(cp.returncode, 3, cp.stderr)
        self.assertNotIn("WTF account", cp.stderr)

    def test_unreachable_host_is_not_missing_saved_variables(self):
        cp = self.run_with_ssh('exit 255', "results", "--flavor", "forever")
        self.assertEqual(cp.returncode, 3, cp.stderr)
        self.assertNotIn("no saved variables", cp.stderr)

    def test_failed_pgrep_is_not_client_not_running(self):
        body = 'for command; do :; done\ncase "$command" in\n  "pgrep "*) echo "pgrep: boom" >&2; exit 2 ;;\n  *) exit 0 ;;\nesac'
        cp = self.run_with_ssh(body, "status", "--flavors", "forever")
        self.assertEqual(cp.returncode, 4, cp.stderr)
        self.assertIn("pgrep on deck@fixture.invalid failed (exit 2): pgrep: boom", cp.stderr)

    def test_pgrep_no_match_is_not_running(self):
        body = (
            'for command; do :; done\ncase "$command" in\n  "pgrep "*) exit 1 ;;\n'
            f'  *) cd "{self.device}" && eval "$command" ;;\nesac'
        )
        cp = self.run_with_ssh(body, "status", "--flavors", "forever", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIs(_helpers.json_out(cp)["flavors"][0]["running"], False)

    def test_failed_cat_is_not_missing_saved_variables(self):
        body = 'for command; do :; done\ncase "$command" in\n  "cat "*) echo "cat: io error" >&2; exit 2 ;;\n  *) exit 0 ;;\nesac'
        cp = self.run_with_ssh(body, "results", "--flavor", "forever")
        self.assertEqual(cp.returncode, 4, cp.stderr)
        self.assertIn("failed (exit 2): cat: io error", cp.stderr)
        self.assertNotIn("no saved variables", cp.stderr)

    def test_truncated_saved_variables_is_unparseable_without_a_traceback(self):
        self.install("_forever_", sv=SAVED)
        sv = self.device / WOW / "_forever_" / "WTF" / "Account" / ACCOUNT / "SavedVariables" / "Addon.lua"
        sv.write_text(sv.read_text(encoding="utf-8")[:40], encoding="utf-8")
        cp = self.run_deck("results", "--flavor", "forever", DECK_ACCOUNT=ACCOUNT)
        self.assertEqual(cp.returncode, 5, cp.stderr)
        self.assertIn("is not valid Lua", cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)


class TestMatrix(DeckTestCase):
    def test_clean_when_every_installed_flavor_passes(self):
        sv = {"AddonDB": {"global": {"testResults": {"Smoke Test": {"successes": 3, "failures": 0}}}}}
        self.install("_retail_", sv=sv, bugs=bug_db())
        self.install("_classic_era_", sv=sv, bugs=bug_db())
        cp = self.run_deck("matrix", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        obj = _helpers.json_out(cp)
        self.assertTrue(obj["ok"])
        self.assertEqual({r["flavor"] for r in obj["flavors"]}, {"retail", "classic_era"})

    def test_needs_attention_on_a_failing_suite(self):
        self.install("_retail_", sv=SAVED, bugs=bug_db())
        cp = self.run_deck("matrix", "--json")
        self.assertEqual(cp.returncode, 1)
        self.assertFalse(_helpers.json_out(cp)["ok"])

    def test_old_errors_do_not_count_with_since(self):
        sv = {"AddonDB": {"global": {"testResults": {"Smoke Test": {"successes": 3, "failures": 0}}}}}
        bugs = bug_db({"message": "Addon: old", "stack": "", "time": 1_700_000_000, "counter": 1})
        self.install("_retail_", sv=sv, bugs=bugs)
        self.assertEqual(self.run_deck("matrix").returncode, 1)
        self.assertEqual(self.run_deck("matrix", "--since", "2025-01-01").returncode, 0)

    def test_flavor_with_no_saved_results_needs_attention(self):
        self.install("_retail_", bugs=bug_db())
        cp = self.run_deck("matrix", "--json")
        self.assertEqual(cp.returncode, 1)
        self.assertFalse(_helpers.json_out(cp)["flavors"][0]["saved"])


SHA = "abc1234" + "0" * 33
BUILD = "v1.2.0-4-gabc1234"
OLD_BUILD = "v1.2.0-3-g9999999"
RUN_AT = 1_800_000_000  # 2027, after every --since used here
EARLIER = 1_600_000_000  # 2020
CASES = ["Items: arrow shown", "Items: name shown"]


def plan(**over) -> dict:
    scripted = {
        "id": "S1", "title": "Item rows", "kind": "scripted", "flavors": ["retail", "classic_era"],
        "tags": ["items"], "suite": "Verify", "cases": CASES,
    }  # fmt: skip
    eyeball = {
        "id": "S2", "title": "Row looks right", "kind": "eyeball", "flavors": ["retail"],
        "steps": ["look"], "reason": "layout",
    }  # fmt: skip
    out = {
        "schema": 1, "repo": "o/r", "pr": 3, "sha": SHA,
        "command": {"base": "/a verify", "full": "all", "endsWith": "reload-click"},
        "suite": "Verify", "alsoRead": ["Smoke Test"],
        "flavors": [
            {"name": "retail", "required": True, "why": "", "words": "items"},
            {"name": "classic_era", "required": False, "why": "", "words": "items"},
        ],
        "scenarios": [scripted, eyeball],
    }  # fmt: skip
    out.update(over)
    return out


def lua_list(*items) -> dict:
    return dict(enumerate(items, 1))


def saved_run(version=BUILD, cases=None, tags=("items",), not_run=(), **over) -> dict:
    cases = [{"section": "Item rows", "name": n, "ok": True} for n in CASES] if cases is None else cases
    run = {
        "successes": sum(c.get("ok") is True for c in cases),
        "failures": sum(c.get("ok") is False for c in cases),
        "addonVersion": version,
        "timestamp": RUN_AT,
        "cases": lua_list(*cases),
        "selection": {
            "words": lua_list(*tags), "tags": lua_list(*tags), "ran": lua_list("Item rows"),
            "notRun": lua_list(*not_run), "skipped": {}, "errored": {}, "timedOut": {},
        },
    }  # fmt: skip
    run.update(over)
    return {k: v for k, v in run.items() if v is not None}


class TestCheck(DeckTestCase):
    def device_run(self, run=None, folder="_retail_", installed=BUILD, bugs=None, smoke=BUILD, smoke_at=RUN_AT):
        suites = {"Smoke Test": {"successes": 3, "failures": 0, "addonVersion": smoke, "timestamp": smoke_at}}
        suites["Verify"] = saved_run() if run is None else run
        sv = {"AddonDB": {"global": {"testResults": suites}}}
        base = self.install(folder, sv=sv, bugs=bug_db() if bugs is None else bugs)
        (base / "Interface" / "AddOns" / "Addon" / "Addon.toc").write_text(
            f"## Version: {installed}\n", encoding="utf-8"
        )

    def check(self, *args: str, the_plan: dict | None = None):
        path = self.device / "plan.json"
        path.write_text(json.dumps(plan() if the_plan is None else the_plan), encoding="utf-8")
        return self.run_deck("check", "--plan", str(path), *args)

    def graded(self, *args: str, code: int = 1, the_plan: dict | None = None) -> dict:
        cp = self.check(*args, "--json", the_plan=the_plan)
        self.assertEqual(cp.returncode, code, cp.stdout + cp.stderr)
        return _helpers.json_out(cp)["flavors"][0]

    def statuses(self, row: dict) -> dict:
        return {s["id"]: s["status"] for s in row["scenarios"]}

    def test_record_reads_what_check_prints(self):
        self.device_run()
        cp = self.check("--since", "2026-01-01T00:00:00Z", "--json")
        out = self.device / "check.json"
        out.write_text(json.dumps(_helpers.json_out(cp)), encoding="utf-8")
        the_plan = plan()
        checked = verify._read_check(out, the_plan["pr"], the_plan["sha"])
        row = checked["flavors"][0]
        # The check calls the flavor ok with the eyeball scenario unanswered; the record does not.
        self.assertTrue(row["ok"])
        for answers, result in (({}, "unverified"), ({("S2", "retail"): {"answer": "pass"}}, "pass")):
            graded = verify.grade_row(the_plan, row, the_plan["sha"], checked["since"], answers)
            self.assertEqual(graded["result"], result, graded)

    def test_passing_run_grades_the_required_flavors_only(self):
        self.device_run()
        cp = self.check("--json")
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        obj = _helpers.json_out(cp)
        self.assertTrue(obj["ok"])
        self.assertEqual([r["flavor"] for r in obj["flavors"]], ["retail"])
        row = obj["flavors"][0]
        self.assertEqual((row["fresh"], row["bugs"], row["reasons"]), (True, 0, []))
        self.assertEqual(self.statuses(row), {"S1": "pass", "S2": "manual"})
        self.assertEqual(row["suites"]["Verify"]["selection"]["ran"], ["Item rows"])

    def test_text_output_says_what_failed(self):
        self.device_run(saved_run(cases=[{"name": CASES[0], "ok": False, "detail": "expected true, got false"}]))
        cp = self.check()
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertIn("S1: fail", cp.stdout)
        self.assertIn("Items: arrow shown: expected true, got false", cp.stdout)
        self.assertIn("needs attention", cp.stdout)

    def test_stale_results_are_not_a_pass(self):
        self.device_run(saved_run(version=OLD_BUILD))
        row = self.graded()
        self.assertEqual(row["suites"]["Verify"]["status"], "stale")
        self.assertFalse(row["fresh"])
        self.assertEqual(self.statuses(row)["S1"], "missing")

    def test_stale_login_suite_is_not_a_pass(self):
        self.device_run(smoke=OLD_BUILD)
        self.assertEqual(self.graded()["suites"]["Smoke Test"]["status"], "stale")

    def test_old_build_with_matching_old_results_fails_the_plan_sha(self):
        self.device_run(saved_run(version=OLD_BUILD), installed=OLD_BUILD, smoke=OLD_BUILD)
        row = self.graded()
        self.assertFalse(row["fresh"])
        self.assertEqual(row["suites"]["Verify"]["status"], "stale")

    def test_expect_sha_overrides_the_plan(self):
        self.device_run()
        self.assertEqual(self.check("--expect-sha", "abc1234").returncode, 0)
        self.assertFalse(self.graded("--expect-sha", "1234567")["fresh"])
        self.assertEqual(self.check("--expect-sha", "nope").returncode, 2)

    def test_partial_run(self):
        self.device_run(saved_run(running=True, successes=None, failures=None))
        row = self.graded()
        self.assertEqual(row["suites"]["Verify"]["status"], "partial")
        self.assertTrue(row["suites"]["Verify"]["running"])

    def test_missing_case(self):
        self.device_run(saved_run(cases=[{"name": CASES[0], "ok": True}]))
        self.assertEqual(self.statuses(self.graded())["S1"], "missing")

    def test_skipped_case_fails_a_required_flavor_only(self):
        cases = [{"name": CASES[0], "ok": True}, {"name": CASES[1], "skip": "no atlas"}]
        self.device_run(saved_run(cases=cases))
        self.device_run(saved_run(cases=cases), folder="_classic_era_")
        row = self.graded()
        self.assertEqual(self.statuses(row)["S1"], "skipped")
        self.assertEqual(row["scenarios"][0]["cases"][1]["detail"], "no atlas")
        optional = self.graded("--flavors", "classic_era", code=0)
        self.assertEqual(self.statuses(optional)["S1"], "skipped")

    def test_step_the_typed_words_did_not_pick_is_not_run(self):
        self.device_run(saved_run(cases=[], tags=("money",), not_run=("Item rows",)))
        self.assertEqual(self.statuses(self.graded())["S1"], "not-run")

    def test_missing_suites_and_saved_variables(self):
        self.install("_retail_", bugs=bug_db())
        row = self.graded()
        self.assertEqual(row["suites"]["Verify"]["status"], "missing")
        self.assertEqual(self.statuses(row)["S1"], "missing")

    SINCE = ("--since", "2026-01-01T11:00:00Z")

    def test_an_earlier_run_of_the_same_build_does_not_pass(self):
        self.device_run(saved_run(timestamp=EARLIER), smoke_at=EARLIER)
        row = self.graded(*self.SINCE)
        self.assertEqual({n: s["status"] for n, s in row["suites"].items()}, {"Verify": "stale", "Smoke Test": "stale"})
        self.assertEqual(self.statuses(row)["S1"], "missing")
        the_plan = plan()
        answers = {("S2", "retail"): {"answer": "pass"}}
        graded = verify.grade_row(the_plan, row, the_plan["sha"], self.SINCE[1], answers)
        self.assertEqual(graded["result"], "unverified", graded)
        # With no start time there is nothing to compare with.
        self.assertEqual(self.check().returncode, 0)

    def test_an_earlier_login_suite_does_not_pass(self):
        self.device_run(smoke_at=EARLIER)
        row = self.graded(*self.SINCE)
        self.assertEqual(row["suites"]["Smoke Test"]["status"], "stale")
        self.assertEqual(row["suites"]["Verify"]["status"], "pass")

    def test_a_time_without_a_timestamp_is_the_device_local_time(self):
        saved = "2026-01-01 05:00:00"  # 12:00Z at -07:00
        self.device_run(saved_run(timestamp=None, time=saved))
        path = self.device / "plan.json"
        path.write_text(json.dumps(plan()), encoding="utf-8")
        for offset, code in (("-0700", 0), ("+0000", 1)):
            cp = self.run_deck("check", "--plan", str(path), *self.SINCE, DECK_FAKE_UTC_OFFSET=offset)
            self.assertEqual(cp.returncode, code, offset + cp.stdout + cp.stderr)

    def test_a_suite_with_no_readable_time_does_not_pass_a_since(self):
        self.device_run(saved_run(timestamp=None))
        self.assertEqual(self.graded(*self.SINCE)["suites"]["Verify"]["status"], "stale")

    def test_addon_errors_since(self):
        self.device_run(bugs=bug_db({"message": "Addon: boom", "time": 1_700_000_000, "counter": 1}))
        self.assertEqual(self.graded()["bugs"], 1)
        self.assertEqual(self.check("--since", "2025-01-01").returncode, 0)

    def test_without_buggrabber_errors_are_unchecked(self):
        self.device_run()
        sv_dir = self.device / WOW / "_retail_" / "WTF" / "Account" / ACCOUNT / "SavedVariables"
        (sv_dir / "!BugGrabber.lua").unlink()
        self.assertIsNone(self.graded()["bugs"])

    def test_required_flavor_not_installed(self):
        self.install("_classic_era_")
        self.assertFalse(self.graded()["installed"])

    def test_plan_without_a_verify_command(self):
        self.device_run()
        manual = plan()["scenarios"][1]
        bare = plan(command=None, suite=None, alsoRead=[], scenarios=[manual])
        cp = self.check("--json", the_plan=bare)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertEqual(_helpers.json_out(cp)["flavors"][0]["suites"], {})

    def test_scenarios_with_no_required_flavor_are_not_ok(self):
        optional = [dict(f, required=False) for f in plan()["flavors"]]
        self.assertEqual(self.check(the_plan=plan(flavors=optional)).returncode, 1)

    def test_plan_naming_a_flavor_by_folder_is_a_usage_error(self):
        self.device_run(saved_run(cases=[]))
        rows = [{"name": "_retail_", "required": True, "why": "", "words": "items"}]
        scenarios = [dict(s, flavors=["_retail_"]) for s in plan()["scenarios"]]
        cp = self.check(the_plan=plan(flavors=rows, scenarios=scenarios))
        self.assertEqual(cp.returncode, 2, cp.stdout + cp.stderr)
        self.assertIn("_retail_", cp.stderr)

    def test_required_flavor_with_no_scenario_is_not_ok(self):
        self.device_run()
        only_era = [dict(plan()["scenarios"][0], flavors=["classic_era"])]
        row = self.graded(the_plan=plan(scenarios=only_era))
        self.assertEqual(row["scenarios"], [])
        self.assertIn("required, but the plan lists no scenario for it", row["reasons"])

    def test_invalid_plan_is_a_usage_error(self):
        cp = self.check(the_plan={"schema": 2})
        self.assertEqual(cp.returncode, 2)
        self.assertIn("invalid verification plan", cp.stderr)

    def test_results_passes_the_run_record_through(self):
        self.device_run()
        suite = _helpers.json_out(self.run_deck("results", "--flavor", "retail", "--json"))["suites"]["Verify"]
        self.assertFalse(suite["running"])
        self.assertEqual([c["name"] for c in suite["cases"]], CASES)
        self.assertEqual(suite["selection"]["tags"], ["items"])


class TestResultsText(DeckTestCase):
    def test_text_shows_skipped_errored_and_timed_out_with_reasons(self):
        run = saved_run(not_run=("Other",))
        run["selection"].update(
            skipped=lua_list({"name": "Sound", "reason": "no audio"}),
            errored=lua_list({"name": "Bags", "error": "boom"}),
            timedOut=lua_list("Slow"),
        )
        sv = {"AddonDB": {"global": {"testResults": {"Verify": run}}}}
        self.install("_retail_", sv=sv)
        out = self.run_deck("results", "--flavor", "retail").stdout
        for text in ("1 ran, 1 not run", "skipped: 1", "- Sound: no audio", "errored: 1", "- Bags: boom", "timed out: 1", "- Slow"):
            self.assertIn(text, out)

    def test_suites_without_a_selection_print_as_before(self):
        sv = {"AddonDB": {"global": {"testResults": {"Smoke Test": {"successes": 3, "failures": 0}}}}}
        self.install("_retail_", sv=sv)
        out = self.run_deck("results", "--flavor", "retail").stdout
        self.assertNotIn("selection", out)
        self.assertIn("successes=3 failures=0", out)


class TestCompanions(DeckTestCase):
    def test_copies_the_companion_addons_into_other_flavors(self):
        src = self.install("_retail_")
        for name in ("!BugGrabber", "BugSack"):
            (src / "Interface" / "AddOns" / name).mkdir()
            (src / "Interface" / "AddOns" / name / "f.lua").write_text(name, encoding="utf-8")
        dst = self.install("_classic_era_")
        cp = self.run_deck("companions", "--from", "retail", "--to", "classic_era", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual((dst / "Interface" / "AddOns" / "BugSack" / "f.lua").read_text(encoding="utf-8"), "BugSack")
        self.assertTrue((dst / "Interface" / "AddOns" / "!BugGrabber").is_dir())

    def test_missing_source_addon_is_a_failure(self):
        self.install("_retail_")
        self.install("_classic_era_")
        self.assertEqual(self.run_deck("companions", "--from", "retail", "--to", "classic_era").returncode, 1)


class TestDiffConfig(DeckTestCase):
    def test_lists_only_the_values_that_differ(self):
        a = {"AddonDB": {"global": {"frames": {1: {"sizing": {"rowHeight": 32, "maxRows": 8}}}, "misc": {"x": 1}}}}
        b = {"AddonDB": {"global": {"frames": {1: {"sizing": {"rowHeight": 40}}}, "misc": {"x": 1}, "extra": 5}}}
        self.install("_forever_", sv=a)
        self.install("_retail_", sv=b)
        obj = _helpers.json_out(self.run_deck("diff-config", "--from", "forever", "--to", "retail", "--json"))
        rows = {r["path"]: (r["from"], r["to"]) for r in obj["differences"]}
        self.assertEqual(
            rows,
            {
                "global.frames.1.sizing.rowHeight": (32, 40),
                "global.frames.1.sizing.maxRows": (8, None),
                "global.extra": (None, 5),
            },
        )

    def test_skips_test_results_by_default_and_honours_keys(self):
        a = {"AddonDB": {"global": {"testResults": {"S": {"successes": 1}}, "misc": {"x": 1}}}}
        b = {"AddonDB": {"global": {"testResults": {"S": {"successes": 2}}, "misc": {"x": 2}}}}
        self.install("_forever_", sv=a)
        self.install("_retail_", sv=b)
        every = _helpers.json_out(self.run_deck("diff-config", "--from", "forever", "--to", "retail", "--json"))
        self.assertEqual([r["path"] for r in every["differences"]], ["global.misc.x"])
        only = _helpers.json_out(
            self.run_deck("diff-config", "--from", "forever", "--to", "retail", "--keys", "global.misc", "--json")
        )
        self.assertEqual(only["total"], 1)

    def test_limit_truncates_but_reports_the_total(self):
        a = {"AddonDB": {"global": {"m": {i: i for i in range(1, 6)}}}}
        b = {"AddonDB": {"global": {"m": {i: i + 1 for i in range(1, 6)}}}}
        self.install("_forever_", sv=a)
        self.install("_retail_", sv=b)
        obj = _helpers.json_out(
            self.run_deck("diff-config", "--from", "forever", "--to", "retail", "--limit", "2", "--json")
        )
        self.assertEqual((obj["total"], len(obj["differences"])), (5, 2))

    def test_missing_saved_variables_is_a_failure(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_")
        self.assertEqual(self.run_deck("diff-config", "--from", "forever", "--to", "retail").returncode, 1)


class TestSyncConfig(DeckTestCase):
    def sync(self, *extra: str):
        return self.run_deck(
            "sync-config", "--from", "forever", "--to", "retail", "--keys", "global.frames,global.misc", "--json", *extra
        )

    def test_copies_keys_and_keeps_the_rest_of_the_target(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_", sv={"AddonDB": {"global": {"frames": {1: {"old": True}}, "keep": "me"}, "char": {"c": 1}}})
        cp = self.sync()
        self.assertEqual(cp.returncode, 0, cp.stderr)
        after = self.read_sv("_retail_")["AddonDB"]
        self.assertEqual(after["global"]["frames"], SAVED["AddonDB"]["global"]["frames"])
        self.assertEqual(after["global"]["misc"], {"showCounts": True})
        self.assertEqual(after["global"]["keep"], "me")
        self.assertEqual(after["char"], {"c": 1})
        self.assertNotIn("testResults", after["global"])

    def test_backs_up_the_existing_file(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_", sv={"AddonDB": {"global": {"keep": "me"}}})
        result = _helpers.json_out(self.sync())["results"][0]
        backup = self.device / result["backup"]
        self.assertTrue(backup.is_file())
        self.assertEqual(luatable.loads(backup.read_text(encoding="utf-8"))["AddonDB"]["global"], {"keep": "me"})

    def test_refuses_while_the_target_client_is_running(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_", sv={"AddonDB": {"global": {"keep": "me"}}})
        self.processes = r"9 C:\Program Files (x86)\World of Warcraft\_retail_\Wow.exe"
        result = _helpers.json_out(self.sync())["results"][0]
        self.assertIn("client running", result["status"])
        self.assertEqual(self.read_sv("_retail_")["AddonDB"]["global"], {"keep": "me"})

    def test_force_writes_anyway(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_", sv={"AddonDB": {"global": {"keep": "me"}}})
        self.processes = r"9 C:\Program Files (x86)\World of Warcraft\_retail_\Wow.exe"
        result = _helpers.json_out(self.sync("--force"))["results"][0]
        self.assertEqual(result["status"], "written")

    def test_dry_run_writes_nothing(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_", sv={"AddonDB": {"global": {"keep": "me"}}})
        result = _helpers.json_out(self.sync("--dry-run"))["results"][0]
        self.assertEqual(result["status"], "dry run")
        self.assertEqual(self.read_sv("_retail_")["AddonDB"]["global"], {"keep": "me"})

    def test_creates_the_file_for_a_fresh_install_and_seeds_missing_keys(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_")
        cp = self.run_deck(
            "sync-config", "--from", "forever", "--to", "retail", "--keys", "global.frames",
            "--seed-keys", "global.migrationVersion", "--json",
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        after = self.read_sv("_retail_")["AddonDB"]["global"]
        self.assertEqual(after["migrationVersion"], 9)
        self.assertIn(1, after["frames"])

    def test_seed_keys_do_not_overwrite_existing_values(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_", sv={"AddonDB": {"global": {"migrationVersion": 3}}})
        self.run_deck(
            "sync-config", "--from", "forever", "--to", "retail", "--keys", "global.frames",
            "--seed-keys", "global.migrationVersion",
        )
        self.assertEqual(self.read_sv("_retail_")["AddonDB"]["global"]["migrationVersion"], 3)

    def test_reports_keys_missing_in_the_source(self):
        self.install("_forever_", sv=SAVED)
        self.install("_retail_")
        result = _helpers.json_out(
            self.run_deck(
                "sync-config", "--from", "forever", "--to", "retail", "--keys", "global.frames,global.nope", "--json"
            )
        )["results"][0]
        self.assertEqual(result["missing"], ["global.nope"])

    def test_skips_a_flavor_that_is_not_installed(self):
        self.install("_forever_", sv=SAVED)
        result = _helpers.json_out(self.sync())["results"][0]
        self.assertIn("not installed", result["status"])

    def test_keys_are_required(self):
        self.install("_forever_", sv=SAVED)
        cp = self.run_deck("sync-config", "--from", "forever", "--to", "retail", "--keys", " ")
        self.assertEqual(cp.returncode, 2)


class TestDeploy(DeckTestCase):
    def build(self):
        out = self.repo / ".release" / "Addon"
        out.mkdir(parents=True)
        (out / "Addon.toc").write_text("## Version: v9\n", encoding="utf-8")
        (out / "Core.lua").write_text("new", encoding="utf-8")

    def test_syncs_the_built_addon_into_installed_flavors(self):
        self.build()
        self.install("_retail_")
        stale = self.device / WOW / "_retail_" / "Interface" / "AddOns" / "Addon" / "stale.lua"
        stale.write_text("old", encoding="utf-8")
        cp = self.run_deck("deploy", "--no-build", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        results = {r["flavor"]: r["status"] for r in _helpers.json_out(cp)["results"]}
        self.assertEqual(results["retail"], "synced")
        self.assertEqual(results["classic_era"], "skipped: not installed")
        addon = self.device / WOW / "_retail_" / "Interface" / "AddOns" / "Addon"
        self.assertEqual((addon / "Core.lua").read_text(encoding="utf-8"), "new")
        self.assertFalse((addon / "stale.lua").exists())

    def test_dry_run_changes_nothing_and_reports_a_running_client(self):
        self.build()
        self.install("_retail_")
        self.processes = r"9 C:\Program Files (x86)\World of Warcraft\_retail_\Wow.exe"
        cp = self.run_deck("deploy", "--no-build", "--dry-run", "--flavors", "retail", "--json")
        result = _helpers.json_out(cp)["results"][0]
        self.assertEqual(result["status"], "dry run")
        self.assertTrue(result["running"])
        toc = self.device / WOW / "_retail_" / "Interface" / "AddOns" / "Addon" / "Addon.toc"
        self.assertEqual(toc.read_text(encoding="utf-8"), "## Version: v1\n")

    def test_missing_build_output_is_a_failure(self):
        self.install("_retail_")
        cp = self.run_deck("deploy", "--no-build")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("build output not found", cp.stderr)

    def test_a_failing_build_stops_the_deploy(self):
        self.install("_retail_")
        cp = self.run_deck("deploy")  # the fixture Makefile has no "dev" target
        self.assertEqual(cp.returncode, 1)
        self.assertIn("build failed", cp.stderr)


class TestSettings(DeckTestCase):
    def test_no_host_and_no_local_root_is_a_usage_error(self):
        cp = _helpers.run_script("deck.py", "status", cwd=self.repo, env={})
        self.assertEqual(cp.returncode, 2)
        self.assertIn("DECK_HOST", cp.stderr)
        self.assertIn(str(self.repo.resolve() / ".env"), cp.stderr)

    def test_env_file_supplies_settings(self):
        (self.repo / ".env").write_text(f"# comment\nDECK_LOCAL_ROOT='{self.device}'\n", encoding="utf-8")
        self.install("_retail_")
        cp = _helpers.run_script("deck.py", "status", "--json", cwd=self.repo, env={})
        self.assertEqual(cp.returncode, 0, cp.stderr)

    def test_several_accounts_need_deck_account(self):
        self.install("_retail_", sv=SAVED)
        (self.device / WOW / "_retail_" / "WTF" / "Account" / "OTHER").mkdir()
        cp = self.run_deck("results", "--flavor", "retail")
        self.assertEqual(cp.returncode, 2)
        self.assertIn("DECK_ACCOUNT", cp.stderr)
        ok = self.run_deck("results", "--flavor", "retail", DECK_ACCOUNT=ACCOUNT)
        self.assertEqual(ok.returncode, 1)  # the saved Integration Test has a failure


if __name__ == "__main__":
    unittest.main()
