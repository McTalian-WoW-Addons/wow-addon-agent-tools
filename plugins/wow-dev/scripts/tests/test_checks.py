import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _helpers
import _common as C
import checks
import probe
from test_probe import gone

ADDON_FULL_COMMITS = [{"message": "chore: init"}]
RECORD_REL = (".claude", ".last-checks.json")


def _env_with(**kv):
    return dict(os.environ, **kv)


def _record_path(root):
    return root.joinpath(*RECORD_REL)


class TestOrderAndSuccess(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_order_matches_profile(self):
        cp = _helpers.run_script("checks.py", "--root", str(self.root), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        names = [c["name"] for c in out["checks"]]
        self.assertEqual(names, ["test", "i18n", "toc", "untracked", "trunk"])
        self.assertTrue(out["ok"])
        self.assertTrue(out["recorded"])
        for check in out["checks"]:
            self.assertEqual(check["status"], "PASS")

    def test_success_writes_record_with_matching_index_hash(self):
        cp = _helpers.run_script("checks.py", "--root", str(self.root), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        record_path = _record_path(self.root)
        self.assertTrue(record_path.is_file())
        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertTrue(record["ok"])
        self.assertEqual(record["checks"], ["test", "i18n", "toc", "untracked", "trunk"])
        self.assertIn("ts", record)
        expected_hash = C.index_hash(self.root, ["Addon/"])
        self.assertEqual(record["indexHash"], expected_hash)

    def test_text_mode_prints_pass_lines(self):
        cp = _helpers.run_script("checks.py", "--root", str(self.root), cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("PASS test (make test)", cp.stdout)
        self.assertIn("PASS trunk (./trunk check --no-fix)", cp.stdout)


class TestStopOnFail(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_stops_at_first_failure(self):
        env = _env_with(FAIL_TARGETS="toc_check")
        cp = _helpers.run_script(
            "checks.py", "--root", str(self.root), "--json", cwd=self.root, env=env
        )
        self.assertEqual(cp.returncode, 1, cp.stderr)
        out = _helpers.json_out(cp)
        names = [c["name"] for c in out["checks"]]
        self.assertEqual(names, ["test", "i18n", "toc"])
        self.assertEqual(out["checks"][-1]["status"], "FAIL")
        self.assertIn("boom toc_check", out["checks"][-1]["tail"])
        self.assertFalse(out["ok"])
        record = json.loads(_record_path(self.root).read_text(encoding="utf-8"))
        self.assertFalse(record["ok"])
        self.assertEqual(record["checks"], ["test", "i18n", "toc"])

    def test_keep_going_runs_all(self):
        env = _env_with(FAIL_TARGETS="toc_check")
        cp = _helpers.run_script(
            "checks.py",
            "--root",
            str(self.root),
            "--json",
            "--keep-going",
            cwd=self.root,
            env=env,
        )
        self.assertEqual(cp.returncode, 1, cp.stderr)
        out = _helpers.json_out(cp)
        names = [c["name"] for c in out["checks"]]
        self.assertEqual(names, ["test", "i18n", "toc", "untracked", "trunk"])
        statuses = {c["name"]: c["status"] for c in out["checks"]}
        self.assertEqual(statuses["toc"], "FAIL")
        self.assertEqual(statuses["untracked"], "PASS")
        self.assertEqual(statuses["trunk"], "PASS")
        self.assertFalse(out["ok"])


class TestFailTestCheck(unittest.TestCase):
    def test_fail_test_check_records_ok_false(self):
        root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        env = _env_with(FAIL_TARGETS="test")
        cp = _helpers.run_script("checks.py", "--root", str(root), "--json", cwd=root, env=env)
        self.assertEqual(cp.returncode, 1, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertEqual(out["checks"][0]["name"], "test")
        self.assertEqual(out["checks"][0]["status"], "FAIL")
        self.assertFalse(out["ok"])
        record = json.loads(_record_path(root).read_text(encoding="utf-8"))
        self.assertFalse(record["ok"])
        self.assertEqual(record["checks"], ["test"])


class TestOnlyAndRecording(unittest.TestCase):
    def setUp(self):
        self.root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_only_runs_subset_and_skips_recording(self):
        cp = _helpers.run_script(
            "checks.py", "--root", str(self.root), "--only", "test,i18n", "--json", cwd=self.root
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertEqual([c["name"] for c in out["checks"]], ["test", "i18n"])
        self.assertFalse(out["recorded"])
        self.assertFalse(_record_path(self.root).exists())

    def test_no_record_flag_skips_recording(self):
        cp = _helpers.run_script(
            "checks.py", "--root", str(self.root), "--no-record", "--json", cwd=self.root
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertFalse(out["recorded"])
        self.assertFalse(_record_path(self.root).exists())

    def test_unknown_only_name_exits_usage(self):
        cp = _helpers.run_script(
            "checks.py", "--root", str(self.root), "--only", "bogus", "--json", cwd=self.root
        )
        self.assertEqual(cp.returncode, C.USAGE)
        self.assertIn("unknown check name: bogus", cp.stderr)
        for name in ("test", "i18n", "toc", "untracked", "trunk"):
            self.assertIn(name, cp.stderr)
        self.assertFalse(_record_path(self.root).exists())


SYSTEMD = probe.has_systemd_scope()


def _capped(cmd, **kwargs):
    with contextlib.redirect_stderr(io.StringIO()):
        return C.run_capped(cmd, cwd=Path.cwd(), **kwargs)


class TestOptIn(unittest.TestCase):
    def check(self, cmd, *flags):
        root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        _helpers._write_file(root, ".claude/repo.json", json.dumps({"checks": [{"name": "one", "cmd": cmd}]}))
        env = _env_with(XDG_RUNTIME_DIR=os.environ.get("XDG_RUNTIME_DIR", "/nonexistent"))
        cp = _helpers.run_script("checks.py", "--root", str(root), "--json", "--no-record", *flags, cwd=root, env=env)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return _helpers.json_out(cp)

    def test_an_ordinary_run_is_not_limited(self):
        out = self.check('echo "${XDG_RUNTIME_DIR:-unset}"')
        self.assertNotIn("limit", out)
        self.assertNotEqual(out["checks"][0]["tail"], "unset")

    def test_capped_kills_what_is_left_and_names_the_limit(self):
        out = self.check("sleep 30 >/dev/null 2>&1 & echo $!", "--capped")
        if out["limit"] == C.TIME_ONLY:
            self.skipTest("no process limit can be enforced here")
        self.assertIn(out["limit"], ("systemd scope", "process rlimit"))
        self.assertTrue(gone(int(out["checks"][0]["tail"])))


class TestMixedLimits(unittest.TestCase):
    def test_the_weakest_limit_is_reported(self):
        root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        held = ["systemd scope", "process rlimit"]
        done = subprocess.CompletedProcess([], 0, "", "")
        argv = ["checks.py", "--root", str(root), "--only", "test,i18n", "--capped", "--json"]
        with mock.patch.object(C, "run_capped", side_effect=[(done, w) for w in held]):
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                checks.main()
        self.assertEqual(json.loads(out.getvalue())["limit"], "process rlimit")


class TestRunCapped(unittest.TestCase):
    def test_the_command_runs_in_cwd_and_keeps_its_exit_code(self):
        with tempfile.TemporaryDirectory(prefix="a b ") as where:
            done, _ = C.run_capped("pwd; exit 3", cwd=Path(where).resolve())
            self.assertEqual((done.returncode, done.stdout.strip()), (3, str(Path(where).resolve())))

    def test_no_user_bus_inside_so_nothing_opens_a_scope_beside_this_one(self):
        done, limit = _capped('echo "${XDG_RUNTIME_DIR:-}${DBUS_SESSION_BUS_ADDRESS:-}"')
        if limit == C.TIME_ONLY:
            self.skipTest("no process limit can be enforced here")
        self.assertEqual(done.stdout.strip(), "")

    def test_an_exit_124_of_its_own_is_not_called_a_timeout(self):
        done, _ = _capped("exit 124")
        self.assertEqual(done.returncode, 124)
        self.assertNotIn("timeout after", done.stderr)

    def test_reaching_the_time_limit_never_passes(self):
        for cmd in ("sleep 30", "sleep 30 & exit 0"):
            with self.subTest(cmd=cmd):
                done, _ = _capped(cmd, timeout=2)
                self.assertEqual(done.returncode, 124)
                self.assertIn("timeout after 2s", done.stderr)

    @unittest.skipUnless(SYSTEMD, "only a scope counts refused forks")
    def test_reaching_the_process_limit_never_passes(self):
        many = "sh -c 'i=0; while [ $i -lt 30 ]; do sleep 1 & i=$((i+1)); done' 2>/dev/null; true"
        with mock.patch.object(C, "CHECK_MAX_TASKS", 12):
            done, _ = _capped(many)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("process limit reached", done.stderr)

    def test_without_a_process_limit_the_command_still_runs_and_says_so(self):
        broken = (
            mock.patch.object(probe, "run", side_effect=probe.LimitError("root")),
            mock.patch.dict(sys.modules, {"probe": None}),
        )
        for patch in broken:
            with patch:
                done, limit = _capped("echo ran")
            self.assertEqual((done.stdout, limit), ("ran\n", C.TIME_ONLY))

    def test_time_only_gets_no_user_bus_either(self):
        with mock.patch.dict(sys.modules, {"probe": None}), mock.patch.dict(os.environ, XDG_RUNTIME_DIR="/x"):
            done, limit = _capped('echo "${XDG_RUNTIME_DIR:-unset}"')
        self.assertEqual((done.stdout, limit), ("unset\n", C.TIME_ONLY))

    @unittest.skipUnless(os.name == "posix", "needs process groups")
    def test_time_only_kills_the_group_at_the_limit_and_keeps_the_output(self):
        with mock.patch.dict(sys.modules, {"probe": None}):
            done, _ = _capped("sleep 30 >/dev/null 2>&1 & echo $!; sleep 30 & echo $!; wait", timeout=2)
        self.assertEqual(done.returncode, 124)
        self.assertIn("timeout after 2s", done.stderr)
        pids = done.stdout.split()
        self.assertEqual(len(pids), 2, done.stderr)
        for pid in pids:
            self.assertTrue(gone(int(pid)))

    def test_an_rlimit_that_lets_nothing_start_is_not_used(self):
        refused = subprocess.CompletedProcess([], 2, "", "")
        with mock.patch.object(probe, "has_systemd_scope", return_value=False):
            with mock.patch.object(probe, "run", return_value=refused) as run:
                done, limit = _capped("echo ran")
        self.assertEqual((done.returncode, limit, run.call_count), (0, C.TIME_ONLY, 1))

    def test_an_ignored_hangup_stays_ignored(self):
        seen = []

        def fake(*_args, **_kwargs):
            seen.append(signal.getsignal(signal.SIGHUP))
            return subprocess.CompletedProcess([], 0, "", "")

        previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGHUP, previous)
        with mock.patch.object(probe, "run", side_effect=fake):
            _capped("true")
        self.assertEqual(set(seen), {signal.SIG_IGN})


class TestMissingCommand(unittest.TestCase):
    MAKEFILE = (
        "direct:\n\tno-such-tool-124\n"
        "script:\n\t@sh -c 'exit 127'\n"
        "nested:\n\t@$(MAKE) direct\n"
        "ignored:\n\t-no-such-tool-124\n\t@exit 1\n"
        "mixed: direct broken\n"
        "broken:\n\t@exit 1\n"
        "two:\n\t@exit 2\n"
        "killed:\n\t@kill -9 $$$$\n"
    )

    def run_check(self, cmd, *flags):
        root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        _helpers._write_file(root, "Makefile", self.MAKEFILE)
        _helpers._write_file(root, ".claude/repo.json", json.dumps({"checks": [{"name": "one", "cmd": cmd}]}))
        cp = _helpers.run_script("checks.py", "--root", str(root), "--json", *flags, cwd=root)
        return root, cp.returncode, _helpers.json_out(cp)

    def test_a_missing_command_is_not_run_and_never_ok(self):
        for cmd in ("no-such-tool-124", "make direct", "make script"):
            with self.subTest(cmd=cmd):
                root, code, out = self.run_check(cmd)
                self.assertEqual((out["checks"][0]["status"], out["ok"], code), (C.CHECK_NOT_RUN, False, C.FAIL))
                self.assertFalse(json.loads(_record_path(root).read_text(encoding="utf-8"))["ok"])

    def test_a_capped_run_sees_it_too(self):
        _, _, out = self.run_check("make direct", "--capped")
        self.assertEqual(out["checks"][0]["status"], C.CHECK_NOT_RUN)

    def test_a_check_that_also_fails_stays_failed(self):
        beside = [f"make -k direct {other}" for other in ("two", "killed", "no-such-target")]
        for cmd in ("exit 1", "make broken", "make ignored", "make -k mixed", "make nested", *beside):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.run_check(cmd)[2]["checks"][0]["status"], "FAIL")


class TestFmtLauncher(unittest.TestCase):
    def test_fmt_says_when_trunk_exits_127(self):
        root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "trunk").write_text("#!/bin/sh\nexit 127\n", encoding="utf-8")
        args = ("--root", str(root), "--only", "test", "--fmt", "--json")
        cp = _helpers.run_script("checks.py", *args, cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("nothing formatted: `./trunk fmt` exited 127", cp.stderr)

    def test_fmt_uses_the_trunk_on_path_without_a_local_one(self):
        root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "trunk").unlink()
        _helpers._write_file(root, ".trunk/trunk.yaml", "version: 0.1\n")
        with tempfile.TemporaryDirectory() as bin_dir:
            tool = Path(bin_dir) / "trunk"
            tool.write_text('#!/bin/sh\necho "$@" >> trunk-calls\n', encoding="utf-8")
            tool.chmod(0o755)
            env = _env_with(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
            args = ("--root", str(root), "--only", "trunk", "--fmt", "--json")
            cp = _helpers.run_script("checks.py", *args, cwd=root, env=env)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual((root / "trunk-calls").read_text(encoding="utf-8"), "fmt\ncheck --no-fix\n")


class TestJsonShape(unittest.TestCase):
    def test_json_shape(self):
        root = _helpers.fixture_repo("addon_full", commits=ADDON_FULL_COMMITS)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("checks.py", "--root", str(root), "--json", cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertEqual(set(out.keys()), {"ok", "checks", "recorded"})
        for check in out["checks"]:
            self.assertEqual(set(check.keys()), {"name", "cmd", "status", "seconds", "tail"})
            self.assertIn(check["status"], ("PASS", "FAIL"))
            self.assertIsInstance(check["seconds"], (int, float))


class TestEmptyChecks(unittest.TestCase):
    def test_no_checks_detected(self):
        root = _helpers.fixture_repo("checks/empty", commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("checks.py", "--root", str(root), cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("No checks detected.", cp.stdout)
        self.assertFalse(_record_path(root).exists())


if __name__ == "__main__":
    unittest.main()
