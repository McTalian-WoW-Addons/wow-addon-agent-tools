"""probe.py: the limits hold and nothing is left running.

Every process these tests start is bounded on its own, so a broken limit fails
a test instead of filling the machine: the chain stops at ``DEPTH``.

Run: uv run --no-project python -m unittest \
    plugins/wow-dev/scripts/tests/test_probe.py -v
"""

from __future__ import annotations

import contextlib
import io
import os
import resource
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import probe  # noqa: E402

DEPTH = 40
# How far the two task counts may differ: other tasks start and stop between them.
COUNT_SLACK = 500
# Each link starts the next and waits, like a shim that re-runs itself.
CHAIN = f"""
import subprocess, sys
depth = int(sys.argv[1])
if depth < {DEPTH}:
    try:
        sys.exit(subprocess.run([sys.executable, "-c", sys.argv[2], str(depth + 1), sys.argv[2]]).returncode)
    except OSError:
        print("stopped at", depth, flush=True)
        sys.exit(3)
"""
# Leaves a child behind that outlives the command, then prints its pid.
ORPHAN = """
import subprocess, sys
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(30)"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=sys.argv[1] == "own-session",
)
print(child.pid, flush=True)
"""


# Runs probe.main with a second signal arriving just as the cleanup is about to
# kill: through systemctl for a scope, through killpg for the rlimit.
SIGNALLED_TWICE = """
import os, signal, subprocess, sys
sys.path.insert(0, sys.argv[1])
import probe

systemd, signum = sys.argv[2] == "True", int(sys.argv[3])
probe.has_systemd_scope = lambda: systemd
real_run, real_killpg = subprocess.run, os.killpg

def run(argv, *args, **kwargs):
    if argv[:3] == ["systemctl", "--user", "kill"]:
        os.kill(os.getpid(), signum)
    return real_run(argv, *args, **kwargs)

def killpg(*args):
    if not systemd:
        os.kill(os.getpid(), signum)
    real_killpg(*args)

subprocess.run, os.killpg = run, killpg
sys.exit(probe.main(sys.argv[4:]))
"""
# Reports its pid through a file, then waits to be killed.
SLEEPER = """
import os, pathlib, sys, time
pathlib.Path(sys.argv[1] + ".part").write_text(str(os.getpid()))
os.rename(sys.argv[1] + ".part", sys.argv[1])
time.sleep(30)
"""
# Names itself with the first two bytes of a three-byte character.
CUT_NAME = """
import pathlib, time
pathlib.Path("/proc/self/comm").write_bytes(bytes([0xE2, 0x82]))
print(flush=True)
time.sleep(30)
"""


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def gone(pid: int) -> bool:
    for _ in range(100):
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


SYSTEMD = probe.has_systemd_scope()
MODES = ([True] if SYSTEMD else []) + ([False] if os.getuid() else [])


class LimitTests(unittest.TestCase):
    def python(self, code: str, *args: str, **kwargs: object):
        return probe.run([sys.executable, "-c", code, *args], capture=True, **kwargs)

    def test_a_process_chain_is_cut_off(self) -> None:
        for systemd in MODES:
            with self.subTest(systemd=systemd):
                # An rlimit counts all of this user's tasks, so each one that
                # exits during the run adds headroom. A count of 0 and a cap of
                # 1 refuse the first fork whatever else starts or stops.
                count = contextlib.nullcontext() if systemd else mock.patch.object(probe, "_user_tasks", return_value=0)
                with count:
                    max_tasks = 15 if systemd else 1
                    done = self.python(CHAIN, "0", CHAIN, systemd=systemd, max_tasks=max_tasks, timeout=30)
                self.assertNotEqual(done.returncode, 0, done.stderr)
                self.assertIn("stopped at", done.stdout)

    @unittest.skipUnless(os.getuid(), "root gets no rlimit")
    def test_the_rlimit_is_the_task_count_plus_the_cap(self) -> None:
        counts: list[int] = []
        real = probe._user_tasks

        def count() -> int:
            counts.append(real())
            return counts[-1]

        code = "import resource; print(*resource.getrlimit(resource.RLIMIT_NPROC))"
        with mock.patch.object(probe, "_user_tasks", count):
            done = self.python(code, systemd=False, max_tasks=15)
        hard = resource.getrlimit(resource.RLIMIT_NPROC)[1]
        cap = counts[0] + 15
        if hard != resource.RLIM_INFINITY:
            cap = min(cap, hard)
        self.assertEqual(done.stdout.split(), [str(cap)] * 2, done.stderr)

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "needs /proc")
    def test_a_left_behind_child_is_killed(self) -> None:
        # Only a scope reaches a child that left the process group.
        for systemd in MODES:
            for session in ["same-session", *(["own-session"] if systemd else [])]:
                with self.subTest(systemd=systemd, session=session):
                    done = self.python(ORPHAN, session, systemd=systemd, timeout=30)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertTrue(gone(int(done.stdout)))

    def test_a_timeout_kills_and_reports_124(self) -> None:
        for systemd in MODES:
            with self.subTest(systemd=systemd):
                started = time.monotonic()
                done = self.python("import time; time.sleep(30)", systemd=systemd, timeout=1)
                self.assertEqual(done.returncode, probe.TIMEOUT_EXIT)
                self.assertLess(time.monotonic() - started, 15)

    def test_exit_code_arguments_and_environment_pass_through(self) -> None:
        code = "import os, sys; print(sys.argv[1], sorted(os.environ)); sys.exit(7)"
        env = {"PATH": os.environ["PATH"], "HOME": "/nonexistent"}
        for systemd in MODES:
            with self.subTest(systemd=systemd):
                done = self.python(code, "${HOME} $$ %h", env=env, systemd=systemd)
                self.assertEqual(done.returncode, 7, done.stderr)
                self.assertTrue(done.stdout.startswith("${HOME} $$ %h ["), done.stdout)
                self.assertNotIn("XDG_RUNTIME_DIR", done.stdout)
                self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", done.stdout)


