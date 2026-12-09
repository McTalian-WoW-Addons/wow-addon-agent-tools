# /// script
# requires-python = ">=3.12"
# ///
"""Run a review probe under a hard limit on processes and time.

``probe.py --home DIR [--timeout SECONDS] -- COMMAND...`` runs COMMAND with
only PATH, HOME=DIR and the variables version-manager shims need. Where a
systemd user manager works, the command gets its own scope with a task cap and
the whole scope is killed at the end. Elsewhere it gets RLIMIT_NPROC and its
process group is killed.
Exit codes: the command's own, 124 timeout, 125 no limit could be enforced
(nothing was run), 2 usage.
"""

from __future__ import annotations

import argparse
import os
import resource
import secrets
import shutil
import signal
import subprocess
import sys
from pathlib import Path

TIMEOUT_EXIT = 124
REFUSED_EXIT = 125
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 600
MAX_TASKS = 100

# A shim that finds its install through HOME can re-run itself without end
# once HOME moves, so each root is kept, or named from the real HOME.
SHIM_ROOTS = {
    "VOLTA_HOME": ".volta",
    "PYENV_ROOT": ".pyenv",
    "ASDF_DATA_DIR": ".asdf",
    "MISE_DATA_DIR": ".local/share/mise",
}
_BUS_VARS = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


class LimitError(RuntimeError):
    """No hard limit can be enforced here."""


def _path_outside_venv(path: str) -> str:
    """*path* without the venv this script runs in, which `uv run` puts first."""
    if sys.prefix == sys.base_prefix:
        return path
    own = os.path.join(sys.prefix, "bin")
    return os.pathsep.join(entry for entry in path.split(os.pathsep) if entry != own) or os.defpath


def isolated_env(home: str, base: dict[str, str] | None = None) -> dict[str, str]:
    base = dict(os.environ) if base is None else base
    # -modcacherw: Go makes its module cache read-only, which blocks removal.
    env = {"PATH": _path_outside_venv(base.get("PATH", os.defpath)), "HOME": home, "GOFLAGS": "-modcacherw"}
    for name, default in SHIM_ROOTS.items():
        if base.get(name):
            env[name] = base[name]
        elif base.get("HOME") and (Path(base["HOME"]) / default).is_dir():
            env[name] = str(Path(base["HOME"]) / default)
    return env


# Without expand-environment=no, systemd-run rewrites `$` in the command. A
# systemd too old for the option fails the check below and gets the rlimit.
_SCOPE = ["systemd-run", "--user", "--scope", "-q", "--expand-environment=no"]


def has_systemd_scope() -> bool:
    """True when a user scope starts and its task cap is really applied."""
    if not shutil.which("systemd-run") or not shutil.which("systemctl"):
        return False
    read_cap = 'read -r line < /proc/self/cgroup; cat "/sys/fs/cgroup${line#0::}/pids.max"'
    try:
        proc = subprocess.run(
            [*_SCOPE, "-p", "TasksMax=17", "--", "sh", "-c", read_cap],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "17"


def _user_tasks() -> int:
    """How many tasks RLIMIT_NPROC already counts for this user."""
    uid = os.getuid()
    if not Path("/proc/self/status").exists():
        listed = subprocess.run(["ps", "-U", str(uid), "-o", "pid="], capture_output=True, text=True, timeout=15)
        if listed.returncode != 0:
            raise LimitError("cannot count this user's processes")
        return len(listed.stdout.split())
    total = 0
    for status in Path("/proc").glob("[0-9]*/status"):
        try:
            # A process name cut mid-character is not valid UTF-8.
            text = status.read_text(errors="replace")
            fields = dict(line.split(":", 1) for line in text.splitlines() if ":" in line)
        except OSError:
            continue
        if int(fields["Uid"].split()[0]) == uid:
            total += int(fields["Threads"])
    return total


def _rlimit(max_tasks: int):
    if os.getuid() == 0:
        raise LimitError("root ignores RLIMIT_NPROC and no systemd user scope works")
    cap = _user_tasks() + max_tasks
    hard = resource.getrlimit(resource.RLIMIT_NPROC)[1]
    if hard != resource.RLIM_INFINITY:
        cap = min(cap, hard)
    return lambda: resource.setrlimit(resource.RLIMIT_NPROC, (cap, cap))


def run(
    argv: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_tasks: int = MAX_TASKS,
    capture: bool = False,
    systemd: bool | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run *argv* under the limits and kill what it left behind.

    ``systemd=None`` picks the scope when it works. Raises LimitError, having
    run nothing, when no limit can be enforced.
    """
    env = dict(os.environ if env is None else env)
    if systemd is None:
        systemd = has_systemd_scope()
    unit, limit = "", None
    if systemd:
        unit = f"wow-dev-probe-{os.getpid()}-{secrets.token_hex(4)}.scope"
        # systemd-run needs the user bus; the command gets only what env named.
        added = [name for name in _BUS_VARS if name not in env and name in os.environ]
        env.update({name: os.environ[name] for name in added})
        argv = [
            *_SCOPE, f"--unit={unit}",
            "-p", f"TasksMax={max_tasks}",
            "-p", f"RuntimeMaxSec={int(timeout) + 5}",
            "-p", "TimeoutStopSec=1",
            "--", "env", *(arg for name in added for arg in ("-u", name)), *argv,
        ]  # fmt: skip
    else:
        limit = _rlimit(max_tasks)
    pipe = subprocess.PIPE if capture else None
    proc = subprocess.Popen(
        argv, env=env, stdout=pipe, stderr=pipe, text=True, errors="replace", start_new_session=True, preexec_fn=limit
    )

    def kill_tree() -> None:
        if unit:
            subprocess.run(["systemctl", "--user", "kill", "--signal=SIGKILL", unit], capture_output=True, timeout=15)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    out = err = None
    code = None
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # A leftover child can hold the pipes open after the command ended.
            code = TIMEOUT_EXIT if proc.poll() is None else proc.returncode
            kill_tree()
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    finally:
        kill_tree()
    if code is None:
        code = proc.wait()
    return subprocess.CompletedProcess(argv, code if code >= 0 else 128 - code, out, err)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", required=True, help="empty directory to use as HOME")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"seconds, at most {MAX_TIMEOUT}")
    parser.add_argument("command", nargs="+", help="after --")
    args = parser.parse_args(argv)
    if not Path(args.home).is_dir():
        parser.error(f"--home is not a directory: {args.home}")
    if not 0 < args.timeout <= MAX_TIMEOUT:
        parser.error(f"--timeout must be 1 to {MAX_TIMEOUT}")

    def stop(signum: int, _frame: object) -> None:
        # `uv run` forwards a group signal, so a second one follows and would
        # interrupt the cleanup.
        for other in _STOP_SIGNALS:
            signal.signal(other, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    for signum in _STOP_SIGNALS:
        signal.signal(signum, stop)
    try:
        done = run(args.command, env=isolated_env(str(Path(args.home).resolve())), timeout=args.timeout)
    except (LimitError, OSError) as err:
        print(f"probe.py: not run: {err}", file=sys.stderr)
        return REFUSED_EXIT
    if done.returncode == TIMEOUT_EXIT:
        print(f"probe.py: exit 124, killed after {args.timeout}s if it timed out", file=sys.stderr)
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
