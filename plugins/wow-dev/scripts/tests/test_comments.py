"""Tests for comments.py: fixtures of raw API responses served by a fake gh."""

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

from _helpers import FIXTURES, make_temp_repo, run_script
import _gh
import comments

HEAD = "a" * 40
OLD = "b" * 40
MARKER = "<!-- wow-dev:address-comments -->"


def load(name: str):
    return json.loads((FIXTURES / "comments" / name).read_text(encoding="utf-8"))


def raw_pr() -> dict:
    return {
        "number": 7,
        "title": "feat: x",
        "isDraft": True,
        "headRefOid": HEAD,
        "headRefName": "feature",
        "baseRefName": "main",
        "url": "https://example.test/pr/7",
        "files": [],
    }


class FakeGh:
    """Answers by endpoint; records argv and posted bodies."""

    def __init__(self, issue=None, inline=None, reviews=None):
        self.issue = load("issue_comments.json") if issue is None else issue
        self.inline = load("review_comments.json") if inline is None else inline
        self.reviews = load("reviews.json") if reviews is None else reviews
        self.calls: list[list[str]] = []
        self.posts: list[tuple[str, str]] = []

    def __call__(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, self.reply(argv), "")

    def reply(self, argv: list[str]) -> str:
        if argv[:3] == ["gh", "api", "user"]:
            return "me\n"
        if argv[:3] == ["gh", "pr", "view"]:
            return json.dumps(raw_pr())
        if "graphql" in argv:
            return json.dumps(load("threads_page1.json")) + json.dumps(load("threads_page2.json"))
        if "POST" in argv:
            path = argv[4]
            body = Path(argv[-1].removeprefix("body=@")).read_text(encoding="utf-8")
            self.posts.append((path, body))
            posted = load("address_reply.json")
            if "/pulls/" in path:
                posted.update(path="Addon/Core.lua", line=3)
            return json.dumps(posted)
        path = argv[-1]
        if path.endswith("/issues/7/comments"):
            return json.dumps(self.issue)
        if path.endswith("/pulls/7/comments"):
            return json.dumps(self.inline)
        if path.endswith("/pulls/7/reviews"):
            return json.dumps(self.reviews)
        raise AssertionError(f"unexpected call: {argv}")


class GhCase(unittest.TestCase):
    def fake(self, **kwargs) -> FakeGh:
        runner = FakeGh(**kwargs)
        patcher = mock.patch.object(_gh, "RUNNER", runner)
        patcher.start()
        self.addCleanup(patcher.stop)
        return runner

    def fetch(self, **kwargs) -> dict:
        self.fake(**kwargs)
        return comments.fetch(7)


def owed(result: dict) -> list[tuple]:
    return [(o["surface"], o["id"]) for o in result["owed"]]


def dropped(result: dict) -> dict:
    return {d["id"]: d["reason"] for d in result["dropped"]}


def after_reply() -> list[dict]:
    return [*load("issue_comments.json"), load("address_reply.json")]