class SignalTests(unittest.TestCase):
    @unittest.skipUnless(Path("/proc/self/stat").exists(), "needs /proc")
    def test_a_second_signal_does_not_stop_the_cleanup(self) -> None:
        scripts = str(Path(probe.__file__).parent)
        for systemd in MODES:
            for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                with self.subTest(systemd=systemd, signal=signum.name), tempfile.TemporaryDirectory() as home:
                    pid_file = Path(home) / "pid"
                    # No pipes: a command left running would hold them open.
                    driver = subprocess.Popen(
                        [sys.executable, "-c", SIGNALLED_TWICE, scripts, str(systemd), str(int(signum)),
                         "--home", home, "--timeout", "30", "--", sys.executable, "-c", SLEEPER, str(pid_file)],
                    )  # fmt: skip
                    try:
                        for _ in range(200):
                            if pid_file.exists() or driver.poll() is not None:
                                break
                            time.sleep(0.05)
                        self.assertTrue(pid_file.exists(), "the command did not start")
                        driver.send_signal(signum)
                        self.assertEqual(driver.wait(timeout=20), 128 + signum)
                        self.assertTrue(gone(int(pid_file.read_text())), "the command is still running")
                    finally:
                        if driver.poll() is None:
                            driver.kill()
                            driver.wait()
                        if pid_file.exists() and alive(int(pid_file.read_text())):
                            os.kill(int(pid_file.read_text()), signal.SIGKILL)


@unittest.skipUnless(Path("/proc/self/comm").exists(), "needs /proc")
class TaskCountTests(unittest.TestCase):
    def test_a_name_cut_mid_character_is_still_counted(self) -> None:
        child = subprocess.Popen([sys.executable, "-c", CUT_NAME], stdout=subprocess.PIPE)
        try:
            child.stdout.readline()
            self.assertIn(bytes([0xE2, 0x82]), Path(f"/proc/{child.pid}/status").read_bytes())
            self.assertGreater(probe._user_tasks(), 0)
        finally:
            child.kill()
            child.communicate()

    @unittest.skipUnless(Path("/proc/self/status").exists(), "without /proc the count is ps")
    def test_the_count_is_not_above_what_ps_lists(self) -> None:
        # An over-count loosens the rlimit by as much.
        def listed() -> int:
            ps = ["ps", "-L", "-U", str(os.getuid()), "-o", "pid="]
            return len(subprocess.run(ps, capture_output=True, text=True, check=True, timeout=15).stdout.split())

        before = listed()
        counted = probe._user_tasks()
        self.assertLessEqual(counted, max(before, listed()) + COUNT_SLACK)


class EnvironmentTests(unittest.TestCase):
    def test_only_path_home_and_shim_roots(self) -> None:
        with tempfile.TemporaryDirectory() as real:
            (Path(real) / ".volta").mkdir()
            base = {"PATH": "/bin", "HOME": real, "PYENV_ROOT": "/opt/pyenv", "GH_TOKEN": "x"}
            self.assertEqual(
                probe.isolated_env("/tmp/h", base),
                {"PATH": "/bin", "HOME": "/tmp/h", "GOFLAGS": "-modcacherw", "VOLTA_HOME": f"{real}/.volta", "PYENV_ROOT": "/opt/pyenv"},
            )

    def test_the_venv_this_script_runs_in_leaves_path(self) -> None:
        base = {"PATH": os.pathsep.join(["/tmp/venv/bin", "/opt/bin", "/bin"])}
        with mock.patch.multiple(sys, prefix="/tmp/venv", base_prefix="/usr"):
            self.assertEqual(probe.isolated_env("/tmp/h", base)["PATH"], os.pathsep.join(["/opt/bin", "/bin"]))
        with mock.patch.multiple(sys, prefix="/tmp/venv", base_prefix="/tmp/venv"):
            self.assertEqual(probe.isolated_env("/tmp/h", base)["PATH"], base["PATH"])

    def test_usage_errors_run_nothing(self) -> None:
        for argv in (["--home", "/no/such/dir", "--", "true"], ["--home", "/tmp", "--timeout", "0", "--", "true"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    probe.main(argv)
            self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
