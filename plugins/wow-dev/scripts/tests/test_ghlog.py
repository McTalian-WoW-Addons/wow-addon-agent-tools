"""Tests for the per-session gh call log: temp cache dir, fake subprocess, no network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _helpers
from _helpers import SCRIPTS_DIR
import _common as C
import _ghlog
import ghlog

TOKEN = "ghp_SECRETTOKEN123"


def done(rc: int = 0, err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], rc, "", err)


class LogCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": self.tmp.name, "CLAUDE_CODE_SESSION_ID": "sess-1"})
        env.start()
        self.addCleanup(env.stop)
        self.dir = self.cache / "wow-dev"
        self.log = self.dir / "gh-log.jsonl"

    def enable(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "gh-log.on").touch()

    def lines(self) -> list[dict]:
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def run_gh(self, argv, rc=0, err=""):
        with mock.patch("subprocess.run", return_value=done(rc, err)):
            return C.run(argv, Path.cwd())


class TestRecord(LogCase):
    def test_marker_absent_writes_nothing(self):
        self.run_gh(["gh", "pr", "view", "1"])
        self.assertFalse(self.dir.exists())

    def test_three_buckets(self):
        self.enable()
        self.run_gh(["gh", "api", "graphql", "-f", "query=x"])
        self.run_gh(["gh", "api", "repos/O/R/pulls"])
        self.run_gh(["gh", "stack", "link"])
        rows = self.lines()
        self.assertEqual([r["bucket"] for r in rows], ["graphql", "rest", "other"])
        self.assertEqual([r["cmd"] for r in rows], ["api", "api", "stack link"])
        self.assertEqual({r["session"] for r in rows}, {"sess-1"})
        self.assertEqual(set(rows[0]), {"ts", "session", "bucket", "cmd", "limited"})

    def test_arguments_never_logged(self):
        self.enable()
        self.run_gh(["gh", "pr", "create", "--title", f"x {TOKEN}", "--body", TOKEN])
        self.run_gh(["gh", "api", "-H", f"Authorization: {TOKEN}", "repos/O/R/issues"])
        self.assertNotIn(TOKEN, self.log.read_text())
        self.assertEqual(self.lines()[0]["cmd"], "pr create")

    def test_repo_and_path_never_logged(self):
        self.enable()
        self.run_gh(["gh", "api", "--paginate", "repos/owner/private-repo/pulls"])
        self.run_gh(["gh", "api", "-X", "POST", "repos/owner/private-repo/statuses/abc"])
        self.run_gh(["gh", "-R", "owner/private-repo", "pr", "view", "1"])
        self.run_gh(["gh", "pr", "view", "1", "--repo", "owner/private-repo"])
        text = self.log.read_text()
        for leaked in ("private-repo", "owner", "pulls", "statuses"):
            self.assertNotIn(leaked, text)
        rows = self.lines()
        self.assertEqual([r["cmd"] for r in rows], ["api", "api", "pr view", "pr view"])
        self.assertEqual([r["bucket"] for r in rows], ["rest", "rest", "graphql", "graphql"])

    def test_global_flags_before_command(self):
        self.assertEqual(_ghlog.bucket(["gh", "-R", "o/r", "issue", "list"]), "graphql")
        self.assertEqual(_ghlog.command(["gh", "--repo", "o/r", "api", "graphql"]), "api")
        self.assertEqual(_ghlog.bucket(["gh", "api", "-X", "POST", "graphql"]), "graphql")
        self.assertEqual(_ghlog.command(["gh"]), "")

    def test_rate_limited_flagged(self):
        self.enable()
        self.run_gh(["gh", "pr", "view", "1"], 1, "GraphQL: API rate limit already exceeded for user ID 1")
        self.run_gh(["gh", "pr", "view", "1"], 1, "not found")
        self.assertEqual([r["limited"] for r in self.lines()], [True, False])

    def test_rate_limit_probe_not_logged(self):
        self.enable()
        self.run_gh(["gh", "api", "rate_limit"])
        self.assertFalse(self.log.exists())

    def test_rate_limit_probe_with_method_not_logged(self):
        self.enable()
        self.run_gh(["gh", "api", "-X", "GET", "rate_limit"])
        self.run_gh(["gh", "-R", "o/r", "api", "--method", "GET", "rate_limit"])
        self.assertFalse(self.log.exists())

    def test_rate_limit_probe_with_jq_not_logged_but_other_api_is(self):
        self.enable()
        self.run_gh(["gh", "api", "rate_limit", "--jq", ".resources.graphql"])
        self.assertFalse(self.log.exists())
        self.run_gh(["gh", "api", "repos/x/y"])
        self.assertEqual([(r["cmd"], r["bucket"]) for r in self.lines()], [("api", "rest")])

    def test_rate_limit_probe_with_leading_slash_or_value_flags_not_logged(self):
        self.enable()
        self.run_gh(["gh", "api", "/rate_limit"])
        self.run_gh(["gh", "api", "--jq", ".rate", "rate_limit"])
        self.run_gh(["gh", "api", "-H", "Accept: x", "-f", "a=b", "/rate_limit"])
        self.assertFalse(self.log.exists())

    def test_rate_limit_word_after_the_endpoint_is_still_logged(self):
        self.enable()
        self.run_gh(["gh", "api", "repos/x/y", "--jq", "rate_limit"])
        self.run_gh(["gh", "api", "repos/x/y", "-f", "q=1", "rate_limit"])
        self.run_gh(["gh", "api", "--jq", "rate_limit", "repos/x/y"])
        self.assertEqual([r["cmd"] for r in self.lines()], ["api"] * 3)

    def test_non_group_command_logs_name_only(self):
        self.enable()
        self.run_gh(["gh", "browse", "src/secret.lua"])
        self.run_gh(["gh", "pr", "view", "1"])
        self.assertEqual([r["cmd"] for r in self.lines()], ["browse", "pr view"])
        self.assertNotIn("secret", self.log.read_text())

    def test_non_gh_not_logged(self):
        self.enable()
        self.run_gh(["git", "status"])
        self.run_gh("gh pr view 1")
        self.assertFalse(self.log.exists())

    def test_unwritable_directory_does_not_break_call(self):
        self.enable()
        self.log.mkdir()  # the log path is a directory: open() fails
        proc = self.run_gh(["gh", "pr", "view", "1"])
        self.assertEqual(proc.returncode, 0)

    def test_marker_check_failure_swallowed(self):
        with mock.patch.object(_ghlog, "marker", side_effect=RuntimeError):
            proc = self.run_gh(["gh", "pr", "view", "1"])
        self.assertEqual(proc.returncode, 0)

    def test_rotation(self):
        self.enable()
        self.log.write_text("x" * (_ghlog.MAX_BYTES + 1))
        self.run_gh(["gh", "pr", "view", "1"])
        self.assertEqual(len(self.lines()), 1)
        self.assertEqual((self.dir / "gh-log.jsonl.1").stat().st_size, _ghlog.MAX_BYTES + 1)

    def test_session_falls_back_to_ppid(self):
        self.enable()
        with mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CODE_SESSION_ID")
            self.run_gh(["gh", "pr", "view", "1"])
        self.assertEqual(self.lines()[0]["session"], f"ppid:{os.getppid()}")

    def test_gh_call_through_gh_module_logged_once(self):
        import _gh

        self.enable()
        with mock.patch("subprocess.run", return_value=done()):
            _gh._call(["gh", "pr", "view", "1"])
        self.assertEqual(len(self.lines()), 1)


class TestHook(LogCase):
    def hook(self, command, tool="Bash", session="hook-sess"):
        payload = {"tool_name": tool, "session_id": session, "cwd": self.tmp.name, "tool_input": {"command": command}}
        env = {"XDG_CACHE_HOME": self.tmp.name}
        return _helpers.run_script("gh_log_hook.py", cwd=self.cache, stdin=json.dumps(payload), env=env)

    def test_off_writes_nothing(self):
        cp = self.hook("gh pr create --title t")
        self.assertEqual(cp.returncode, 0)
        self.assertFalse(self.dir.exists())

    def test_logs_gh_commands_only(self):
        self.enable()
        for cmd in [
            f"gh pr create --draft --title 'x' --body {TOKEN}",
            "cd /tmp && GH_TOKEN=abc gh api repos/O/R/issues",
            "echo hi | gh issue list",
            "gh -R owner/private-repo api repos/owner/private-repo/pulls",
            "echo gh pr view",
            "git push origin main",
            "ls",
        ]:
            self.assertEqual(self.hook(cmd).returncode, 0)
        rows = self.lines()
        self.assertEqual([r["cmd"] for r in rows], ["pr create", "api", "issue list", "api"])
        self.assertNotIn("private-repo", self.log.read_text())
        self.assertEqual({r["session"] for r in rows}, {"hook-sess"})
        self.assertNotIn(TOKEN, self.log.read_text())

    def test_other_tool_and_bad_input_ignored(self):
        self.enable()
        self.assertEqual(self.hook("gh pr view 1", tool="Read").returncode, 0)
        cp = _helpers.run_script("gh_log_hook.py", cwd=self.cache, stdin="not json", env={"XDG_CACHE_HOME": self.tmp.name})
        self.assertEqual(cp.returncode, 0)
        self.assertFalse(self.log.exists())


class TestSummary(LogCase):
    def rows(self):
        def r(ts, s, b, c, lim=False):
            return json.dumps({"ts": ts, "session": s, "bucket": b, "cmd": c, "limited": lim})

        return [
            r("2026-12-22T10:00:00Z", "a", "graphql", "pr view"),
            r("2026-12-22T10:01:00Z", "a", "rest", "api repos"),
            r("2026-12-22T10:02:00Z", "a", "graphql", "pr view", True),
            r("2026-12-22T11:00:00Z", "b", "graphql", "pr create"),
        ]

    def test_groups_by_session(self):
        self.dir.mkdir()
        self.log.write_text("\n".join(self.rows()) + "\nnot json\n")
        out = ghlog.summarize(ghlog.read_lines())
        self.assertEqual(out["total"], 4)
        self.assertEqual(out["sessions"]["a"]["buckets"], {"graphql": 2, "rest": 1})
        self.assertEqual(out["sessions"]["a"]["commands"]["pr view"], 2)
        self.assertEqual(out["sessions"]["a"]["limited"], 1)
        self.assertEqual((out["first"], out["last"]), ("2026-12-22T10:00:00Z", "2026-12-22T11:00:00Z"))

    def test_since_and_session(self):
        rows = [json.loads(x) for x in self.rows()]
        self.assertEqual(list(ghlog.summarize(rows, since="2026-12-22T10:30:00Z")["sessions"]), ["b"])
        self.assertEqual(ghlog.summarize(rows, session="a")["total"], 3)

    def test_reads_rotated_file_and_cli_json(self):
        self.dir.mkdir()
        (self.dir / "gh-log.jsonl.1").write_text(self.rows()[0] + "\n")
        self.log.write_text(self.rows()[3] + "\n")
        cp = _helpers.run_script("ghlog.py", "summary", "--json", cwd=self.cache, env={"XDG_CACHE_HOME": self.tmp.name})
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(json.loads(cp.stdout)["total"], 2)

    def test_since_with_offset_and_naive(self):
        rows = [json.loads(x) for x in self.rows()]
        # 11:30+02:00 is 09:30Z: everything is after it
        self.assertEqual(ghlog.summarize(rows, since="2026-12-22T11:30:00+02:00")["total"], 4)
        # 10:30-01:00 is 11:30Z: only the 11:00Z row is before it, so none remain
        self.assertEqual(ghlog.summarize(rows, since="2026-12-22T10:30:00-01:00")["total"], 0)
        self.assertEqual(ghlog.summarize(rows, since="2026-12-22T10:01:30")["total"], 2)  # naive means UTC
        self.assertEqual(ghlog.summarize(rows, since="2026-12-22T10:01:00Z")["total"], 3)

    def test_bad_since_exits_2(self):
        cp = _helpers.run_script("ghlog.py", "summary", "--since", "yesterday", cwd=self.cache, env={"XDG_CACHE_HOME": self.tmp.name})
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--since", cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)

    def test_invalid_utf8_in_log(self):
        self.dir.mkdir()
        self.log.write_bytes(b"\xff\xfe junk\n" + self.rows()[0].encode() + b"\n")
        cp = _helpers.run_script("ghlog.py", "summary", "--json", cwd=self.cache, env={"XDG_CACHE_HOME": self.tmp.name})
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(json.loads(cp.stdout)["total"], 1)

    def test_empty_log_and_text(self):
        cp = _helpers.run_script("ghlog.py", "summary", cwd=self.cache, env={"XDG_CACHE_HOME": self.tmp.name})
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("0 calls", cp.stdout)

    def test_bad_usage_exits_2(self):
        cp = _helpers.run_script("ghlog.py", "bogus", cwd=self.cache)
        self.assertEqual(cp.returncode, 2)


class TestSuiteIsolation(unittest.TestCase):
    """The suite must never write to a developer's real gh call log."""

    def test_the_log_lives_in_the_suites_temp_cache(self):
        self.assertTrue(os.environ["XDG_CACHE_HOME"].startswith(_helpers._CACHE_TMP.name))
        self.assertTrue(str(_ghlog.log_path()).startswith(_helpers._CACHE_TMP.name))

    def test_children_with_a_replaced_environment_inherit_it(self):
        self.assertIn("XDG_CACHE_HOME", _helpers._ENV_PASSTHROUGH)


if __name__ == "__main__":
    unittest.main()