class DroppedTests(GhCase):
    def test_every_class(self):
        result = self.fetch(issue=after_reply())
        self.assertEqual(
            dropped(result),
            {
                101: "superseded-report",
                103: "placeholder",
                110: "own-reply",
                202: "resolved-thread",
                203: "resolved-thread",
            },
        )
        self.assertEqual([c["id"] for c in result["conversation"]], [104, 105, 106])
        self.assertEqual([c["id"] for c in result["inline"]], [201, 204, 206, 205])

    def test_foreign_marker_comments_stay_feedback(self):
        foreign = load("issue_comments.json")
        for c in foreign:
            c["user"] = {"login": "mallory"}
        result = self.fetch(issue=foreign)
        self.assertNotIn(101, dropped(result))
        self.assertNotIn(103, dropped(result))
        self.assertIsNone(result["liveReport"])
        self.assertIsNone(result["lastAddressReply"])

    def test_the_own_verify_comment_is_not_feedback(self):
        mine = load("issue_comments.json")[0] | {"id": 120, "body": "<!-- wow-dev:verify -->\ntable"}
        mine |= {"user": {"login": "me"}}
        result = self.fetch(issue=[mine, mine | {"id": 121, "user": {"login": "mallory"}}])
        self.assertEqual(dropped(result)[120], "verify-comment")
        self.assertEqual([c["id"] for c in result["conversation"]], [121])

    def test_older_unfolded_report_is_superseded(self):
        older = load("old_report.json") | {"id": 100, "created_at": "2026-01-01T10:00:00Z"}
        result = self.fetch(issue=[older, *load("issue_comments.json")])
        self.assertEqual(dropped(result)[100], "superseded-report")
        self.assertEqual(result["liveReport"]["id"], 102)

    def test_own_inline_reply_in_an_open_thread(self):
        inline = load("review_comments.json")
        mine = inline[0] | {"id": 207, "in_reply_to_id": 201, "body": f"{MARKER}\nfixed"}
        mine |= {"user": {"login": "me"}, "created_at": "2026-01-01T10:40:00Z"}
        result = self.fetch(inline=[*inline, mine])
        self.assertEqual(dropped(result)[207], "own-reply")
        self.assertEqual(result["lastAddressReply"], {"id": 207, "createdAt": mine["created_at"]})

    def test_own_marker_review_counts_as_the_last_reply(self):
        reviews = load("reviews.json")
        mine = reviews[3] | {"id": 306, "body": f"{MARKER}\ndone"}
        mine |= {"submitted_at": "2026-01-01T10:32:00Z"}
        result = self.fetch(reviews=[*reviews, mine])
        self.assertEqual(dropped(result)[306], "own-reply")
        self.assertEqual(result["lastAddressReply"], {"id": 306, "createdAt": mine["submitted_at"]})
        self.assertEqual(
            owed(result),
            [("report-finding", "F1"), ("report-finding", "F2"), ("inline", 206), ("review", 303)],
        )

    def test_pending_marker_review_is_no_reply(self):
        reviews = load("reviews.json")
        draft = reviews[4] | {"id": 307, "body": f"{MARKER}\nunsent"}
        self.assertIsNone(self.fetch(reviews=[*reviews, draft])["lastAddressReply"])

    def test_marker_with_fields(self):
        reply = load("address_reply.json")
        reply["body"] = "<!-- wow-dev:address-comments round=1 done=yes -->\ndone"
        result = self.fetch(issue=[*load("issue_comments.json"), reply])
        self.assertEqual(dropped(result)[110], "own-reply")
        self.assertEqual(result["lastAddressReply"]["id"], 110)


class RoundTests(GhCase):
    def test_an_unfinished_round_answers_nothing(self):
        reply = load("address_reply.json")
        reply["body"] = "<!-- wow-dev:address-comments round=1 -->\nstarted"
        later = reply | {"id": 111, "body": f"{MARKER}\ndone"}
        result = self.fetch(issue=[*load("issue_comments.json"), reply, later])
        self.assertIsNone(result["lastAddressReply"])

    def test_a_reply_older_than_the_first_round_still_answers(self):
        reply = load("address_reply.json")
        older = reply | {"id": 109, "body": f"{MARKER}\ndone", "created_at": "2000-01-01T00:00:00Z"}
        started = reply | {"body": "<!-- wow-dev:address-comments round=1 -->\nstarted"}
        result = self.fetch(issue=[*load("issue_comments.json"), older, started])
        self.assertEqual(result["lastAddressReply"]["id"], 109)

    def test_a_finished_round_answers_as_of_its_start(self):
        reply = load("address_reply.json")
        reply["body"] = "<!-- wow-dev:address-comments round=1 done=yes -->\ndone"
        later = reply | {"id": 111, "body": f"{MARKER}\ndone", "created_at": "2099-01-01T00:00:00Z"}
        result = self.fetch(issue=[*load("issue_comments.json"), reply, later])
        self.assertEqual(result["lastAddressReply"]["id"], 110)


class InlineTests(GhCase):
    def test_outdated_comment_is_kept(self):
        row = next(c for c in self.fetch()["inline"] if c["id"] == 204)
        self.assertEqual(
            row,
            {
                "id": 204,
                "path": "Addon/Core.lua",
                "line": 7,
                "body": "anchor moved",
                "login": "alice",
                "inReplyTo": None,
                "outdated": True,
                "resolved": False,
            },
        )

    def test_reply_missing_from_the_thread_list_follows_its_root(self):
        inline = load("review_comments.json")
        extra = inline[2] | {"id": 208}
        self.assertEqual(dropped(self.fetch(inline=[*inline, extra]))[208], "resolved-thread")

    def test_detached_anchor_without_a_thread_is_outdated(self):
        stray = load("review_comments.json")[3] | {"id": 209}
        result = self.fetch(inline=[stray])
        self.assertTrue(result["inline"][0]["outdated"])


