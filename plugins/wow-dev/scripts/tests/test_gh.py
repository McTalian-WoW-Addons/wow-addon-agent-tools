"""Tests for _gh.py: argv construction and parsing, with a fake runner."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401 - puts scripts/ on sys.path
import _gh

REPO_PATH = "repos/{owner}/{repo}"


class FakeRunner:
    """Replays queued replies (str stdout, or (code, stderr)) and records argv."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[list[str]] = []
        self.bodies: list[str] = []

    def __call__(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
        self.calls.append(argv)
        for arg in argv:
            if arg.startswith("body=@"):
                self.bodies.append(Path(arg[len("body=@") :]).read_text(encoding="utf-8"))
        reply = self.replies.pop(0) if self.replies else ""
        if isinstance(reply, tuple):
            return subprocess.CompletedProcess(argv, reply[0], "", reply[1])
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        return subprocess.CompletedProcess(argv, 0, reply, "")


def raw_comment(cid: int, login: str = "me", body: str = "hi") -> dict:
    return {
        "id": cid,
        "user": {"login": login},
        "body": body,
        "html_url": f"https://example.test/c/{cid}",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }


def raw_pr(files: list[dict]) -> dict:
    return {
        "number": 7,
        "title": "feat: x",
        "body": "b",
        "author": {"login": "alice"},
        "isDraft": True,
        "headRefOid": "a" * 40,
        "headRefName": "feature",
        "baseRefName": "main",
        "url": "https://example.test/pr/7",
        "labels": [{"name": "one"}],
        "files": files,
        "mergeable": "CONFLICTING",
        "mergeStateStatus": "DIRTY",
        "state": "OPEN",
    }


class GhTestCase(unittest.TestCase):
    def fake(self, *replies) -> FakeRunner:
        runner = FakeRunner(*replies)
        patcher = mock.patch.object(_gh, "RUNNER", runner)
        patcher.start()
        self.addCleanup(patcher.stop)
        return runner


class ReadTests(GhTestCase):
    def test_whoami(self):
        runner = self.fake("alice\n")
        self.assertEqual(_gh.whoami(), "alice")
        self.assertEqual(runner.calls, [["gh", "api", "user", "--jq", ".login"]])

    def test_pr(self):
        runner = self.fake(raw_pr([{"path": "a", "changeType": "DELETED"}]))
        result = _gh.pr(7)
        self.assertEqual(
            runner.calls,
            [[
                "gh", "pr", "view", "7", "--json",
                "number,title,body,author,isDraft,headRefOid,headRefName,baseRefName,url,labels,files,mergeable,mergeStateStatus,state,isCrossRepository",
            ]],
        )  # fmt: skip
        self.assertEqual(
            list(result),
            ["number", "title", "body", "author", "isDraft", "isFork", "headSha", "headRef",
             "baseRef", "url", "labels", "files", "mergeable", "mergeStateStatus", "state"],
        )  # fmt: skip
        self.assertEqual(
            (result["mergeable"], result["mergeStateStatus"]), ("CONFLICTING", "DIRTY")
        )
        self.assertEqual(result["author"], "alice")
        self.assertEqual(result["labels"], ["one"])
        self.assertEqual(result["files"], [{"path": "a", "status": "removed"}])

    def test_pr_is_a_fork_unless_github_says_otherwise(self):
        for extra, expected in (({"isCrossRepository": False}, False), ({"isCrossRepository": True}, True), ({}, True)):
            with self.subTest(extra=extra):
                self.fake(raw_pr([]) | extra)
                self.assertIs(_gh.pr(7)["isFork"], expected)

    def test_pr_with_repo(self):
        runner = self.fake(raw_pr([]))
        _gh.pr(7, repo="O/R")
        self.assertEqual(runner.calls[0][-2:], ["--repo", "O/R"])

    def test_pr_past_the_view_file_cap_pages_the_files_endpoint(self):
        capped = [{"path": f"f{i}", "changeType": "ADDED"} for i in range(100)]
        page = [{"filename": "f0", "status": "added"}]
        rest = [{"filename": "f100", "status": "renamed"}]
        runner = self.fake(raw_pr(capped), json.dumps(page) + json.dumps(rest))
        result = _gh.pr(7)
        self.assertEqual(runner.calls[1], ["gh", "api", "--paginate", f"{REPO_PATH}/pulls/7/files"])
        self.assertEqual(
            result["files"],
            [{"path": "f0", "status": "added"}, {"path": "f100", "status": "renamed"}],
        )

    def test_issue_comments_across_pages(self):
        pages = json.dumps([raw_comment(1)]) + "\n" + json.dumps([raw_comment(2, "bob")])
        runner = self.fake(pages)
        result = _gh.issue_comments(7)
        self.assertEqual(
            runner.calls, [["gh", "api", "--paginate", f"{REPO_PATH}/issues/7/comments"]]
        )
        self.assertEqual([c["id"] for c in result], [1, 2])
        self.assertEqual(
            result[1],
            {
                "id": 2,
                "login": "bob",
                "body": "hi",
                "url": "https://example.test/c/2",
                "createdAt": "2026-01-01T00:00:00Z",
                "updatedAt": "2026-01-02T00:00:00Z",
            },
        )

    def test_explicit_repo_replaces_placeholders(self):
        runner = self.fake([])
        _gh.issue_comments(7, repo="O/R")
        self.assertEqual(runner.calls[0][-1], "repos/O/R/issues/7/comments")

    def test_statuses(self):
        runner = self.fake(
            {"statuses": [{"context": "c", "state": "success", "description": "d", "id": 1}]}
        )
        self.assertEqual(
            _gh.statuses("abc"),
            [{"context": "c", "state": "success", "description": "d", "targetUrl": None}]
        )
        self.assertEqual(
            runner.calls, [["gh", "api", "--paginate", f"{REPO_PATH}/commits/abc/status"]]
        )

    def test_check_runs(self):
        run = {"name": "n", "status": "completed", "conclusion": "failure"}
        raw = run | {"id": 3, "app": {"slug": "ci"}, "check_suite": {"id": 9}}
        runner = self.fake({"check_runs": [raw]})
        self.assertEqual(_gh.check_runs("abc"), [run | {"id": 3, "app": "ci", "suite": 9}])
        self.assertEqual(
            runner.calls, [["gh", "api", "--paginate", f"{REPO_PATH}/commits/abc/check-runs"]]
        )

    def test_failed_steps(self):
        steps = [("a", "success"), ("b", "skipped"), ("c", "failure"), ("d", None)]
        runner = self.fake({"steps": [{"name": n, "conclusion": c} for n, c in steps]})
        self.assertEqual(_gh.failed_steps(5), ["c", "d"])
        self.assertEqual(runner.calls, [["gh", "api", f"{REPO_PATH}/actions/jobs/5"]])

    def test_required_checks(self):
        rules = [
            {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "b"}, {"context": "a"}]}},
            {"type": "deletion"},
        ]
        runner = self.fake(rules, {"contexts": ["c"], "checks": [{"context": "a"}, {"context": "d"}]})
        self.assertEqual(_gh.required_checks("release/1"), ["a", "b", "c", "d"])
        self.assertEqual(
            runner.calls,
            [
                ["gh", "api", f"{REPO_PATH}/rules/branches/release%2F1"],
                ["gh", "api", f"{REPO_PATH}/branches/release%2F1/protection/required_status_checks"],
            ],
        )

    def test_required_checks_without_classic_protection(self):
        self.fake([], (1, "HTTP 404: Branch not protected"))
        self.assertEqual(_gh.required_checks("main"), [])

    def test_required_checks_when_protection_is_forbidden(self):
        self.fake(
            [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "a"}]}}],
            (1, "HTTP 403: Resource not accessible by personal access token"),
        )
        self.assertEqual(_gh.required_checks("main"), ["a"])

    def test_run_jobs_and_rerun_failed(self):
        runner = self.fake({"jobs": [{"id": 1, "conclusion": "failure"}, {"id": 2, "conclusion": None}]}, "")
        self.assertEqual(_gh.run_jobs(8), [{"id": 1, "conclusion": "failure"}, {"id": 2, "conclusion": None}])
        _gh.rerun_failed(8)
        self.assertEqual(
            runner.calls,
            [["gh", "api", "--paginate", f"{REPO_PATH}/actions/runs/8/jobs?per_page=100"], ["gh", "run", "rerun", "8", "--failed"]],
        )

    def test_job_run_id_failed_log_and_rerun_job(self):
        runner = self.fake({"run_id": 8}, "log text", "")
        self.assertEqual(_gh.job_run_id(5), 8)
        self.assertEqual(_gh.failed_log(8, 5), "log text")
        _gh.rerun_job(5)
        self.assertEqual(
            runner.calls[1:],
            [["gh", "run", "view", "8", "--job", "5", "--log-failed"], ["gh", "run", "rerun", "--job", "5"]],
        )

    def test_suite_workflows(self):
        runner = self.fake({"workflow_runs": [{"check_suite_id": 9, "workflow_id": 4}]})
        self.assertEqual(_gh.suite_workflows("abc"), {9: 4})
        self.assertEqual(
            runner.calls, [["gh", "api", "--paginate", f"{REPO_PATH}/actions/runs?head_sha=abc&per_page=100"]]
        )


