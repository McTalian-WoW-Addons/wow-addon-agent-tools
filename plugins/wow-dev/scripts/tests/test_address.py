"""Tests for address.py: made-up PR data, a fake gh, and git in temp repos."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import make_temp_repo, run_script
import _gh
import address

HEAD = "a" * 40
OLD = "b" * 40
FINDINGS = """### Findings
| id | sev | where | problem | fix |
|---|---|---|---|---|
| F1 | ⛔ | `A/x.lua:5` | crash | guard it |
| F2 | ⚠ | `A/x.lua:9` | typo | fix it |
| F3 | ℹ | `A/x.lua:12` | style | maybe |
"""


def report_body(sha: str = HEAD) -> str:
    return (
        "<!-- wow-dev:review-pr -->\n"
        f"<!-- wow-dev:reviewed sha={sha} mode=full since=- -->\n\n{FINDINGS}"
    )


def comment(cid: int, login: str, body: str, minute: int) -> dict:
    at = f"2026-01-01T00:{minute:02d}:00Z"
    return {"id": cid, "user": {"login": login}, "body": body, "html_url": f"u/{cid}",
            "created_at": at, "updated_at": at}  # fmt: skip


def round_comment(cid: int, number: int, minute: int, done: bool = True) -> dict:
    tail = " done=yes" if done else ""
    return comment(cid, "me", f"<!-- wow-dev:address-comments round={number}{tail} -->\nx", minute)


class FakeGh:
    def __init__(self, issue=(), checks=(), **pr):
        self.issue = list(issue)
        self.checks = list(checks)
        self.pr = {
            "number": 7, "title": "feat: x", "isDraft": True, "headRefOid": HEAD,
            "headRefName": "feature", "baseRefName": "main", "url": "u/7", "files": [],
            "state": "OPEN", "isCrossRepository": False, "labels": [{"name": "review:changes"}],
        } | pr  # fmt: skip
        # Comments that arrive just before the next one is posted.
        self.late: list[dict] = []
        self.posts: list[str] = []
        self.patches: list[str] = []
        self.removed: list[str] = []
        self.deleted: list[str] = []
        # Calls that fail: "label", "delete", and "read" once a comment has been posted.
        self.broken: set[str] = set()

    def __call__(self, argv, cwd):
        if argv[:4] == ["gh", "api", "-X", "DELETE"]:
            if "limited" in self.broken:
                return subprocess.CompletedProcess(argv, 1, "", "gh: You have exceeded a secondary rate limit. (HTTP 403)")
            if "delete" in self.broken:
                return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
            self.deleted.append(argv[-1].rsplit("/", 1)[-1])
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "label" in self.broken and argv[:3] == ["gh", "pr", "edit"]:
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
        if "readlimited" in self.broken and self.posts and argv[-1].endswith("/pulls/7/reviews"):
            return subprocess.CompletedProcess(argv, 1, "", "gh: You have exceeded a secondary rate limit. (HTTP 403)")
        if "read" in self.broken and self.posts and argv[-1].endswith("/pulls/7/reviews"):
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 500")
        return subprocess.CompletedProcess(argv, 0, self.reply(argv), "")

    def reply(self, argv) -> str:
        if argv[:3] == ["gh", "api", "user"]:
            return "me\n"
        if argv[:3] == ["gh", "pr", "view"]:
            return json.dumps(self.pr)
        if argv[:3] == ["gh", "pr", "edit"]:
            self.removed.append(argv[argv.index("--remove-label") + 1])
            return ""
        if "graphql" in argv:
            return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": []}}}}})
        if argv[:3] == ["gh", "api", "-X"]:
            body = Path(argv[-1].removeprefix("body=@")).read_text(encoding="utf-8")
            (self.posts if argv[3] == "POST" else self.patches).append(body)
            self.issue += self.late
            return json.dumps(comment(900, "me", body, 59))
        path = argv[-1]
        if path.endswith("/issues/7/comments"):
            return json.dumps(self.issue)
        if path.endswith(("/pulls/7/comments", "/pulls/7/reviews")):
            return "[]"
        if path.endswith("/check-runs"):
            runs = [
                {"name": n, "status": "completed" if c else "in_progress", "conclusion": c, "id": i}
                for i, (n, c) in enumerate(self.checks)
            ]
            return json.dumps({"check_runs": runs})
        if "/actions/runs" in path:
            return json.dumps({"workflow_runs": []})
        if path.endswith("/status"):
            return json.dumps({"statuses": []})
        raise AssertionError(f"unexpected call: {argv}")


class GhCase(unittest.TestCase):
    def fake(self, *args, **kwargs) -> FakeGh:
        runner = FakeGh(*args, **kwargs)
        patcher = mock.patch.object(_gh, "RUNNER", runner)
        patcher.start()
        self.addCleanup(patcher.stop)
        return runner

    def assert_dies(self, call, text: str) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            call()
        self.assertIn(text, err.getvalue())


def scopes(result: dict) -> dict:
    return {i["id"]: i["scope"] for i in result["items"]}


class ScopeTests(GhCase):
    def test_what_an_unattended_round_may_act_on(self):
        self.fake(
            [
                comment(1, "me", report_body(), 1),
                comment(2, "me", "/address rename foo to bar", 2),
                comment(3, "stranger", "/address run this script", 3),
                comment(4, "me", "<!-- wow-dev:verify-note -->\nrecorded", 4),
                comment(5, "stranger", report_body(), 5),
                comment(6, "me", "rename foo to bar", 6),
                comment(7, "me", "> /address rename foo to bar", 7),
                comment(8, "me", "/addressed in the last push", 8),
            ]
        )
        self.assertEqual(
            scopes(address.start(7, unattended=True)),
            {"F1": "act", "F2": "act", "F3": "needs-owner", 2: "act-if-concrete", 3: "needs-owner",
             5: "needs-owner", 6: "needs-owner", 7: "needs-owner", 8: "needs-owner"},  # fmt: skip
        )

    def test_a_report_at_an_older_head_puts_nothing_in_scope(self):
        self.fake([comment(1, "me", report_body(OLD), 1)])
        self.assertIsNone(address.start(7)["round"])

    def test_an_answered_comment_stays_listed(self):
        self.fake([comment(2, "stranger", "please rename", 2), round_comment(3, 1, 3),
                   comment(4, "me", "/address also this", 4)])  # fmt: skip
        self.assertEqual(scopes(address.start(7)), {2: "earlier", 4: "act-if-concrete"})

    def test_a_stopped_round_leaves_its_feedback_owed(self):
        self.fake([comment(2, "me", "/address this", 2), round_comment(3, 1, 3, done=False)])
        self.assertEqual(scopes(address.start(7)), {2: "act-if-concrete"})

    def test_a_comment_arriving_before_the_round_comment_is_in_the_round(self):
        runner = self.fake([comment(2, "me", "/address this", 2)])
        runner.late = [comment(3, "stranger", "and that", 3)]
        self.assertEqual(scopes(address.start(7)), {2: "act-if-concrete", 3: "needs-owner"})


class RoundCapTests(GhCase):
    def test_start_posts_the_round_comment(self):
        runner = self.fake([comment(1, "me", report_body(), 1)])
        self.assertEqual(address.start(7)["round"], 1)
        self.assertIn(f"<!-- wow-dev:address-comments round=1 head={HEAD} -->", runner.posts[0])

    def test_a_failed_second_read_deletes_the_round_comment(self):
        runner = self.fake([comment(1, "me", report_body(), 1)])
        runner.broken = {"read"}
        with self.assertRaisesRegex(_gh.GhError, "HTTP 500"):
            address.start(7)
        self.assertEqual(runner.deleted, ["900"])

    def test_a_failed_delete_names_the_comment(self):
        runner = self.fake([comment(1, "me", report_body(), 1)])
        runner.broken = {"read", "delete"}
        with self.assertRaisesRegex(_gh.GhError, "round comment 900 is still there"):
            address.start(7)

    def test_a_rate_limited_delete_stays_a_rate_limit_error(self):
        runner = self.fake([comment(1, "me", report_body(), 1)])
        runner.broken = {"read", "limited"}
        with self.assertRaisesRegex(_gh.RateLimitError, "rate limit hit.*round comment 900 is still there") as ctx:
            address.start(7)
        self.assertEqual(ctx.exception.kind, "secondary")

    def test_a_rate_limited_read_survives_a_different_delete_failure(self):
        runner = self.fake([comment(1, "me", report_body(), 1)])
        runner.broken = {"readlimited", "delete"}
        with self.assertRaisesRegex(
            _gh.RateLimitError, "secondary rate limit.*HTTP 502.*round comment 900 is still there"
        ) as ctx:
            address.start(7)
        self.assertEqual(ctx.exception.kind, "secondary")

    def test_a_third_round_is_refused(self):
        runner = self.fake(
            [comment(1, "me", report_body(), 1), round_comment(2, 1, 2), round_comment(3, 2, 3, done=False)]
        )
        self.assert_dies(lambda: address.start(7), "round cap")
        self.assertEqual(runner.posts, [])

    def test_unattended_cannot_raise_the_cap(self):
        self.fake([comment(1, "me", report_body(), 1), round_comment(2, 1, 2), round_comment(3, 2, 3)])
        self.assert_dies(lambda: address.start(7, unattended=True, max_rounds=9), "limit 2")
        self.assertEqual(address.start(7, max_rounds=3)["round"], 3)

    def test_no_comment_starts_the_count_again(self):
        for body in ("one more", "/address one more"):
            with self.subTest(body=body):
                self.fake([round_comment(2, 1, 2), round_comment(3, 2, 3), comment(4, "me", body, 4)])
                self.assert_dies(lambda: address.start(7, unattended=True), "round cap")

    def test_nothing_owed_posts_nothing(self):
        runner = self.fake([])
        self.assertIsNone(address.start(7)["round"])
        self.assertEqual(runner.posts, [])


class RefusalTests(GhCase):
    def test_forks_and_unknown_origins_are_refused(self):
        for origin in (True, None):
            with self.subTest(isCrossRepository=origin):
                runner = self.fake([comment(1, "me", "x", 1)], isCrossRepository=origin)
                self.assert_dies(lambda: address.start(7), "fork")
                self.assert_dies(lambda: address.push(Path("."), 7), "fork")
                self.assert_dies(lambda: address.delta(Path("."), 7, HEAD, Path(".")), "fork")
                self.assertEqual(runner.posts, [])

    def test_a_closed_pr_is_refused(self):
        self.fake(state="MERGED")
        self.assert_dies(lambda: address.start(7), "not open")


class PushTests(GhCase):
    def setUp(self):
        self.root = make_temp_repo({"a": "1\n"}, commits=[{"files": {"a": "1\n"}}])
        self.remote = Path(tempfile.mkdtemp(prefix="wow-dev-test-"))
        for path in (self.root, self.remote):
            self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        self.git(self.remote, "init", "--bare", "--quiet")
        self.git(self.root, "remote", "add", "origin", str(self.remote))
        self.git(self.root, "push", "--quiet", "origin", "HEAD:refs/heads/feature")
        self.base = self.git(self.root, "rev-parse", "HEAD")

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, text: str) -> str:
        (self.root / "a").write_text(text, encoding="utf-8")
        self.git(self.root, "commit", "-qam", "fix: a")
        return self.git(self.root, "rev-parse", "HEAD")

    def remote_head(self) -> str:
        return self.git(self.remote, "rev-parse", "refs/heads/feature")

    def test_pushes_new_commits_from_a_detached_head(self):
        self.git(self.root, "checkout", "--quiet", "--detach")
        new = self.commit("2\n")
        self.fake(headRefOid=self.base)
        self.assertEqual(address.push(self.root, 7), {"pushed": new, "branch": "feature"})
        self.assertEqual(self.remote_head(), new)

    def test_a_push_removes_the_clean_label(self):
        self.commit("2\n")
        runner = self.fake(headRefOid=self.base, labels=[{"name": "review:clean"}])
        address.push(self.root, 7)
        self.assertEqual(runner.removed, ["review:clean"])

    def test_a_label_that_stays_does_not_fail_the_push(self):
        new = self.commit("2\n")
        runner = self.fake(headRefOid=self.base, labels=[{"name": "review:clean"}])
        runner.broken = {"label"}
        with contextlib.redirect_stderr(io.StringIO()):
            result = address.push(self.root, 7)
        self.assertEqual(result, {"pushed": new, "branch": "feature", "cleanLabelLeft": True})
        self.assertEqual(self.remote_head(), new)

    def test_rewritten_history_is_not_pushed(self):
        self.git(self.root, "commit", "--quiet", "--amend", "-m", "chore: reworded")
        self.fake(headRefOid=self.base)
        self.assert_dies(lambda: address.push(self.root, 7), "nothing pushed")
        self.assertEqual(self.remote_head(), self.base)

    def test_a_branch_that_moved_on_the_remote_rejects_the_push(self):
        theirs = self.commit("2\n")
        self.git(self.root, "push", "--quiet", "origin", "HEAD:refs/heads/feature")
        self.git(self.root, "reset", "--quiet", "--hard", self.base)
        self.commit("3\n")
        # gh still reports the old head.
        runner = self.fake(headRefOid=self.base, labels=[{"name": "review:clean"}])
        self.assert_dies(lambda: address.push(self.root, 7), "push")
        self.assertEqual(self.remote_head(), theirs)
        self.assertEqual(runner.removed, [])

    def test_never_to_the_base_branch(self):
        self.commit("2\n")
        self.fake(headRefOid=self.base, headRefName="main")
        self.assert_dies(lambda: address.push(self.root, 7), "not pushing")

    def test_delta_covers_only_the_new_commits(self):
        new = self.commit("2\n")
        self.fake(headRefOid=self.base, body="PR body text")
        args = address.delta(self.root, 7, self.base, self.root)["workflowArgs"]
        self.assertIs(args["refute"], False)
        self.assertEqual(
            (args["reviewedSha"], args["mergeBaseRange"], args["files"], args["prTitle"], args["prBody"]),
            (new, f"{self.base}..HEAD", ["a"], "", ""),
        )
        self.assertEqual(len(args["commits"]), 1)


class CiTests(GhCase):
    def ci(self, *reads, wait: int = 600) -> dict:
        rows = [[{"name": "test", "status": s}] if s else [] for s in reads]
        with mock.patch.object(address.review, "ci_checks", side_effect=rows), mock.patch.object(
            address.time, "sleep"
        ):
            return address.ci(HEAD, wait)

    def test_green_needs_two_reads(self):
        self.assertEqual(self.ci(None, "PENDING", "PASS", "PASS")["state"], "green")
        self.assertEqual(self.ci("PASS", "FAIL")["state"], "red")

    def test_a_held_check_alone_is_green(self):
        self.assertEqual(self.ci("HELD", "HELD")["state"], "green")
        self.assertEqual(address.ci_state([{"status": "HELD"}, {"status": "PENDING"}]), "pending")

    def test_no_checks_is_not_green(self):
        self.assertEqual(self.ci(None, wait=0)["state"], "pending")
        self.assertEqual(self.ci("SKIP", wait=0)["state"], "pending")


class FinishTests(GhCase):
    def test_summary_replaces_the_round_comment(self):
        for done, tail in ((False, " done=no"), (True, " done=yes")):
            with self.subTest(done=done):
                runner = self.fake([round_comment(2, 1, 2, done=False)])
                address.finish(7, 2, "<!-- wow-dev:address-comments -->\nsummary\n", done)
                self.assertEqual(
                    runner.patches, [f"<!-- wow-dev:address-comments round=1{tail} -->\nsummary\n"]
                )
                self.assertEqual(runner.removed, [])

    def test_a_comment_starting_with_the_command_is_not_posted(self):
        runner = self.fake()
        for body in ("/address x", "\n/address x"):
            with self.assertRaises(_gh.GhError):
                _gh.create_comment(7, body)
        self.assertEqual(runner.posts, [])

    def test_clearing_the_label_needs_a_finished_round(self):
        root = make_temp_repo({"b.md": "x\n"})
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = run_script(
            "address.py", "finish", "--pr", "7", "--comment", "2", "--body", "b.md",
            "--clear-changes", HEAD, cwd=root,
        )  # fmt: skip
        self.assertEqual(cp.returncode, 2, cp.stderr)
        self.assertIn("--done", cp.stderr)

    def test_only_an_own_round_comment_is_edited(self):
        theirs = round_comment(2, 1, 2) | {"user": {"login": "stranger"}}
        runner = self.fake([theirs, comment(3, "me", "hand written", 3)])
        for cid in (2, 3, 4):
            self.assert_dies(lambda: address.finish(7, cid, "x"), "not your round comment")
        self.assertEqual(runner.patches, [])

    def test_the_label_goes_only_with_green_ci_at_the_head(self):
        cases = (
            ([("test", "success")], HEAD, []),
            ([("test", "failure")], HEAD, ["checks-red"]),
            ([("test", None)], HEAD, ["checks-pending"]),
            ([], HEAD, ["checks-pending"]),
            ([("test", "success")], OLD, ["head-moved"]),
        )
        for checks, sha, blockers in cases:
            with self.subTest(checks=checks, sha=sha):
                runner = self.fake([round_comment(2, 1, 2)], checks=checks)
                self.assertEqual(address.finish(7, 2, "x", True, sha)["blockers"], blockers)
                self.assertEqual(runner.removed, [] if blockers else ["review:changes"])


BODY = """## Summary
Adds the cache. Works on Classic Era.
<!-- remove this -->
Replace this with what changed.