class OwedTests(GhCase):
    def test_before_any_address_reply(self):
        result = self.fetch()
        self.assertIsNone(result["lastAddressReply"])
        self.assertEqual(
            sorted(owed(result), key=str),
            sorted(
                [
                    ("report-finding", "F1"),
                    ("report-finding", "F2"),
                    ("inline", 201),
                    ("conversation", 104),
                    ("conversation", 105),
                    ("inline", 204),
                    ("inline", 206),
                    ("review", 301),
                    ("conversation", 106),
                    ("inline", 205),
                    ("review", 303),
                ],
                key=str,
            ),
        )
        times = [o["createdAt"] for o in result["owed"]]
        self.assertEqual(times, sorted(times))

    def test_after_a_prior_address_reply(self):
        result = self.fetch(issue=after_reply())
        self.assertEqual(
            result["lastAddressReply"], {"id": 110, "createdAt": "2026-01-01T10:20:00Z"}
        )
        self.assertEqual(
            owed(result),
            [
                ("report-finding", "F1"),
                ("report-finding", "F2"),
                ("inline", 206),
                ("conversation", 106),
                ("inline", 205),
                ("review", 303),
            ],
        )

    def test_feedback_from_the_same_second_as_the_reply_is_owed(self):
        at = load("address_reply.json")["created_at"]
        issue = after_reply()
        issue[3] |= {"created_at": at}  # 104
        inline = load("review_comments.json")
        inline[0] |= {"created_at": at, "pull_request_review_id": None}  # 201
        reviews = load("reviews.json")
        reviews[0] |= {"submitted_at": at}  # 301
        result = self.fetch(issue=issue, inline=inline, reviews=reviews)
        for item in (("conversation", 104), ("inline", 201), ("review", 301)):
            self.assertIn(item, owed(result))


class LiveReportTests(GhCase):
    def test_at_head(self):
        result = self.fetch()
        self.assertEqual(result["headSha"], HEAD)
        self.assertEqual(result["liveReport"]["sha"], HEAD)
        self.assertEqual(
            result["liveReport"]["findings"],
            [
                {
                    "id": "F1",
                    "severity": "must",
                    "file": "Addon/Core.lua",
                    "line": 12,
                    "problem": "calls a | b",
                    "fix": "guard it",
                },
                {
                    "id": "F2",
                    "severity": "should",
                    "file": "Addon/Core.lua",
                    "line": 20,
                    "problem": "stale string",
                    "fix": "add a key",
                },
                {
                    "id": "F3",
                    "severity": "info",
                    "file": "Addon/Addon.toc",
                    "line": None,
                    "problem": "note only",
                    "fix": "none",
                },
            ],
        )
        self.assertNotIn(102, [c["id"] for c in result["conversation"]])

    def test_at_an_older_sha(self):
        issue = [load("old_report.json")]
        result = self.fetch(issue=issue, inline=[])
        self.assertEqual(result["liveReport"]["sha"], OLD)
        self.assertEqual(len(result["liveReport"]["findings"]), 3)
        self.assertNotIn("report-finding", [surface for surface, _ in owed(result)])

    def test_linked_where(self):
        self.assertEqual(
            comments._where("[`a/b.lua:4`](https://example.test/x)"), ("a/b.lua", 4)
        )
        self.assertEqual(comments._where(""), (None, None))

    def test_where_with_two_locations_takes_the_first(self):
        for cell in (
            "`a.lua:3`, `b.lua:9`",
            "a.lua:3; b.lua:9",
            "`a.lua:3` and `b.lua:9`",
            "a.lua:3<br>b.lua:9",
            "a.lua:3 b.lua:9",
            "a.lua:3-5, 9",
        ):
            with self.subTest(cell=cell):
                self.assertEqual(comments._where(cell), ("a.lua", 3))
        self.assertEqual(comments._where("a.toc, b.lua:9"), ("a.toc", None))

    def test_v1_report_is_ordinary_conversation(self):
        v1 = load("issue_comments.json")[1]
        v1["body"] = "## wow-dev review \u2014 abc1234\n\n### Findings\n\nNo findings."
        result = self.fetch(issue=[v1], inline=[])
        self.assertIsNone(result["liveReport"])
        self.assertEqual([c["id"] for c in result["conversation"]], [102])
        self.assertIn(("conversation", 102), owed(result))


class ThreadsCallTests(GhCase):
    def test_current_repo_uses_filled_placeholders(self):
        runner = self.fake()
        threads = _gh.review_threads(7)
        argv = runner.calls[0]
        self.assertEqual(argv[:4], ["gh", "api", "graphql", "--paginate"])
        self.assertEqual(argv[-6:], ["-F", "owner={owner}", "-F", "name={repo}", "-F", "number=7"])
        self.assertEqual([t["commentIds"] for t in threads], [[201], [202, 203], [204], [205], [206]])

    def test_named_repo(self):
        runner = self.fake()
        _gh.review_threads(7, repo="o/r")
        self.assertEqual(
            runner.calls[0][-6:], ["-f", "owner=o", "-f", "name=r", "-F", "number=7"]
        )