class WriteTests(GhTestCase):
    def assert_comment_write(self, runner, method, path):
        argv = runner.calls[0]
        self.assertEqual(argv[:6], ["gh", "api", "-X", method, path, "-F"])
        self.assertTrue(argv[6].startswith("body=@"))
        self.assertEqual(runner.bodies, ["@literal\nbody"])
        self.assertFalse(Path(argv[6][len("body=@") :]).exists())

    def test_create_comment(self):
        runner = self.fake(raw_comment(5))
        self.assertEqual(_gh.create_comment(7, "@literal\nbody")["id"], 5)
        self.assert_comment_write(runner, "POST", f"{REPO_PATH}/issues/7/comments")

    def test_an_owner_command_is_never_posted(self):
        runner = self.fake(raw_comment(5))
        for body in ("/address now", "\n/dismiss F1 ok"):
            with self.assertRaises(_gh.GhError):
                _gh.create_comment(7, body)
            with self.assertRaises(_gh.GhError):
                _gh.update_comment(5, body)
        self.assertEqual(runner.bodies, [])

    def test_update_comment(self):
        runner = self.fake(raw_comment(5))
        self.assertEqual(_gh.update_comment(5, "@literal\nbody")["id"], 5)
        self.assert_comment_write(runner, "PATCH", f"{REPO_PATH}/issues/comments/5")

    def test_delete_comment(self):
        runner = self.fake("")
        self.assertIsNone(_gh.delete_comment(5))
        self.assertEqual(
            runner.calls, [["gh", "api", "-X", "DELETE", f"{REPO_PATH}/issues/comments/5"]]
        )

    def test_ensure_label_creates(self):
        runner = self.fake((1, "gh: Not Found (HTTP 404)"), "")
        self.assertTrue(_gh.ensure_label("wow-dev:x", "fbca04", "desc"))
        self.assertEqual(
            runner.calls,
            [
                ["gh", "api", f"{REPO_PATH}/labels/wow-dev%3Ax"],
                ["gh", "label", "create", "wow-dev:x", "--color", "fbca04",
                 "--description", "desc", "--force"],
            ],
        )  # fmt: skip

    def test_ensure_label_existing(self):
        self.fake("{}", "")
        self.assertFalse(_gh.ensure_label("x", "fbca04", "desc"))

    def test_ensure_label_lookup_error_is_raised(self):
        runner = self.fake((1, "gh: Forbidden (HTTP 403)"))
        with self.assertRaises(_gh.GhError):
            _gh.ensure_label("x", "fbca04", "desc")
        self.assertEqual(len(runner.calls), 1)

    def test_add_labels(self):
        runner = self.fake("")
        _gh.add_labels(7, ["a", "b"])
        self.assertEqual(runner.calls, [["gh", "pr", "edit", "7", "--add-label", "a,b"]])

    def test_add_no_labels_calls_nothing(self):
        runner = self.fake()
        _gh.add_labels(7, [])
        self.assertEqual(runner.calls, [])

    def test_remove_label(self):
        runner = self.fake("")
        _gh.remove_label(7, "a", repo="O/R")
        self.assertEqual(
            runner.calls, [["gh", "pr", "edit", "7", "--remove-label", "a", "--repo", "O/R"]]
        )

    def test_set_status(self):
        runner = self.fake("{}", "{}")
        _gh.set_status("abc", "ctx", "success", "d")
        _gh.set_status("abc", "ctx", "success", "d", target_url="https://example.test")
        base = [
            "gh", "api", "-X", "POST", f"{REPO_PATH}/statuses/abc",
            "-f", "state=success", "-f", "context=ctx", "-f", "description=d",
        ]  # fmt: skip
        self.assertEqual(runner.calls, [base, base + ["-f", "target_url=https://example.test"]])

    def test_mark_ready(self):
        runner = self.fake("")
        _gh.mark_ready(7)
        self.assertEqual(runner.calls, [["gh", "pr", "ready", "7"]])


