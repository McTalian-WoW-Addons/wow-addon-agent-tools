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
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import probe  # noqa: E402

DEPTH = 40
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
                done = self.python(CHAIN, "0", CHAIN, systemd=systemd, max_tasks=15, timeout=30)
                self.assertNotEqual(done.returncode, 0, done.stderr)
                self.assertIn("stopped at", done.stdout)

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


class EnvironmentTests(unittest.TestCase):
    def test_only_path_home_and_shim_roots(self) -> None:
        with tempfile.TemporaryDirectory() as real:
            (Path(real) / ".volta").mkdir()
            base = {"PATH": "/bin", "HOME": real, "PYENV_ROOT": "/opt/pyenv", "GH_TOKEN": "x"}
            self.assertEqual(
                probe.isolated_env("/tmp/h", base),
                {"PATH": "/bin", "HOME": "/tmp/h", "VOLTA_HOME": f"{real}/.volta", "PYENV_ROOT": "/opt/pyenv"},
            )

    def test_usage_errors_run_nothing(self) -> None:
        for argv in (["--home", "/no/such/dir", "--", "true"], ["--home", "/tmp", "--timeout", "0", "--", "true"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    probe.main(argv)
            self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