class ReplyTests(GhCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="wow-dev-test-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def body(self, text: str) -> Path:
        path = self.dir / "reply.md"
        path.write_text(text, encoding="utf-8")
        return path

    def assert_usage(self, call):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            call()
        self.assertEqual(caught.exception.code, 2)

    def test_refuses_a_body_without_the_marker(self):
        runner = self.fake()
        for text in ("", "done\n", f"done\n{MARKER}\n", f"{MARKER} done\n"):
            self.assert_usage(lambda: comments.reply(7, self.body(text)))
        self.assert_usage(lambda: comments.reply(7, self.dir / "absent.md"))
        self.assertEqual(runner.calls, [])

    def test_refusal_exit_code_from_the_cli(self):
        root = make_temp_repo({"reply.md": "done\n"})
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = run_script("comments.py", "reply", "--pr", "7", "--body", "reply.md", cwd=root)
        self.assertEqual(cp.returncode, 2, cp.stderr)
        self.assertIn(MARKER, cp.stderr)

    def test_accepts_a_marker_with_fields(self):
        runner = self.fake()
        text = "<!-- wow-dev:address-comments round=1 -->\ndone\n"
        comments.reply(7, self.body(text))
        self.assertEqual(runner.posts[0][1], text)

    def test_conversation_comment(self):
        runner = self.fake()
        result = comments.reply(7, self.body(f"{MARKER}\ndone\n"))
        self.assertEqual(result, {"id": 110, "url": "https://example.test/c/110"})
        self.assertEqual(
            runner.posts, [("repos/{owner}/{repo}/issues/7/comments", f"{MARKER}\ndone\n")]
        )

    def test_thread_reply_targets_the_first_comment(self):
        runner = self.fake()
        comments.reply(7, self.body(f"{MARKER}\ndone\n"), in_reply_to=203)
        self.assertEqual(runner.posts[0][0], "repos/{owner}/{repo}/pulls/7/comments/202/replies")

    def test_unknown_inline_comment_posts_nothing(self):
        runner = self.fake()
        self.assert_usage(lambda: comments.reply(7, self.body(f"{MARKER}\n"), in_reply_to=104))
        self.assertEqual(runner.posts, [])


if __name__ == "__main__":
    unittest.main()


class DismissalTests(GhCase):
    """`/dismiss F<n> <reason>` is read from the owner's account only, and a
    dismissed finding is a row in its own section that nothing owes."""

    def raw(self, cid: int, login: str, body: str, at: str) -> dict:
        return {"id": cid, "user": {"login": login}, "body": body, "html_url": f"u{cid}",
                "created_at": at, "updated_at": at}  # fmt: skip

    def test_the_form_and_the_account_decide(self):
        c = lambda login, body: {"login": login, "body": body, "url": "u"}  # noqa: E731
        ok = comments.dismissal(c("me", "/dismiss F3 works as the issue asks\nmore"), "me")
        self.assertEqual((ok["id"], ok["reason"], ok["by"]), ("F3", "works as the issue asks", "me"))
        for login, body in (
            ("other", "/dismiss F3 why"),
            ("me", "/dismiss F3"),
            ("me", "/dismiss F3 \n why on line two"),
            ("me", " /dismiss F3 why"),
            ("me", "> /dismiss F3 why"),
            ("me", "/dismissed F3 why"),
            ("me", "/dismiss all why"),
        ):
            self.assertIsNone(comments.dismissal(c(login, body), "me"), (login, body))

    def test_the_comment_is_not_feedback_and_the_dismissed_row_is_not_owed(self):
        issue = load("issue_comments.json")
        report = next(c for c in issue if c["id"] == 102)
        report["body"] += (
            "\n\n### Dismissed\n\n| ID | Sev | Where | Problem | Fix | Reviewer | By | Reason |\n"
            "|---|---|---|---|---|---|---|---|\n| F9 | ⛔ | `a.lua:1` | p | f | lua | me | ok |\n"
        )
        issue.append(self.raw(120, "me", "/dismiss F1 accepted", "2026-01-01T10:40:00Z"))
        result = self.fetch(issue=issue)
        self.assertEqual(dropped(result)[120], "dismissal")
        self.assertNotIn(120, [i["id"] for i in result["conversation"]])
        self.assertEqual([f["id"] for f in result["liveReport"]["findings"]], ["F1", "F2", "F3"])
        self.assertNotIn(("report-finding", "F9"), owed(result))
        self.assertNotIn(("conversation", 120), owed(result))

    def test_a_dismissal_without_a_reason_stays_feedback(self):
        issue = [*load("issue_comments.json"), self.raw(121, "me", "/dismiss F1", "2026-01-01T10:41:00Z")]
        self.assertIn(("conversation", 121), owed(self.fetch(issue=issue)))
