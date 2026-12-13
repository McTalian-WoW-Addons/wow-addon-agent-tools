# /// script
# requires-python = ">=3.12"
# ///
"""Deploy an addon build to a device that runs the game, read back what the in-game tests
and the addon's own log saved, grade the results against a verification plan, and copy
config between flavors.

The device is any SSH host that keeps the game under ``<home>/<DECK_WOW_DIR>/<flavor
folder>/`` (a Steam Deck in the usual case). Settings come from ``<repo>/.env`` and the
environment, which wins. A linked worktree without a ``.env`` reads the main checkout's. A ``.env``
that git tracks, or that links to a tracked file, is refused: it would let a branch choose the host.

  DECK_HOST           ssh target, e.g. deck@mydeck.local (required)
  DECK_WOW_DIR        game root relative to the remote home (default: World of Warcraft)
  DECK_ACCOUNT        WTF account folder; detected when exactly one exists
  DECK_BUILD_TARGET   make target that builds the addon (default: dev)
  DECK_LOG_PATH       dotted path of the addon's saved log under <DB> (used by ``log``)

Tests set DECK_LOCAL_ROOT to treat a local directory as the remote home, with
DECK_FAKE_PROCESSES and DECK_FAKE_UTC_OFFSET standing in for the device's answers.

``deploy`` and ``status`` cover every addon folder in the repo. Saved results and config are
read from the core (first) addon's SavedVariables.

Saved results follow the in-game test contract: ``<DB>.global.testResults[suite]`` holds
``successes``, ``failures``, ``failed`` (list), ``notes`` (list), ``time``, ``addonVersion``
and ``interface``, and may hold ``running``, ``cases`` and ``selection``. ``<DB>`` is the first ``## SavedVariables:`` name in the addon's TOC.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections.abc import Callable
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import luatable
import verify

DEFAULT_WOW_DIR = "World of Warcraft"
RESULTS_PATH = "global.testResults"
COMPANIONS = ("!BugGrabber", "BugSack")
BUGGRABBER_FILE = "!BugGrabber.lua"
MIN_EPOCH = 1_000_000_000  # smaller numbers are uptimes or counters, not dates
CASE_KEYS = ("section", "name", "ok", "detail", "skip")
SELECTION_KEYS = ("words", "tags", "ran", "notRun", "skipped", "errored", "timedOut")
# A scenario takes the first of these that any of its cases has.
CASE_RANK = ("fail", "not-run", "missing", "skipped", "pass")


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


def main_checkout(root: Path) -> Path | None:
    """The main checkout when *root* is a linked worktree or an approved fork
    build tree, else None."""
    approval = C.build_approval(root)
    if approval is not None:
        return Path(approval["main"])
    dirs = C.run(["git", "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"], cwd=root)
    lines = dirs.stdout.splitlines()
    if dirs.returncode != 0 or len(lines) != 2 or lines[0] == lines[1]:
        return None
    listed = C.run(["git", "worktree", "list", "--porcelain"], cwd=root)
    first = listed.stdout.partition("\n")[0]
    return Path(first.removeprefix("worktree ")) if first.startswith("worktree ") else None


def find_env_file(root: Path) -> Path | None:
    """``<root>/.env``, else in a linked worktree the main checkout's; None when neither is there."""
    path = root / ".env"
    if path.is_file():
        return path
    main = main_checkout(root)
    if main is not None and (main / ".env").is_file():
        return main / ".env"
    return None


def load_env_file(root: Path) -> dict[str, str]:
    """Read simple KEY=VALUE lines from the ``.env`` of *root*; comments and blanks are skipped."""
    out: dict[str, str] = {}
    path = find_env_file(root)
    if path is None:
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip("'\"")
    return out


def is_tracked(path: Path) -> bool:
    """Whether the repository holding *path*, if any, tracks it."""
    if not path.parent.is_dir():
        return False
    command = ["git", "--literal-pathspecs", "ls-files", "--error-unmatch", "--", path.name]
    return C.run(command, cwd=path.parent).returncode == 0


def refuse_tracked_env(path: Path) -> None:
    """Stop before anything is read from a ``.env`` that is, or links to, a committed file."""
    if not os.path.lexists(path):
        return
    if is_tracked(path) or is_tracked(Path(os.path.realpath(path))):
        C.die(
            f"{path} is, or links to, a file git tracks, so a branch could choose the device; "
            "keep .env untracked and ignored",
            C.USAGE,
        )


class Settings:
    def __init__(self, root: Path, environ: dict[str, str] | None = None) -> None:
        # The root's own even when it leads nowhere, then the file that will be read.
        refuse_tracked_env(root / ".env")
        self.env_file = find_env_file(root)
        if self.env_file is not None:
            refuse_tracked_env(self.env_file)
        env = load_env_file(root)
        env.update(os.environ if environ is None else environ)
        self.root = root
        self.host = env.get("DECK_HOST", "")
        self.wow_dir = env.get("DECK_WOW_DIR", DEFAULT_WOW_DIR)
        self.account = env.get("DECK_ACCOUNT", "")
        self.build_target = env.get("DECK_BUILD_TARGET", "dev")
        self.log_path = env.get("DECK_LOG_PATH", "")
        self.local_root = env.get("DECK_LOCAL_ROOT", "")
        self.fake_processes = env.get("DECK_FAKE_PROCESSES", "")
        self.fake_utc_offset = env.get("DECK_FAKE_UTC_OFFSET", "+0000")


# --------------------------------------------------------------------------
# Transports: ssh in real use, a local directory in tests
# --------------------------------------------------------------------------


class Transport:
    def read(self, path: str) -> bytes | None: ...
    def write(self, path: str, data: bytes) -> None: ...
    def listdir(self, path: str) -> list[str] | None: ...
    def isdir(self, path: str) -> bool: ...
    def copy(self, src: str, dst: str) -> None: ...
    def remove(self, path: str) -> None: ...
    def sync_dir(self, local: Path, remote: str) -> None: ...
    def processes(self) -> list[str]: ...
    def mtime(self, path: str) -> float | None: ...
    def utc_offset(self) -> timedelta: ...