RATE = {"resources": {"graphql": {"limit": 5000, "remaining": 0, "reset": 1800000000},
                      "core": {"limit": 5000, "remaining": 0, "reset": 1800000600}}}


class RateLimitTests(GhTestCase):
    def raises(self, stderr, call):
        with self.assertRaises(_gh.RateLimitError) as ctx:
            call()
        self.assertIsInstance(ctx.exception, _gh.GhError)
        return ctx.exception

    def test_graphql_primary_carries_the_graphql_reset(self):
        runner = self.fake((1, "GraphQL: API rate limit already exceeded for user ID 1. (HTTP 200)"), RATE)
        exc = self.raises("", lambda: _gh.mark_ready(7))
        self.assertEqual((exc.kind, exc.reset, exc.reset_at), ("graphql", 1800000000, "2027-01-15T08:00:00Z"))
        self.assertIn("2027-01-15T08:00:00Z", str(exc))
        self.assertEqual(runner.calls[1], ["gh", "api", "rate_limit"])

    def test_rest_primary_carries_the_core_reset(self):
        self.fake((1, "gh: API rate limit exceeded for user ID 1. (HTTP 403)"), RATE)
        exc = self.raises("", lambda: _gh.whoami())
        self.assertEqual((exc.kind, exc.reset), ("rest", 1800000600))

    def test_secondary_is_a_403_with_no_reset_and_no_lookup(self):
        runner = self.fake((1, "gh: You have exceeded a secondary rate limit. (HTTP 403)"))
        exc = self.raises("", lambda: _gh.whoami())
        self.assertEqual((exc.kind, exc.reset, exc.reset_at), ("secondary", None, None))
        self.assertIn("wait a few minutes", str(exc))
        self.assertEqual(len(runner.calls), 1)

    def test_429_without_retry_after_has_no_reset(self):
        self.fake((1, "gh: Too Many Requests (HTTP 429)"))
        exc = self.raises("", lambda: _gh.whoami())
        self.assertEqual((exc.kind, exc.reset), ("secondary", None))

    def test_429_with_retry_after_carries_the_reset(self):
        self.fake((1, "gh: Too Many Requests (HTTP 429)\nRetry-After: 60"))
        with mock.patch.object(_gh.time, "time", return_value=1800000000):
            exc = self.raises("", lambda: _gh.whoami())
        self.assertEqual((exc.kind, exc.reset, exc.reset_at), ("secondary", 1800000060, "2027-01-15T08:01:00Z"))

    def test_a_malformed_retry_after_gives_no_reset(self):
        for value in ("-5", "99999999999999999999999999", "Wed, 21 Oct 2026 07:28:00 GMT", "", "1e3", "٣"):
            with self.subTest(value=value):
                self.fake((1, f"gh: Too Many Requests (HTTP 429)\nRetry-After: {value}"))
                exc = self.raises("", lambda: _gh.whoami())
                self.assertEqual((exc.kind, exc.reset), ("secondary", None))

    def test_a_failed_reset_lookup_still_raises_without_a_reset(self):
        self.fake((1, "gh: API rate limit exceeded (HTTP 403)"), (1, "boom"))
        self.assertIsNone(self.raises("", lambda: _gh.whoami()).reset)

    def test_other_failures_stay_plain(self):
        self.fake((1, "gh: Forbidden (HTTP 403)"))
        with self.assertRaises(_gh.GhError) as ctx:
            _gh.whoami()
        self.assertNotIsInstance(ctx.exception, _gh.RateLimitError)

    def test_rate_limit_reads_resources(self):
        self.fake(RATE)
        self.assertEqual(_gh.rate_limit()["graphql"]["remaining"], 0)


