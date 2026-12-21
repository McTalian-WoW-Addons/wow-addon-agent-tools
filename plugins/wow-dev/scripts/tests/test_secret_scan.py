"""Tests for secret_scan.py: a fixture listing and a fake runner; no network."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from _helpers import FIXTURES
import _gh
import secret_scan

LISTING = (FIXTURES / "secret_scan" / "org_repos.json").read_text(encoding="utf-8")


class Runner:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
        self.calls.append(argv)
        reply = self.replies.pop(0)
        if isinstance(reply, tuple):
            return subprocess.CompletedProcess(argv, reply[0], "", reply[1])
        return subprocess.CompletedProcess(argv, 0, reply, "")


def run(*args: str, runner: Runner) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(_gh, "RUNNER", runner), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = secret_scan.main(list(args))
    return code, out.getvalue(), err.getvalue()


class ReportTests(unittest.TestCase):
    def result(self) -> dict:
        with mock.patch.object(_gh, "RUNNER", Runner(LISTING)):
            return secret_scan.report("O", _gh.org_security("O"))

    def test_states_per_repository_sorted(self):
        rows = {r["repo"]: r for r in self.result()["repos"]}
        self.assertEqual([r["repo"] for r in self.result()["repos"]], ["O/alpha", "O/Beta", "O/delta", "O/eps", "O/gamma"])
        self.assertEqual((rows["O/alpha"]["secretScanning"], rows["O/alpha"]["pushProtection"]), ("enabled", "enabled"))
        self.assertEqual(rows["O/Beta"]["pushProtection"], "disabled")
        self.assertEqual((rows["O/gamma"]["secretScanning"], rows["O/gamma"]["pushProtection"]), ("unknown", "unknown"))
        self.assertEqual(rows["O/eps"]["pushProtection"], "unknown")

    def test_off_and_unknown_skip_archived(self):
        result = self.result()
        self.assertEqual(result["off"], ["O/Beta"])
        self.assertEqual(result["unknown"], ["O/eps", "O/gamma"])
        self.assertFalse(result["ok"])

    def test_all_enabled_is_ok(self):
        raw = [{"repo": "O/a", "isArchived": False, "private": False,
                "security": {"secret_scanning": {"status": "enabled"},
                             "secret_scanning_push_protection": {"status": "enabled"}}}]  # fmt: skip
        self.assertTrue(secret_scan.report("O", raw)["ok"])


class MainTests(unittest.TestCase):
    def test_one_get_call_and_json_output(self):
        runner = Runner(LISTING)
        code, out, _ = run("--org", "O", "--json", runner=runner)
        self.assertEqual(code, 1)
        self.assertEqual(len(runner.calls), 1)
        argv = runner.calls[0]
        self.assertEqual(argv[:2], ["gh", "api"])
        self.assertIn("orgs/O/repos?type=all&per_page=100", argv)
        self.assertNotIn("--method", argv)
        self.assertNotIn("-X", argv)
        self.assertEqual(json.loads(out)["off"], ["O/Beta"])

    def test_default_org(self):
        runner = Runner(LISTING)
        code, out, _ = run(runner=runner)
        self.assertEqual(code, 1)
        self.assertIn(f"orgs/{secret_scan.DEFAULT_ORG}/repos", " ".join(runner.calls[0]))
        self.assertIn("off: O/Beta", out)

    def test_text_output_lists_repos(self):
        _, out, _ = run("--org", "O", runner=Runner(LISTING))
        self.assertIn("O/Beta: enabled / disabled", out)
        self.assertIn("O/delta: disabled / disabled (archived)", out)

    def test_rate_limit_stops_without_retry(self):
        runner = Runner((1, "API rate limit exceeded (HTTP 403)"), json.dumps({"resources": {"core": {"reset": 1800000600}}}))
        code, out, err = run("--org", "O", runner=runner)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("rate limit", err)
        self.assertEqual(len(runner.calls), 2)  # the listing and the uncounted quota read; no retry
        self.assertEqual(runner.calls[1], ["gh", "api", "rate_limit"])

    def test_other_gh_failure_is_exit_1(self):
        code, _, err = run(runner=Runner((1, "HTTP 404")))
        self.assertEqual(code, 1)
        self.assertIn("404", err)

    def test_unreadable_replies_are_errors_not_green(self):
        for name, reply in (
            ("empty", ""),
            ("empty list", "[]"),
            ("error dict", '{"message": "Not Found"}'),
            ("row without full_name", '[{"archived": false}]'),
            ("row not an object", "[1]"),
        ):
            with self.subTest(name):
                code, out, err = run("--org", "O", "--json", runner=Runner(reply))
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.strip())

    def test_bad_flag_is_usage(self):
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
            secret_scan.main(["--nope"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