class LocalTransport(Transport):
    def __init__(self, root: Path, fake_processes: str = "", fake_utc_offset: str = "+0000") -> None:
        self.root = root
        self.fake_processes = fake_processes
        self.fake_utc_offset = fake_utc_offset

    def _p(self, path: str) -> Path:
        return self.root / path

    def read(self, path: str) -> bytes | None:
        p = self._p(path)
        return p.read_bytes() if p.is_file() else None

    def write(self, path: str, data: bytes) -> None:
        p = self._p(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def listdir(self, path: str) -> list[str] | None:
        p = self._p(path)
        return sorted(c.name for c in p.iterdir()) if p.is_dir() else None

    def isdir(self, path: str) -> bool:
        return self._p(path).is_dir()

    def copy(self, src: str, dst: str) -> None:
        s, d = self._p(src), self._p(dst)
        d.parent.mkdir(parents=True, exist_ok=True)
        if s.is_dir():
            shutil.copytree(s, d)
        else:
            shutil.copy2(s, d)

    def remove(self, path: str) -> None:
        p = self._p(path)
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()

    def sync_dir(self, local: Path, remote: str) -> None:
        dest = self._p(remote)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(local, dest)

    def processes(self) -> list[str]:
        return [ln for ln in self.fake_processes.splitlines() if ln.strip()]

    def mtime(self, path: str) -> float | None:
        p = self._p(path)
        return p.stat().st_mtime if p.is_file() else None

    def utc_offset(self) -> timedelta:
        return parse_utc_offset(self.fake_utc_offset)


SSH_FAILED = 3  # ssh itself could not run the command (exit 255)
COMMAND_FAILED = 4  # the command ran and failed in a way that is not "no match" or "missing"
UNPARSEABLE = 5  # a saved-variables file was read but is not valid Lua


class SshTransport(Transport):
    def __init__(self, host: str) -> None:
        self.host = host

    def _ssh(self, command: str, data: bytes | None = None) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", self.host, command],
            input=data,
            capture_output=True,
        )
        if proc.returncode == 255:
            detail = proc.stderr.decode(errors="replace").strip()
            C.die(f"ssh to {self.host} failed: {detail or 'no detail'}", SSH_FAILED)
        return proc

    def read(self, path: str) -> bytes | None:
        proc = self._ssh(f"cat -- {shlex.quote(path)}")
        if proc.returncode == 0:
            return proc.stdout
        if proc.returncode == 1:
            return None  # cat: no such file
        C.die(f"reading {path} on {self.host} failed (exit {proc.returncode}): {proc.stderr.decode(errors='replace').strip()}", COMMAND_FAILED)

    def write(self, path: str, data: bytes) -> None:
        parent = os.path.dirname(path) or "."
        cmd = f"mkdir -p {shlex.quote(parent)} && cat > {shlex.quote(path)}"
        proc = self._ssh(cmd, data)
        if proc.returncode != 0:
            C.die(f"could not write {path} on {self.host}: {proc.stderr.decode(errors='replace')}", C.FAIL)

    def listdir(self, path: str) -> list[str] | None:
        proc = self._ssh(f"ls -1 -- {shlex.quote(path)}")
        if proc.returncode != 0:
            return None
        return [ln for ln in proc.stdout.decode(errors="replace").splitlines() if ln]

    def isdir(self, path: str) -> bool:
        return self._ssh(f"test -d {shlex.quote(path)}").returncode == 0

    def copy(self, src: str, dst: str) -> None:
        parent = os.path.dirname(dst) or "."
        cmd = f"mkdir -p {shlex.quote(parent)} && cp -a -- {shlex.quote(src)} {shlex.quote(dst)}"
        proc = self._ssh(cmd)
        if proc.returncode != 0:
            C.die(f"could not copy {src} on {self.host}: {proc.stderr.decode(errors='replace')}", C.FAIL)

    def remove(self, path: str) -> None:
        self._ssh(f"rm -rf -- {shlex.quote(path)}")

    def sync_dir(self, local: Path, remote: str) -> None:
        self._ssh(f"mkdir -p {shlex.quote(remote)}")
        proc = subprocess.run(
            [
                "rsync",
                "-az",
                "--delete",
                "-e",
                "ssh -o BatchMode=yes",
                f"{local}/",
                f"{self.host}:{remote}/",
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            C.die(f"rsync to {self.host} failed: {proc.stderr}", C.FAIL)

    def processes(self) -> list[str]:
        proc = self._ssh("pgrep -a -i wow")
        if proc.returncode not in (0, 1):  # 1 is pgrep's "nothing matched"
            C.die(f"pgrep on {self.host} failed (exit {proc.returncode}): {proc.stderr.decode(errors='replace').strip()}", COMMAND_FAILED)
        return [ln for ln in proc.stdout.decode(errors="replace").splitlines() if ln]

    def mtime(self, path: str) -> float | None:
        proc = self._ssh(f"stat -c %Y -- {shlex.quote(path)}")
        return float(proc.stdout) if proc.returncode == 0 else None

    def utc_offset(self) -> timedelta:
        proc = self._ssh("date +%z")
        if proc.returncode != 0:
            C.die(f"could not read the time zone of {self.host}: {proc.stderr.decode(errors='replace')}", C.FAIL)
        return parse_utc_offset(proc.stdout.decode(errors="replace"))


def parse_utc_offset(text: str) -> timedelta:
    """The offset ``date +%z`` prints, e.g. ``-0700``."""
    m = re.fullmatch(r"([+-])(\d{2})(\d{2})", text.strip())
    if m is None:
        C.die(f"unreadable UTC offset: {text.strip()!r}", C.FAIL)
    offset = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
    return -offset if m.group(1) == "-" else offset


def make_transport(settings: Settings) -> Transport:
    if settings.local_root:
        return LocalTransport(Path(settings.local_root), settings.fake_processes, settings.fake_utc_offset)
    if not settings.host:
        C.die(
            f"DECK_HOST is not set (looked in the environment and {settings.env_file or settings.root / '.env'}; "
            "put it there, e.g. DECK_HOST=deck@mydeck.local)",
            C.USAGE,
        )
    return SshTransport(settings.host)


# --------------------------------------------------------------------------
# Addon and flavor facts
# --------------------------------------------------------------------------


def flavor_entry(name: str) -> dict:
    for f in C.FLAVORS:
        if name in (f["name"], f["folder"]):
            return f
    C.die(f"unknown flavor: {name} (try: {', '.join(f['name'] for f in C.FLAVORS)})", C.USAGE)


def resolve_flavors(arg: str | None) -> list[dict]:
    if not arg or arg == "all":
        return list(C.FLAVORS)
    return [flavor_entry(n.strip()) for n in arg.split(",") if n.strip()]


def addon_facts(root: Path) -> tuple[list[str], str]:
    """Return (addon directory names, core first; first SavedVariables name from the core TOC)."""
    profile = C.load_profile(root)
    addon = profile.get("addonDir")
    if not addon:
        C.die("no addon directory found in this repo (expected <Name>/<Name>.toc)", C.USAGE)
    toc = root / addon / f"{addon}.toc"
    db_var = ""
    if toc.is_file():
        m = re.search(r"^##\s*SavedVariables:\s*(.+)$", toc.read_text(encoding="utf-8"), re.M | re.I)
        if m:
            db_var = m.group(1).split(",")[0].strip()
    modules = [a["dir"] for a in (profile.get("addons") or [])[1:]]
    return [addon, *modules], db_var


class Device:
    """One device: paths into each flavor's install, and what is running."""

    def __init__(self, settings: Settings, transport: Transport, addons: list[str], db_var: str) -> None:
        self.s = settings
        self.t = transport
        self.addons = addons
        self.addon = addons[0]  # the core addon: saved variables and results are its
        self.db_var = db_var
        self._account = settings.account

    def base(self, flavor: dict) -> str:
        return f"{self.s.wow_dir}/{flavor['folder']}"

    def installed(self, flavor: dict) -> bool:
        return self.t.isdir(self.base(flavor))

    def addons_dir(self, flavor: dict) -> str:
        return f"{self.base(flavor)}/Interface/AddOns"

    def account(self, flavors: list[dict]) -> str:
        if self._account:
            return self._account
        for flavor in flavors:
            names = self.t.listdir(f"{self.base(flavor)}/WTF/Account") or []
            names = [n for n in names if n != "SavedVariables"]
            if len(names) == 1:
                self._account = names[0]
                return self._account
            if len(names) > 1:
                C.die(f"several WTF accounts found ({', '.join(names)}); set DECK_ACCOUNT", C.USAGE)
        C.die("no WTF account folder found on the device; launch the game once or set DECK_ACCOUNT", C.USAGE)

    def sv_dir(self, flavor: dict) -> str:
        return f"{self.base(flavor)}/WTF/Account/{self.account(C.FLAVORS)}/SavedVariables"

    def sv_path(self, flavor: dict, name: str | None = None) -> str:
        return f"{self.sv_dir(flavor)}/{name or self.addon + '.lua'}"

    def running(self, flavor: dict, lines: list[str] | None = None) -> bool:
        pattern = re.compile(r"[\\/]" + re.escape(flavor["folder"]) + r"[\\/]")
        return any(pattern.search(ln) for ln in (lines if lines is not None else self.t.processes()))

    def load_sv(self, flavor: dict, name: str | None = None) -> dict | None:
        raw = self.t.read(self.sv_path(flavor, name))
        if raw is None:
            return None
        try:
            return luatable.loads(raw.decode("utf-8", errors="replace"))
        except luatable.LuaSyntaxError as exc:
            C.die(f"{self.sv_path(flavor, name)} is not valid Lua ({exc}); it may be truncated", UNPARSEABLE)

    def installed_version(self, flavor: dict, addon: str | None = None) -> str | None:
        name = addon or self.addon
        raw = self.t.read(f"{self.addons_dir(flavor)}/{name}/{name}.toc")
        if raw is None:
            return None
        m = re.search(r"^##\s*Version:\s*(.+)$", raw.decode(errors="replace"), re.M)
        return m.group(1).strip() if m else ""


def dig(tree: Any, dotted: str) -> Any:
    """Follow a dotted path through nested dicts; None when any step is missing."""
    node = tree
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def put(tree: dict, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = tree
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _listify(table: Any) -> list:
    if isinstance(table, dict):
        try:
            return luatable.as_list(table)
        except ValueError:
            return list(table.values())
    return []


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def device_for(args: argparse.Namespace) -> Device:
    root = C.repo_root(Path.cwd())
    settings = Settings(root)
    addons, db_var = addon_facts(root)
    return Device(settings, make_transport(settings), addons, db_var)


def cmd_flavors(args: argparse.Namespace) -> int:
    rows = [
        {"name": f["name"], "folder": f["folder"], "interface": f["band"], "product": f["product"]}
        for f in C.FLAVORS
    ]

    def _text(o: dict) -> None:
        for r in o["flavors"]:
            print(f"{r['name']:16} {r['folder']:16} interface {r['interface']:14} {r['product']}")

    C.emit({"flavors": rows}, args.json, _text)
    return C.OK


def _version_label(version: str | None) -> str:
    return version if version is not None else "addon not installed"


def cmd_status(args: argparse.Namespace) -> int:
    dev = device_for(args)
    lines = dev.t.processes()
    rows = []
    for flavor in resolve_flavors(args.flavors):
        installed = dev.installed(flavor)
        entry = {"flavor": flavor["name"], "folder": flavor["folder"], "installed": installed}
        if installed:
            versions = [{"name": a, "version": dev.installed_version(flavor, a)} for a in dev.addons]
            entry["addonVersion"] = versions[0]["version"]
            entry["addons"] = versions
            entry["running"] = dev.running(flavor, lines)
            present = dev.t.listdir(dev.addons_dir(flavor)) or []
            entry["companions"] = [c for c in COMPANIONS if c in present]
        rows.append(entry)

    def _text(o: dict) -> None:
        for r in o["flavors"]:
            if not r["installed"]:
                print(f"{r['flavor']:16} not installed")
                continue
            run = "running" if r["running"] else "closed"
            version = _version_label(r["addonVersion"])
            print(f"{r['flavor']:16} {run:8} {version}  companions: {', '.join(r['companions']) or 'none'}")
            for module in r["addons"][1:]:
                print(f"{'':25} {module['name']}: {_version_label(module['version'])}")

    env_file = str(dev.s.env_file) if dev.s.env_file else None
    C.emit({"addon": dev.addon, "addons": dev.addons, "envFile": env_file, "flavors": rows}, args.json, _text)
    return C.OK


def cmd_deploy(args: argparse.Namespace) -> int:
    # With --no-build too: the game would run what a fork committed.
    here = C.repo_root(Path.cwd())
    if C.build_approval(here) is None:
        C.refuse_in_fork_tree(here, "deploy")
    dev = device_for(args)
    root = dev.s.root
    if not args.no_build:
        build = C.run(["make", dev.s.build_target], cwd=root, timeout=1200)
        if build.returncode != 0:
            print(build.stdout[-2000:] + build.stderr[-2000:], file=sys.stderr)
            C.die(f"build failed: make {dev.s.build_target}", C.FAIL)
    built = {addon: root / ".release" / addon for addon in dev.addons}
    # Every addon must have been built before any is synced, so a device never gets half a build.
    missing = [str(path) for path in built.values() if not path.is_dir()]
    if missing:
        C.die(f"build output not found: {', '.join(missing)} (run the build, or set DECK_BUILD_TARGET)", C.FAIL)
    lines = dev.t.processes()
    results = []
    for flavor in resolve_flavors(args.flavors):
        if not dev.installed(flavor):
            results.append({"flavor": flavor["name"], "status": "skipped: not installed"})
            continue
        running = dev.running(flavor, lines)
        if args.dry_run:
            results.append({"flavor": flavor["name"], "status": "dry run", "running": running})
            continue
        for addon, path in built.items():
            dev.t.sync_dir(path, f"{dev.addons_dir(flavor)}/{addon}")
        results.append({"flavor": flavor["name"], "status": "synced", "running": running})

    def _text(o: dict) -> None:
        if len(o["addons"]) > 1:
            print(f"addons: {', '.join(o['addons'])}")
        for r in o["results"]:
            note = "  (client running: /reload; restart if files or the TOC changed)" if r.get("running") else ""
            print(f"{r['flavor']:16} {r['status']}{note}")

    C.emit({"addon": dev.addon, "addons": dev.addons, "results": results}, args.json, _text)
    return C.OK


def collect_results(dev: Device, flavor: dict, path: str) -> dict | None:
    sv = dev.load_sv(flavor)
    if sv is None or dev.db_var not in sv:
        return None
    suites = dig(sv[dev.db_var], path) or {}
    out = {}
    for name, entry in suites.items():
        if not isinstance(entry, dict):
            continue
        out[name] = {
            "time": entry.get("time"),
            "timestamp": entry.get("timestamp"),
            "addonVersion": entry.get("addonVersion"),
            "interface": entry.get("interface"),
            "successes": entry.get("successes"),
            "failures": entry.get("failures"),
            "failed": _listify(entry.get("failed")),
            "notes": _listify(entry.get("notes")),
            "running": entry.get("running") is True,
            "cases": [
                {key: case.get(key) for key in CASE_KEYS}
                for case in _listify(entry.get("cases"))
                if isinstance(case, dict)
            ],
            "selection": _selection(entry.get("selection")),
        }
    return out


def _selection(saved: Any) -> dict | None:
    """What a verify run was asked for and what happened to its steps; None for other suites."""
    if not isinstance(saved, dict):
        return None
    return {key: _listify(saved.get(key)) for key in SELECTION_KEYS}


def _selection_lines(selection: dict | None) -> list[str]:
    """Text lines for a saved selection: what ran, and each skipped, errored or timed-out step with its reason."""
    if not selection:
        return []
    lines = [f"   selection: {len(selection['ran'])} ran, {len(selection['notRun'])} not run"]
    for key, label, why in (("skipped", "skipped", "reason"), ("errored", "errored", "error"), ("timedOut", "timed out", None)):
        entries = selection[key]
        if not entries:
            continue
        lines.append(f"   {label}: {len(entries)}")
        for entry in entries:
            if isinstance(entry, dict):
                name = entry.get("name", "?")
                detail = entry.get(why) if why else None
                lines.append(f"     - {name}" + (f": {detail}" if detail else ""))
            else:
                lines.append(f"     - {entry}")
    return lines


def parse_since(text: str | None) -> float | None:
    """Epoch seconds for an ISO date or datetime; a time with no zone is read as UTC."""
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        C.die(f"--since needs an ISO date or time, e.g. 2026-11-28T16:00:00Z (got {text!r})", C.USAGE)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


def _bug_time(raw: Any, offset: Callable[[], timedelta]) -> float | None:
    """Epoch seconds for a BugGrabber time: a number as is, an older "%Y/%m/%d %H:%M:%S" string in the device's zone, else None."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return raw or None
    if isinstance(raw, str):
        try:
            return datetime.strptime(raw.strip(), "%Y/%m/%d %H:%M:%S").replace(tzinfo=timezone(offset())).timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    return None


def collect_bugs(dev: Device, flavor: dict, matches: list[str], since: float | None = None) -> dict | None:
    """Saved errors whose message or stack contains any of *matches*."""
    sv = dev.load_sv(flavor, BUGGRABBER_FILE)
    if sv is None or "BugGrabberDB" not in sv:
        return None
    errors = _listify(sv["BugGrabberDB"].get("errors"))
    matching = []
    undated = 0
    zone: list[timedelta] = []

    def offset() -> timedelta:  # asked of the device only when a string time needs it
        if not zone:
            zone.append(dev.t.utc_offset())
        return zone[0]

    for err in errors:
        text = f"{err.get('message', '')}\n{err.get('stack', '')}"
        when = _bug_time(err.get("time"), offset)
        if since is not None and when is not None and when < since:
            continue
        if any(match in text for match in matches):
            if since is not None and when is None:
                undated += 1
            try:
                iso = datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if when else None
            except (ValueError, OverflowError, OSError):
                iso = None
            matching.append(
                {"time": iso, "count": err.get("counter"), "message": str(err.get("message", ""))[:300]}
            )
    return {"total": len(errors), "matching": matching, "undated": undated}


def cmd_results(args: argparse.Namespace) -> int:
    dev = device_for(args)
    flavor = flavor_entry(args.flavor)
    results = collect_results(dev, flavor, args.path)
    if results is None:
        C.die(f"no saved variables for {dev.addon} on {flavor['name']} (reload the game first)", C.FAIL)
    failing = [n for n, s in results.items() if (s["failures"] or 0) > 0]
    obj = {"flavor": flavor["name"], "suites": results, "ok": not failing}

    def _text(o: dict) -> None:
        for name, s in o["suites"].items():
            head = f"== {name}  [{s['time']}  {s['addonVersion']}  interface {s['interface']}]"
            print(head)
            if s["successes"] is not None:
                print(f"   successes={s['successes']} failures={s['failures']}")
            for f in s["failed"]:
                print(f"   FAILED: {f}")
            for line in _selection_lines(s.get("selection")):
                print(line)
            if not args.quiet:
                for n in s["notes"]:
                    print(f"   note: {n}")

    C.emit(obj, args.json, _text)
    return C.OK if not failing else C.FAIL


def cmd_bugs(args: argparse.Namespace) -> int:
    dev = device_for(args)
    flavor = flavor_entry(args.flavor)
    matches = [args.match] if args.match else dev.addons
    bugs = collect_bugs(dev, flavor, matches, parse_since(args.since))
    if bugs is None:
        C.die(f"no BugGrabber saved variables on {flavor['name']} (is BugGrabber installed there?)", C.FAIL)
    obj = {"flavor": flavor["name"], "match": ", ".join(matches), **bugs}

    def _text(o: dict) -> None:
        print(f"{o['flavor']}: {o['total']} error(s) saved, {len(o['matching'])} mention {o['match']!r}")
        for m in o["matching"]:
            print(f"  [{m['time']}] x{m['count']} {m['message']}")
        if o["undated"]:
            print(f"  {o['undated']} of these have no readable time and were not filtered by --since")

    C.emit(obj, args.json, _text)
    return C.OK if not bugs["matching"] else C.FAIL


def flat_text(entry: Any) -> str:
    """One log entry as a single line of ``key=value`` pairs, nested keys dotted."""
    if not isinstance(entry, dict):
        return _lua_text(entry)
    return " ".join(f"{key}={_lua_text(value)}" for key, value in flatten(entry).items() if key)


def _lua_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return "{}"  # flatten leaves only empty tables as values
    return str(value).replace("\r", "\\r").replace("\n", "\\n")


def entry_time(value: Any, offset: timedelta) -> float | None:
    """Epoch seconds for a saved entry time; a date string with no zone is the device's local time."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value < MIN_EPOCH:
                return None
            epoch = float(value)
        elif isinstance(value, str):
            when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone(offset))
            epoch = when.timestamp()
        else:
            return None
        datetime.fromtimestamp(epoch, timezone.utc)  # e.g. milliseconds, or past year 9999 in UTC
    except (ValueError, OverflowError, OSError):
        return None
    return epoch


def keyed_entries(table: dict) -> list:
    """A log table's entries in numeric key order; entries under other keys follow in file order."""

    def rank(key: Any) -> tuple[int, float]:
        return (0, key) if isinstance(key, (int, float)) else (1, 0)

    return [table[key] for key in sorted(table, key=rank)]


def oldest_first(entries: list, times: list[float | None]) -> list[tuple[Any, float | None]]:
    """Pair entries with their times, ordered by time when every entry has one, else left as given."""
    pairs = list(zip(entries, times))
    if all(when is not None for when in times):
        pairs.sort(key=lambda pair: pair[1])
    return pairs


def offset_label(offset: timedelta) -> str:
    """``-07:00`` style, as an ISO time carries it."""
    return datetime(2000, 1, 1, tzinfo=timezone(offset)).isoformat()[-6:]


def zoneless_since_warning(text: str | None, offset: timedelta) -> str | None:
    """A hint for a --since with no zone on a device whose local time is not UTC."""
    if not text or not offset:
        return None
    when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if when.tzinfo is not None:
        return None
    local = when.replace(tzinfo=timezone(offset)).isoformat()
    return (
        f"--since {text} has no zone and was read as UTC, but entry times are saved in the device's local time "
        f"(UTC{offset_label(offset)}): for device local time use --since {local}"
    )


def _utc(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def log_warnings(
    running: bool, since: float | None, written: float | None, first: float | None, matched: int, undated: int
) -> list[str]:
    """Why the saved log may not cover what was asked for."""
    out = []
    if written is None:
        unchecked = ", so it was not checked against --since" if since is not None else ""
        out.append(f"could not read when the file was written{unchecked}")
    if running:
        out.append(
            "the client is running: nothing since the last write is in the file, "
            "and the next reload or logout overwrites it"
        )
    if since is not None and written is not None and written < since:
        out.append("the file was last written before --since: reload or log out, unless the game crashed")
    elif since is not None and matched == 0 and first is not None and first > since:
        out.append("the log starts after --since: a newer game session may have replaced the one you want")
    if since is not None and undated:
        out.append(f"{undated} entries have no readable time and were not filtered by --since (see --time-field)")
    if matched == 0:
        out.append(
            "no matching entry is not proof nothing happened: a crash or alt-F4 never writes the log, "
            "and restricted content may be saved as placeholders"
        )
    return out


def cmd_log(args: argparse.Namespace) -> int:
    dev = device_for(args)
    flavor = flavor_entry(args.flavor)
    path = args.path or dev.s.log_path
    if not path:
        C.die(
            "where the addon saves its log is not set: pass --path or put DECK_LOG_PATH in .env "
            "(a dotted path under the DB, e.g. global.logger)",
            C.USAGE,
        )
    since = parse_since(args.since)
    sv_path = dev.sv_path(flavor)
    written = dev.t.mtime(sv_path)
    sv = dev.load_sv(flavor)
    if sv is None or dev.db_var not in sv:
        C.die(
            f"no saved variables for {dev.addon} on {flavor['name']} (reload the game first; "
            "a crash or alt-F4 never writes them)",
            C.FAIL,
        )
    table = dig(sv[dev.db_var], path)
    if not isinstance(table, dict):
        C.die(f"no log table at {path} in {dev.db_var} on {flavor['name']} (file written {_utc(written) or 'at an unknown time'})", C.FAIL)
    entries = keyed_entries(table)
    offset = dev.t.utc_offset()
    times = [
        entry_time(dig(e, args.time_field) if isinstance(e, dict) else None, offset) for e in entries
    ]
    matched, undated = [], 0
    for entry, when in oldest_first(entries, times):
        if since is not None:
            if when is None:
                undated += 1
            elif when < since:
                continue
        if args.match and args.match not in flat_text(entry):
            continue
        matched.append(entry)
    dated = [t for t in times if t is not None]
    first, last = (min(dated), max(dated)) if dated else (None, None)
    running = dev.running(flavor)
    warnings = log_warnings(running, since, written, first, len(matched), undated)
    hint = zoneless_since_warning(args.since, offset)
    if hint:
        warnings.insert(0, hint)
    shown = matched[-args.limit :] if args.limit > 0 else matched
    obj = {
        "flavor": flavor["name"],
        "path": path,
        "written": _utc(written),
        "utcOffset": offset_label(offset),
        "running": running,
        "first": _utc(first),
        "last": _utc(last),
        "total": len(entries),
        "matched": len(matched),
        "entries": shown,
        "warnings": warnings,
    }

    def _text(o: dict) -> None:
        span = f", entries {o['first']} to {o['last']}" if o["first"] else ""
        print(
            f"{o['flavor']}: {o['path']} in a file written {o['written'] or 'at an unknown time'}{span} "
            f"(device UTC{o['utcOffset']})"
        )
        print(f"{o['matched']} of {o['total']} entries match")
        for warning in o["warnings"]:
            print(f"warning: {warning}")
        if o["matched"] > len(o["entries"]):
            print(f"  ... {o['matched'] - len(o['entries'])} older not shown (raise --limit, 0 for all)")
        for entry in o["entries"]:
            print(f"  {flat_text(entry)}")

    C.emit(obj, args.json, _text)
    return C.OK


def cmd_matrix(args: argparse.Namespace) -> int:
    dev = device_for(args)
    since = parse_since(args.since)
    rows = []
    for flavor in resolve_flavors(args.flavors):
        if not dev.installed(flavor):
            continue
        results = collect_results(dev, flavor, args.path)
        bugs = collect_bugs(dev, flavor, dev.addons, since)
        suites = {
            n: {"successes": s["successes"], "failures": s["failures"]}
            for n, s in (results or {}).items()
            if s["successes"] is not None
        }
        rows.append(
            {
                "flavor": flavor["name"],
                "saved": results is not None,
                "suites": suites,
                "bugs": None if bugs is None else len(bugs["matching"]),
                "bugsUndated": 0 if bugs is None else bugs["undated"],
            }
        )
    ok = all(
        r["saved"] and all((s["failures"] or 0) == 0 for s in r["suites"].values()) and not r["bugs"]
        for r in rows
    )

    def _text(o: dict) -> None:
        for r in o["flavors"]:
            if not r["saved"]:
                print(f"{r['flavor']:16} no saved results")
                continue
            parts = [f"{n} {s['successes']}/{s['failures']}" for n, s in sorted(r["suites"].items())]
            bugs = "n/a" if r["bugs"] is None else str(r["bugs"])
            print(f"{r['flavor']:16} " + " | ".join(parts) + f" | errors naming the addon: {bugs}")
            if r["bugsUndated"]:
                print(f"{'':16} {r['bugsUndated']} of those have no readable time and were not filtered by --since")
        print("all clean" if o["ok"] else "needs attention")

    C.emit({"addon": dev.addon, "flavors": rows, "ok": ok}, args.json, _text)
    return C.OK if ok else C.FAIL


# --------------------------------------------------------------------------
# check: saved results graded against a verification plan (verify.py, schema 1)
# --------------------------------------------------------------------------


def built_from(version: str, sha: str) -> bool:
    """Whether a build version carries the build tool's ``-g<sha7>`` suffix for *sha*."""
    return f"-g{sha[:7].lower()}" in version.lower()


def saved_before(saved: dict, since: float, offset: timedelta) -> bool:
    """Whether a suite's run is not known to have started at or after *since*. ``timestamp`` is
    epoch seconds; without it ``time`` is the device's local time."""
    when = entry_time(saved["timestamp"], offset)
    if when is None:
        when = entry_time(saved["time"], offset)
    return when is None or when < since


def grade_suite(
    saved: dict | None, installed: str | None, sha: str, finishes: bool, early: bool = False
) -> dict:
    """One saved suite; *finishes* means it must end with counts, as a verify run does, and
    *early* that it was saved before this run."""
    if saved is None:
        return {
            "status": "missing", "successes": None, "failures": None,
            "running": False, "stale": False, "selection": None,
        }  # fmt: skip
    version = saved["addonVersion"]
    stale = early or not isinstance(version, str) or version != installed or not built_from(version, sha)
    if saved["running"] or (finishes and saved["successes"] is None):
        status = "partial"
    elif stale:
        status = "stale"
    elif (saved["failures"] or 0) > 0:
        status = "fail"
    else:
        status = "pass"
    return {
        "status": status,
        "successes": saved["successes"],
        "failures": saved["failures"],
        "running": saved["running"],
        "stale": stale,
        "selection": saved["selection"],
    }


def _picked(selection: dict | None, tags: list[str]) -> bool:
    """False only when the saved run left steps out and its tags match none of *tags*."""
    if not selection or not selection["notRun"] or not selection["tags"] or not tags:
        return True
    return bool({str(t).lower() for t in selection["tags"]} & {t.lower() for t in tags})


def grade_scenario(scenario: dict, saved: dict | None, suite: dict | None) -> dict:
    """The status of one scenario; only a scripted one is graded."""
    if scenario["kind"] != "scripted":
        return {"id": scenario["id"], "status": "manual", "cases": []}
    # Another build's cases say nothing about this one.
    current = saved if saved is not None and not suite["stale"] else None
    found = {c["name"]: c for c in current["cases"]} if current else {}
    cases, statuses = [], []
    for name in scenario["cases"]:
        case = found.get(name)
        if case is None:
            status = "missing" if _picked(current and current["selection"], scenario.get("tags") or []) else "not-run"
            case = {}
        elif case["skip"]:
            status = "skipped"
        else:
            status = "pass" if case["ok"] is True else "fail"
        statuses.append(status)
        cases.append({"name": name, "ok": case.get("ok"), "detail": case.get("skip") or case.get("detail")})
    status = min(statuses, key=CASE_RANK.index)
    return {"id": scenario["id"], "suite": scenario["suite"], "status": status, "cases": cases}


def grade_flavor(
    dev: Device, flavor: dict, plan: dict, sha: str, since: float | None, path: str
) -> dict:
    name = flavor["name"]
    row = {
        "flavor": name, "installed": dev.installed(flavor), "installedVersion": None, "fresh": False,
        "suites": {}, "scenarios": [], "bugs": None, "ok": False, "reasons": [],
    }  # fmt: skip
    if not row["installed"]:
        row["reasons"].append("flavor not installed on the device")
        return row
    reasons = row["reasons"]
    version = dev.installed_version(flavor)
    row["installedVersion"] = version
    row["fresh"] = version is not None and built_from(version, sha)
    if version is None:
        reasons.append("addon not installed")
    elif not row["fresh"]:
        reasons.append(f"installed {version} is not a build of {sha[:7]}")

    scenarios = [s for s in plan["scenarios"] if name in s["flavors"]]
    required = any(f["name"] == name and f["required"] for f in plan["flavors"])
    if required and not scenarios:
        reasons.append("required, but the plan lists no scenario for it")
    main = [plan["suite"]] if plan["command"] else []
    graded = [s["suite"] for s in scenarios if s["kind"] == "scripted"]
    names = dict.fromkeys([*main, *graded, *(plan["alsoRead"] if plan["command"] else [])])
    saved = collect_results(dev, flavor, path)
    if saved is None and names:
        reasons.append("no saved variables (reload the game first)")
    offset = dev.t.utc_offset() if since is not None else timedelta()
    for suite_name in names:
        entry = (saved or {}).get(suite_name)
        early = entry is not None and since is not None and saved_before(entry, since, offset)
        suite = grade_suite(entry, version, sha, suite_name in main or suite_name in graded, early)
        row["suites"][suite_name] = suite
        if suite["status"] != "pass":
            when = " (not saved since --since)" if early else ""
            reasons.append(f"suite {suite_name}: {suite['status']}{when}")
        if suite["stale"]:
            row["fresh"] = False

    for scenario in scenarios:
        suite_name = scenario.get("suite")
        result = grade_scenario(scenario, (saved or {}).get(suite_name), row["suites"].get(suite_name))
        row["scenarios"].append(result)
        # A flavor the plan does not require may lack what a case needs.
        accepted = ("pass", "manual") if required else ("pass", "manual", "skipped")
        if result["status"] not in accepted:
            reasons.append(f"scenario {result['id']}: {result['status']}")

    bugs = collect_bugs(dev, flavor, dev.addons, since)
    if bugs is None:
        reasons.append("no BugGrabber saved variables, so addon errors were not checked")
    else:
        row["bugs"] = len(bugs["matching"])
        if row["bugs"]:
            reasons.append(f"{row['bugs']} error(s) naming the addon")
    row["ok"] = not reasons
    return row


def load_plan(path: Path) -> dict:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        C.die(f"cannot read the plan from {path}: {exc}", C.USAGE)
    # Rows are matched by canonical flavor name, so a folder name would grade nothing.
    errors = verify.check_plan(plan, [f["name"] for f in C.FLAVORS])
    if errors:
        C.die(f"invalid verification plan in {path}: {'; '.join(errors)}", C.USAGE)
    return plan


def cmd_check(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan)
    sha = args.expect_sha or plan["sha"]
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
        C.die(f"--expect-sha needs 7 to 40 hex characters (got {sha!r})", C.USAGE)
    since = parse_since(args.since)
    if args.flavors:
        flavors = resolve_flavors(args.flavors)
    else:
        flavors = [flavor_entry(f["name"]) for f in plan["flavors"] if f["required"]]
    dev = device_for(args)
    rows = [grade_flavor(dev, flavor, plan, sha, since, args.path) for flavor in flavors]
    # Nothing graded is a pass only when the plan has nothing to check.
    ok = all(r["ok"] for r in rows) and bool(rows or not plan["scenarios"])

    def _text(o: dict) -> None:
        for r in o["flavors"]:
            bugs = "n/a" if r["bugs"] is None else str(r["bugs"])
            print(
                f"{r['flavor']:16} {'ok' if r['ok'] else 'NOT OK':6} "
                f"{_version_label(r['installedVersion'])} | errors naming the addon: {bugs}"
            )
            for s in r["scenarios"]:
                print(f"  {s['id']}: {s['status']}")
                for c in s["cases"]:
                    if s["status"] != "pass" and c["ok"] is not True:
                        print(f"     {c['name']}: {c['detail'] or 'no result'}")
            for reason in r["reasons"]:
                print(f"  - {reason}")
        if not o["flavors"]:
            print("no flavor to grade: the plan requires none")
        print("plan satisfied" if o["ok"] else "needs attention")

    # `verify.py record` ties the grade to a PR, a commit and a start time by these.
    graded_for = {"pr": plan["pr"], "sha": sha.lower(), "since": args.since}
    C.emit({**graded_for, "flavors": rows, "ok": ok}, args.json, _text)
    return C.OK if ok else C.FAIL


def cmd_companions(args: argparse.Namespace) -> int:
    dev = device_for(args)
    source = flavor_entry(args.source)
    names = tuple(args.names.split(",")) if args.names else COMPANIONS
    for name in names:
        if not dev.t.isdir(f"{dev.addons_dir(source)}/{name}"):
            C.die(f"{name} is not installed in {source['name']}", C.FAIL)
    results = []
    for flavor in resolve_flavors(args.to):
        if flavor["name"] == source["name"] or not dev.installed(flavor):
            results.append({"flavor": flavor["name"], "status": "skipped"})
            continue
        for name in names:
            dst = f"{dev.addons_dir(flavor)}/{name}"
            dev.t.remove(dst)
            dev.t.copy(f"{dev.addons_dir(source)}/{name}", dst)
        results.append({"flavor": flavor["name"], "status": "copied", "names": list(names)})

    def _text(o: dict) -> None:
        for r in o["results"]:
            print(f"{r['flavor']:16} {r['status']}")

    C.emit({"source": source["name"], "results": results}, args.json, _text)
    return C.OK


def flatten(tree: Any, prefix: str = "") -> dict[str, Any]:
    """Map every leaf of nested dicts to its dotted path."""
    out: dict[str, Any] = {}
    if isinstance(tree, dict) and tree:
        for key in sorted(tree, key=lambda k: (not isinstance(k, (int, float)), str(k))):
            out.update(flatten(tree[key], f"{prefix}.{key}" if prefix else str(key)))
    else:
        out[prefix] = tree
    return out


def _short(value: Any) -> str:
    text = "<missing>" if value is None else repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def cmd_diff_config(args: argparse.Namespace) -> int:
    dev = device_for(args)
    left, right = flavor_entry(args.source), flavor_entry(args.to)
    sides = []
    for flavor in (left, right):
        sv = dev.load_sv(flavor)
        if sv is None or dev.db_var not in sv:
            C.die(f"no saved variables for {dev.addon} on {flavor['name']}", C.FAIL)
        sides.append(sv[dev.db_var])
    keys = [k.strip() for k in (args.keys or "global").split(",") if k.strip()]
    skip = [k.strip() for k in args.skip.split(",") if k.strip()]
    rows = []
    for key in keys:
        a, b = flatten(dig(sides[0], key), key), flatten(dig(sides[1], key), key)
        for path in sorted(set(a) | set(b)):
            if any(path == s or path.startswith(s + ".") for s in skip):
                continue
            if a.get(path) != b.get(path):
                rows.append({"path": path, "from": a.get(path), "to": b.get(path)})
    shown = rows[: args.limit]
    obj = {"from": left["name"], "to": right["name"], "total": len(rows), "differences": shown}

    def _text(o: dict) -> None:
        print(f"{o['from']} -> {o['to']}: {o['total']} difference(s)")
        for r in o["differences"]:
            print(f"  {r['path']}  from={_short(r['from'])}  to={_short(r['to'])}")
        if o["total"] > len(o["differences"]):
            print(f"  ... {o['total'] - len(o['differences'])} more (raise --limit)")

    C.emit(obj, args.json, _text)
    return C.OK


def cmd_sync_config(args: argparse.Namespace) -> int:
    dev = device_for(args)
    source = flavor_entry(args.source)
    src_sv = dev.load_sv(source)
    if src_sv is None or dev.db_var not in src_sv:
        C.die(f"no saved variables for {dev.addon} on {source['name']}", C.FAIL)
    keys = [k.strip() for k in args.keys.split(",") if k.strip()]
    seed_keys = [k.strip() for k in (args.seed_keys or "").split(",") if k.strip()]
    if not keys:
        C.die("--keys is required (comma-separated dotted paths, e.g. global.frames,global.misc)", C.USAGE)
    lines = dev.t.processes()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    results = []
    for flavor in resolve_flavors(args.to):
        if flavor["name"] == source["name"]:
            continue
        if not dev.installed(flavor):
            results.append({"flavor": flavor["name"], "status": "skipped: not installed"})
            continue
        if dev.running(flavor, lines) and not args.force:
            results.append({"flavor": flavor["name"], "status": "skipped: client running (close it, or --force)"})
            continue
        target = dev.load_sv(flavor) or {}
        db = target.setdefault(dev.db_var, {})
        copied, missing = [], []
        for key in keys:
            value = dig(src_sv[dev.db_var], key)
            if value is None:
                missing.append(key)
                continue
            put(db, key, copy.deepcopy(value))
            copied.append(key)
        for key in seed_keys:
            value = dig(src_sv[dev.db_var], key)
            if value is not None and dig(db, key) is None:
                put(db, key, copy.deepcopy(value))
                copied.append(key + " (seeded)")
        entry = {"flavor": flavor["name"], "copied": copied, "missing": missing}
        if args.dry_run:
            entry["status"] = "dry run"
            results.append(entry)
            continue
        path = dev.sv_path(flavor)
        if dev.t.read(path) is not None:
            backup = f"{path}.pre-config-copy-{stamp}"
            dev.t.copy(path, backup)
            entry["backup"] = backup
        text = luatable.dumps(target)
        luatable.loads(text)  # must parse back before it is written
        dev.t.write(path, text.encode("utf-8"))
        entry["status"] = "written"
        results.append(entry)

    def _text(o: dict) -> None:
        for r in o["results"]:
            line = f"{r['flavor']:16} {r['status']}"
            if r.get("copied"):
                line += f"  copied: {', '.join(r['copied'])}"
            if r.get("missing"):
                line += f"  missing in source: {', '.join(r['missing'])}"
            print(line)
            if r.get("backup"):
                print(f"                 backup: {r['backup']}")

    C.emit({"source": source["name"], "results": results}, args.json, _text)
    return C.OK


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy to a device and read back in-game test results.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add(name: str, fn, help_: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_)
        p.add_argument("--json", action="store_true", help="emit one JSON object")
        p.set_defaults(fn=fn)
        return p

    add("flavors", cmd_flavors, "list flavors and their game folders")
    p = add("status", cmd_status, "installs, addon versions, running clients, companion addons")
    p.add_argument("--flavors")
    p = add("deploy", cmd_deploy, "build and sync every addon into each installed flavor")
    p.add_argument("--flavors")
    p.add_argument("--no-build", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p = add("results", cmd_results, "read the saved in-game test results for one flavor")
    p.add_argument("--flavor", required=True)
    p.add_argument("--path", default=RESULTS_PATH)
    p.add_argument("--quiet", action="store_true", help="omit notes")
    p = add("bugs", cmd_bugs, "BugGrabber errors for one flavor, filtered to the addon")
    p.add_argument("--flavor", required=True)
    p.add_argument("--match", help="text to look for (default: the addon name)")
    p.add_argument("--since", help="only errors at or after this ISO time (UTC when no zone)")
    p = add("log", cmd_log, "entries of the addon's own saved log for one flavor")
    p.add_argument("--flavor", required=True)
    p.add_argument("--path", help="dotted path of the log table under the DB (default: DECK_LOG_PATH)")
    p.add_argument("--match", help="only entries whose key=value text contains this (case-sensitive)")
    p.add_argument(
        "--since",
        help="only entries at or after this ISO time (UTC when no zone, although saved date strings "
        "are device local time: add the offset, e.g. -07:00)",
    )
    p.add_argument("--time-field", default="timestamp", help="entry key holding its time (default: timestamp)")
    p.add_argument("--limit", type=int, default=80, help="newest entries shown (default: 80, 0 for all)")
    p = add("matrix", cmd_matrix, "one line per installed flavor: suites and errors")
    p.add_argument("--flavors")
    p.add_argument("--since", help="only count errors at or after this ISO time (UTC when no zone)")
    p.add_argument("--path", default=RESULTS_PATH)
    p = add("check", cmd_check, "grade each flavor's saved results against a verification plan")
    p.add_argument("--plan", type=Path, required=True, help="plan JSON, as verify.py extract prints it")
    p.add_argument("--flavors", help="default: the flavors the plan requires")
    p.add_argument("--expect-sha", help="commit the build must come from (default: the plan's sha)")
    p.add_argument(
        "--since", help="only suites and errors saved at or after this ISO time (UTC when no zone)"
    )
    p.add_argument("--path", default=RESULTS_PATH)
    p = add("companions", cmd_companions, "copy BugGrabber/BugSack from one flavor into others")
    p.add_argument("--from", dest="source", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--names", help="comma-separated addon folders (default: !BugGrabber,BugSack)")
    p = add("diff-config", cmd_diff_config, "list the saved-variable values that differ between two flavors")
    p.add_argument("--from", dest="source", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--keys", help="comma-separated dotted paths to compare (default: global)")
    p.add_argument("--skip", default="global.testResults", help="paths to leave out (default: global.testResults)")
    p.add_argument("--limit", type=int, default=80)
    p = add("sync-config", cmd_sync_config, "copy saved-variable keys from one flavor into others")
    p.add_argument("--from", dest="source", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--keys", required=True, help="comma-separated dotted paths under the DB")
    p.add_argument("--seed-keys", help="dotted paths copied only when the target lacks them")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true", help="write even if the client looks running")

    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