class ErrorTests(GhTestCase):
    def test_non_zero_exit_raises_with_stderr(self):
        self.fake((4, "boom"))
        with self.assertRaises(_gh.GhError) as ctx:
            _gh.mark_ready(7)
        self.assertEqual(ctx.exception.returncode, 4)
        self.assertEqual(ctx.exception.stderr, "boom")
        self.assertEqual(ctx.exception.argv, ["gh", "pr", "ready", "7"])
        self.assertIn("boom", str(ctx.exception))

    def test_invalid_json_raises(self):
        self.fake("not json")
        with self.assertRaises(_gh.GhError):
            _gh.pr(7)

    def test_missing_gh_raises(self):
        with mock.patch.object(_gh, "RUNNER", side_effect=FileNotFoundError("gh")):
            with self.assertRaises(_gh.GhError):
                _gh.whoami()



class RateLimitRuleTextTests(unittest.TestCase):
    RULE = "`rate limit hit` error: stop, report its reset time. Never retry or write via `gh api`."

    def test_the_six_skills_carry_the_same_rule(self):
        skills = Path(__file__).resolve().parents[2] / "skills"
        for name in ("file-issue", "address-comments", "git-workflow", "stack-pr", "review-pr", "flavor-verify"):
            with self.subTest(skill=name):
                lines = (skills / name / "SKILL.md").read_text(encoding="utf-8").splitlines()
                self.assertTrue(
                    any(line.removeprefix("- ").removeprefix("A ") == self.RULE for line in lines),
                    f"{name} lacks the rule word for word",
                )

if __name__ == "__main__":
    unittest.main()