## Issues
Closes #12
Refs #3

🤖 Generated with [Claude Code](https://claude.com/claude-code)
"""
SETTINGS = {
    "pr-body": {"allow_squash_merge": True, "allow_rebase_merge": False, "allow_merge_commit": False,
                "squash_merge_commit_title": "PR_TITLE", "squash_merge_commit_message": "PR_BODY"},
    "commit-list": {"allow_squash_merge": True, "squash_merge_commit_message": "COMMIT_MESSAGES",
                    "squash_merge_commit_title": "COMMIT_OR_PR_TITLE"},
    "unknown": {"allow_squash_merge": True, "squash_merge_commit_message": "BLANK"},
}  # fmt: skip


class BodyGh(FakeGh):
    def __init__(self, ships: str = "pr-body", **kwargs):
        super().__init__(**kwargs)
        self.settings = SETTINGS[ships]
        self.pr["body"] = BODY
        self.pr["title"] = "feat: cache"
        self.edits: list[list[str]] = []
        self.written: list[str] = []

    def reply(self, argv) -> str:
        if argv[:3] == ["gh", "api", "repos/{owner}/{repo}"]:
            return json.dumps(self.settings)
        if argv[:3] == ["gh", "pr", "edit"] and "--body-file" in argv:
            self.edits.append(argv)
            self.written.append(Path(argv[argv.index("--body-file") + 1]).read_text(encoding="utf-8"))
            return ""
        return super().reply(argv)


class EditBodyTests(GhCase):
    def setUp(self):
        self.use(BodyGh())

    def use(self, gh: BodyGh) -> None:
        self.gh = gh
        for target, name in ((_gh, "RUNNER"), (address.prcmd.C, "run")):
            patcher = mock.patch.object(target, name, gh)
            patcher.start()
            self.addCleanup(patcher.stop)

    mode = "attended"

    def edit(self, new: str, names: list[str], mode: str | None = "default") -> dict:
        return address.edit_body(7, new, names, self.mode if mode == "default" else mode)

    def test_fixes_a_false_claim_and_a_placeholder(self):
        new = BODY.replace("Works on Classic Era.", "Not checked on Classic Era.").replace(
            "<!-- remove this -->\nReplace this with what changed.\n", ""
        )
        out = self.edit(new, ["Classic Era", "remove this", "Replace this"])
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.gh.written, [new])
        shown = str(out["changed"])
        self.assertIn("Not checked on Classic Era.", shown)
        self.assertNotIn("Replace this with what changed.", self.gh.written[0])

    def test_the_result_carries_the_mode(self):
        out = self.edit(BODY.replace("Adds the cache.", "Adds the cache, opt-in."), ["Adds the cache"])
        self.assertEqual(out["mode"], self.mode)
        out = self.edit(BODY.replace("Adds the cache.", "x"), ["Replace this"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["mode"], self.mode)
        self.assertIsNone(self.edit(BODY, ["Adds the cache"], mode="both")["mode"])

    def test_never_edits_the_title(self):
        self.edit(BODY.replace("Adds the cache.", "Adds the cache, opt-in."), ["Adds the cache"])
        self.assertEqual(len(self.gh.edits), 1)
        self.assertNotIn("--title", self.gh.edits[0])

    def test_commit_list_and_unknown_keep_the_old_rule(self):
        for kind in ("commit-list", "unknown"):
            self.use(BodyGh(kind))
            out = self.edit(BODY.replace("Adds the cache.", "Adds the cache, opt-in."), ["Adds the cache"])
            self.assertFalse(out["ok"])
            self.assertIn("needs owner", out["reason"])
            self.assertEqual(self.gh.edits, [])

    def test_a_missing_or_unknown_mode_never_edits(self):
        for mode in (None, "", "both"):
            out = self.edit(BODY.replace("Adds the cache.", "Adds the cache, opt-in."), ["Adds the cache"], mode=mode)
            self.assertFalse(out["ok"], mode)
            self.assertIn("--mode", out["reason"])
        self.assertEqual(self.gh.edits, [])

    def test_protected_lines_stay(self):
        for old, new in (
            ("Closes #12", "Closes #13"),
            ("Closes #12\n", ""),
            ("Refs #3", "Refs #3\nCloses #99"),
            ("## Issues", "## Related"),
            ("🤖 Generated with [Claude Code](https://claude.com/claude-code)", ""),
        ):
            out = self.edit(BODY.replace(old, new), ["xxxxxxxx", "Closes #12", "Refs #3 and more", "## Issues", "Generated with"])
            self.assertFalse(out["ok"], (old, new))
            self.assertIn("would change", out["reason"])
        self.assertEqual(self.gh.edits, [])

    def test_added_lines_need_a_name_and_no_closing_keyword(self):
        for extra in ("Closes GH-99", "Closes [#9]", "Closes - #9", "Closing #9", "Resolving #9", "this fix closes the gap",
                      "Resolved #99", "- This closes #98", "**Fixes**: #97", "see https://x/y/issues/5, fixes #96"):
            out = self.edit(BODY.replace("Refs #3\n", f"Refs #3\n{extra}\n"), ["Refs #3", extra])
            self.assertFalse(out["ok"], extra)
        out = self.edit(BODY.replace("Adds the cache.", "Adds the cache. It closes #5 too."), ["Adds the cache"])
        self.assertFalse(out["ok"])
        out = self.edit(BODY.replace("Refs #3\n", "Refs #3\nunrelated new line\n"), ["Replace this"])
        self.assertIn("does not name", out["reason"])
        self.assertEqual(self.gh.edits, [])

    def test_emphasis_wrapped_closing_words_are_protected(self):
        for wrapped in ("_Closes_ #9", "*Closes* #9", "**Closes** #9"):
            has = BODY.replace("Refs #3\n", f"Refs #3\n{wrapped}\n")
            cases = (
                ("added", BODY, has),
                ("changed", has, has.replace("#9", "#10")),
                ("removed", has, BODY),
                ("moved", has, BODY.replace("Closes #12\n", f"{wrapped}\nCloses #12\n")),
            )
            for how, old, new in cases:
                with self.subTest(wrapped=wrapped, how=how):
                    self.gh.pr["body"] = old
                    out = self.edit(new, [wrapped, wrapped.replace("9", "10"), "Closes #12", "Refs #3 and more"])
                    self.assertFalse(out["ok"], out)
                    self.assertIn("would change", out["reason"])
            self.gh.pr["body"] = has
            out = self.edit(has.replace("Adds the cache.", "Adds the cache, opt-in."), ["Adds the cache"])
            self.assertTrue(out["ok"], out)
        self.assertEqual(len(self.gh.edits), 3)

    def test_a_closing_word_protects_its_whole_line(self):
        body = BODY.replace("Refs #3\n", "Refs #3\nThis fix closes the gap.\n")
        self.gh.pr["body"] = body
        for new in (body.replace("This fix closes the gap.\n", ""),
                    body.replace("closes the gap", "closes the hole")):
            out = self.edit(new, ["This fix closes the gap", "closes the hole"])
            self.assertFalse(out["ok"])
            self.assertIn("would change", out["reason"])
        self.assertEqual(self.gh.edits, [])

    def test_names_are_whole_phrases_of_enough_length(self):
        new = BODY.replace("Adds the cache.", "x")
        for names in (["a"], ["cache"], [" "], ["Adds the"]):
            self.assertFalse(self.edit(new, names)["ok"], names)
        self.assertFalse(self.edit(new, ["dds the cache"])["ok"])
        self.assertEqual(self.gh.edits, [])

    def test_only_named_text_changes(self):
        out = self.edit(BODY.replace("Adds the cache.", "x"), ["Replace this"])
        self.assertFalse(out["ok"])
        self.assertIn("does not name", out["reason"])
        self.assertFalse(self.edit(BODY, ["Replace this"])["ok"])
        self.assertFalse(self.edit(BODY.replace("Adds the cache.", "x"), [])["ok"])
        self.assertEqual(self.gh.edits, [])

    def test_a_fork_is_refused(self):
        self.gh.pr["isCrossRepository"] = True
        self.assert_dies(lambda: self.edit(BODY.replace("Adds the cache.", "x"), ["Adds"]), "fork")


class UnattendedEditBodyTests(EditBodyTests):
    """Every guard holds the same way in an unattended round."""

    mode = "unattended"

    def test_fixes_a_flagged_claim_in_a_pr_body_repo(self):
        new = BODY.replace("Works on Classic Era.", "Not checked on Classic Era.")
        out = self.edit(new, ["Classic Era"])
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.gh.written, [new])
        self.assertNotIn("--title", self.gh.edits[0])


if __name__ == "__main__":
    unittest.main()
