"""Tests for org.py: a fake gh with made-up repos, and a temp state directory."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import SCRIPTS_DIR  # noqa: F401 — puts scripts/ on sys.path
import _gh
import org

HEAD = "a" * 40
OLD = "b" * 40
CONFIG = {"org": "O", "extraRepos": [], "exclude": [], "dispatchAuthors": ["me", "app/renovate", "x[bot]"]}
ENABLED = {"enabledPlugins": {"wow-dev@some-marketplace": True}}


def report(sha: str = HEAD, verdict: str = "Clean", login: str = "me", cid: int = 1, extra: str = "") -> dict:
    body = (
        "<!-- wow-dev:review-pr -->\n"
        f"<!-- wow-dev:reviewed sha={sha} mode=full since=-{extra} -->\n\n> **{verdict}**\n"
    )
    return comment(body, login, cid)


def comment(body: str, login: str = "me", cid: int = 1) -> dict:
    at = f"2026-01-01T00:{cid:02d}:00Z"
    return {"id": cid, "user": {"login": login}, "body": body, "html_url": f"u/{cid}",
            "created_at": at, "updated_at": at}  # fmt: skip


def pull(**over) -> dict:
    return {
        "number": 7, "title": "feat: x", "author": {"login": "me", "is_bot": False}, "isDraft": True,
        "headRefOid": HEAD, "headRefName": "feature", "baseRefName": "main", "url": "u/7", "labels": [],
        "updatedAt": "2026-01-01T00:00:00Z", "isCrossRepository": False, "state": "OPEN",
        "mergeable": "MERGEABLE",
    } | over  # fmt: skip


class FakeGh:
    """One org; ``settings`` maps a repo name to its settings.json (None: no file)."""

    def __init__(
        self, comments=(), statuses=(), conclusion="success", settings=None, issues=None, inline=(), reviews=(), **pr
    ):
        self.settings = {"O/addon": ENABLED} if settings is None else settings
        self.comments = list(comments)
        self.inline = list(inline)
        self.reviews = list(reviews)
        self.statuses = [{"context": c, "state": s} for c, s in statuses]
        self.conclusion = conclusion
        self.issues = issues or {}
        self.pr = pull(**pr)
        self.archived: set[str] = set()

    def __call__(self, argv, cwd):
        code, out, err = 0, "", ""
        try:
            out = self.reply(argv)
        except KeyError:
            code, err = 1, "gh: Not Found (HTTP 404)"
        return subprocess.CompletedProcess(argv, code, out, err)

    def repo(self, name: str) -> dict:
        return {"nameWithOwner": name, "name": name.split("/")[1], "isArchived": name in self.archived,
                "defaultBranchRef": {"name": "main"}}  # fmt: skip

    def reply(self, argv) -> str:
        if argv[:3] == ["gh", "api", "user"]:
            return "me\n"
        if argv[:3] == ["gh", "repo", "list"]:
            return json.dumps([self.repo(n) for n in self.settings if n.startswith("O/")])
        if argv[:3] == ["gh", "repo", "view"]:
            return json.dumps(self.repo(argv[3]))
        if argv[:3] == ["gh", "pr", "list"]:
            return json.dumps([self.pr])
        if argv[:3] == ["gh", "pr", "view"]:
            return json.dumps(self.pr)
        if argv[:3] == ["gh", "api", "graphql"]:
            threads = {"pageInfo": {"hasNextPage": False}, "nodes": []}
            return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": threads}}}})
        path = argv[-1]
        _, owner, name, tail = path.split("/", 3)
        if tail == "contents/.claude/settings.json":
            data = self.settings[f"{owner}/{name}"]
            if data is None:
                raise KeyError(path)
            return json.dumps({"content": base64.b64encode(json.dumps(data).encode()).decode()})
        if tail.startswith("issues?"):
            return json.dumps(self.issues.get(f"{owner}/{name}", []))
        if tail == "issues/7/comments":
            return json.dumps(self.comments)
        if tail == "pulls/7/comments":
            return json.dumps(self.inline)
        if tail == "pulls/7/reviews":
            return json.dumps(self.reviews)
        if tail.endswith("/status"):
            return json.dumps({"statuses": self.statuses})
        if tail.endswith("/check-runs"):
            run = {"name": "test", "status": "completed", "conclusion": self.conclusion, "id": 1}
            return json.dumps({"check_runs": [run]})
        if tail.startswith("actions/runs?"):
            return json.dumps({"workflow_runs": []})
        raise AssertionError(f"unexpected call: {argv}")


class GhCase(unittest.TestCase):
    def use(self, **kwargs) -> FakeGh:
        fake = FakeGh(**kwargs)
        patcher = mock.patch.object(_gh, "RUNNER", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake


class ReposTests(GhCase):
    def test_onboarded_needs_an_enabled_wow_dev_plugin(self):
        self.use(
            settings={
                "O/on": ENABLED,
                "O/off": {"enabledPlugins": {"wow-dev@some-marketplace": False}},
                "O/other": {"enabledPlugins": {"else@some-marketplace": True}},
                "O/none": None,
            }
        )
        found = {r["name"]: r["onboarded"] for r in org.repos(CONFIG)}
        self.assertEqual(found, {"on": True, "off": False, "other": False, "none": False})

    def test_extra_repos_are_added_and_archived_and_excluded_ones_left_out(self):
        fake = self.use(settings={"O/on": ENABLED, "O/old": ENABLED, "O/skip": ENABLED, "P/extra": ENABLED})
        fake.archived = {"O/old"}
        config = CONFIG | {"extraRepos": ["P/extra"], "exclude": ["skip"]}
        self.assertEqual([r["repo"] for r in org.repos(config)], ["O/on", "P/extra"])

    def test_prs_come_from_onboarded_repos_only(self):
        self.use(settings={"O/addon": ENABLED, "O/none": None})
        rows = org.prs(CONFIG)
        self.assertEqual([(r["repo"], r["number"], r["headSha"]) for r in rows], [("O/addon", 7, HEAD)])

    def test_a_named_repo_that_is_not_onboarded_is_refused(self):
        self.use(settings={"O/none": None})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            org.prs(CONFIG, "O/none")


class ManyPrs(FakeGh):
    """A repo with ``count`` open PRs; ``pr list`` returns them all in one reply."""

    def __init__(self, count: int, **kwargs):
        super().__init__(**kwargs)
        self.count = count

    def reply(self, argv) -> str:
        if argv[:3] == ["gh", "pr", "list"]:
            return json.dumps([pull(number=n + 1) for n in range(self.count)])
        return super().reply(argv)


class CallCountTests(unittest.TestCase):
    def setUp(self):
        _gh.reset_call_counts()
        self.addCleanup(_gh.reset_call_counts)

    def use(self, fake) -> None:
        patcher = mock.patch.object(_gh, "RUNNER", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_prs_cost_one_pr_list_per_repo_however_many_prs(self):
        settings = {"O/a": ENABLED, "O/b": ENABLED}
        counts = []
        for count in (1, 40):
            self.use(ManyPrs(count, settings=settings))
            _gh.reset_call_counts()
            rows = org.prs(CONFIG)
            self.assertEqual(len(rows), 2 * count)
            counts.append(_gh.call_counts())
        self.assertEqual(counts[0], counts[1])

    def test_pr_list_calls_equal_repos(self):
        calls = []
        fake = ManyPrs(25, settings={"O/a": ENABLED, "O/b": ENABLED, "O/c": ENABLED})
        self.use(lambda argv, cwd: (calls.append(argv), fake(argv, cwd))[1])
        org.prs(CONFIG)
        self.assertEqual(sum(1 for a in calls if a[:3] == ["gh", "pr", "list"]), 3)
        self.assertFalse([a for a in calls if a[:3] == ["gh", "pr", "view"]])

    def test_status_cost_is_one_issues_read_per_repo(self):
        self.use(FakeGh(settings={"O/a": ENABLED, "O/b": ENABLED}, issues={}))
        org.status(CONFIG)
        # repos: gh repo list + 2 onboarding reads; issues: 2 repos + the plugin repo.
        self.assertEqual(_gh.call_counts()["rest"], 2 + 3)

    def test_counts_split_by_quota_and_skip_rate_limit_reads(self):
        calls = []
        self.use(lambda argv, cwd: (calls.append(argv), subprocess.CompletedProcess(argv, 0, "{}", ""))[1])
        _gh._call(["gh", "api", "repos/O/a/issues"])
        _gh._call(["gh", "api", "graphql", "-f", "query=x"])
        _gh._call(["gh", "pr", "list"])
        _gh.rate_limit()
        self.assertEqual(_gh.call_counts(), {"graphql": 2, "rest": 1, "other": 0, "total": 3})

    def test_count_calls_flag_adds_ghcalls_only_when_asked(self):
        self.use(ManyPrs(3))
        with mock.patch.object(org, "load_config", return_value=CONFIG):
            for flag in ([], ["--count-calls"]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(org.main([*flag, "prs"]), 0)
                self.assertEqual("ghCalls" in json.loads(out.getvalue()), bool(flag))

    def test_main_resets_the_counts_each_run(self):
        self.use(ManyPrs(3))
        totals = []
        with mock.patch.object(org, "load_config", return_value=CONFIG):
            for _ in range(2):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    org.main(["--count-calls", "prs"])
                totals.append(json.loads(out.getvalue())["ghCalls"]["total"])
        self.assertEqual(totals[0], totals[1])

    def test_status_and_needs_output_is_the_same_with_and_without_the_flag(self):
        self.use(FakeGh(issues={"O/addon": []}))
        with mock.patch.object(org, "load_config", return_value=CONFIG):
            for argv in (["status"], ["needs", "--repo", "O/addon", "--pr", "7"]):
                outs = []
                for flag in ([], ["--count-calls"]):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        org.main([*flag, *argv])
                    outs.append(json.loads(out.getvalue()))
                self.assertIn("ghCalls", outs[1])
                del outs[1]["ghCalls"]
                self.assertEqual(outs[0], outs[1])

    def test_a_rate_limit_stops_the_run_with_the_named_error(self):
        def limited(argv, cwd):
            return subprocess.CompletedProcess(
                argv, 1, "", "HTTP 403: API rate limit exceeded for user (https://api.github.com/x)"
            )

        self.use(limited)
        with mock.patch.object(org, "load_config", return_value=CONFIG):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(org.main(["prs"]), org.C.FAIL)
        self.assertIn("rate limit hit", err.getvalue())
        self.assertIn("rest", err.getvalue())

    def test_ghcalls_is_printed_on_stderr_when_a_rate_limit_stops_the_run(self):
        def limited(argv, cwd):
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 403: API rate limit exceeded for user (u)")

        self.use(limited)
        with mock.patch.object(org, "load_config", return_value=CONFIG):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(org.main(["--count-calls", "prs"]), org.C.FAIL)
        self.assertIn("rate limit hit", err.getvalue())
        self.assertIn('ghCalls: {"graphql": 1, "rest": 0', err.getvalue())


class NeedsTests(GhCase):
    def need(self, **kwargs) -> dict:
        self.use(**kwargs)
        [row] = org.needs(CONFIG, "O/addon", 7)
        return row

    def test_review_without_a_report(self):
        row = self.need()
        self.assertEqual((row["needs"], row["lastReport"], row["inGame"]), ("review", None, None))

    def test_someone_elses_report_does_not_count(self):
        self.assertEqual(self.need(comments=[report(login="other")])["needs"], "review")

    def test_review_when_the_report_is_for_an_older_head(self):
        row = self.need(comments=[report(OLD)])
        self.assertEqual(row["needs"], "review")
        self.assertEqual(row["lastReport"], {"sha": OLD, "verdict": "clean", "legacy": False})

    def test_review_when_the_report_at_head_is_incomplete(self):
        self.assertEqual(self.need(comments=[report(extra=" complete=no")])["needs"], "review")

    def test_address_on_a_changes_verdict(self):
        row = self.need(comments=[report(verdict="Changes needed")])
        self.assertEqual((row["needs"], row["dispatchable"]), ("address", True))

    def test_address_on_the_changes_label(self):
        row = self.need(comments=[report()], labels=[{"name": "review:changes"}])
        self.assertEqual(row["needs"], "address")

    def test_address_past_the_round_cap_or_on_a_fork_is_not_dispatchable(self):
        changes = report(verdict="Changes needed")
        rounds = [comment(f"<!-- wow-dev:address-comments round={n} -->\nx", cid=n + 1) for n in (1, 2)]
        self.assertFalse(self.need(comments=[changes, *rounds])["dispatchable"])
        self.assertFalse(self.need(comments=[changes], isCrossRepository=True)["dispatchable"])

    def test_address_on_an_unanswered_owner_command_over_a_clean_review(self):
        row = self.need(comments=[report(), comment("/address rename x", cid=2)])
        self.assertEqual((row["needs"], row["dispatchable"]), ("address", True))
        review_body = {"id": 9, "user": {"login": "me"}, "state": "COMMENTED", "body": "/address rename x",
                       "html_url": "u/9", "submitted_at": "2026-01-01T00:02:00Z"}  # fmt: skip
        self.assertEqual(self.need(comments=[report()], reviews=[review_body])["needs"], "address")

    def test_no_address_for_an_answered_command_or_another_persons(self):
        asked = comment("/address rename x", cid=2)
        answered = comment("<!-- wow-dev:address-comments round=1 done=yes -->\nx", cid=3)
        for comments in (
            [report(), asked, answered],
            [report(), comment("/address rename x", login="other", cid=2)],
            [report(), comment("please rename x", cid=2)],
        ):
            self.assertEqual(self.need(comments=comments, isDraft=False)["needs"], "none", comments)

    def test_last_round_says_whether_the_newest_round_ended(self):
        self.assertIsNone(self.need()["lastRound"])
        first = comment("<!-- wow-dev:address-comments round=1 done=no -->\nx", cid=2)
        self.assertEqual(self.need(comments=[first])["lastRound"], {"at": "2026-01-01T00:02:00Z", "ended": True})
        second = comment("<!-- wow-dev:address-comments round=2 -->\nx", cid=3)
        self.assertEqual(
            self.need(comments=[first, second])["lastRound"], {"at": "2026-01-01T00:03:00Z", "ended": False}
        )

    def test_no_address_session_while_a_review_is_in_progress(self):
        row = self.need(comments=[report(verdict="Changes needed")], labels=[{"name": "wow-dev:reviewing"}])
        self.assertEqual((row["needs"], row["dispatchable"]), ("address", False))

    def test_a_review_already_in_progress_is_not_dispatchable(self):
        placeholder = comment(f"<!-- wow-dev:review-pr:in-progress sha={HEAD} -->\nx")
        for running in ({"comments": [placeholder]}, {"labels": [{"name": "wow-dev:reviewing"}]}):
            row = self.need(**running)
            self.assertEqual((row["needs"], row["dispatchable"]), ("review", False), running)
            self.assertIn("already in progress", row["why"])

    def test_someone_elses_placeholder_does_not_block_a_review(self):
        placeholder = comment(f"<!-- wow-dev:review-pr:in-progress sha={HEAD} -->\nx", login="other")
        self.assertTrue(self.need(comments=[placeholder])["dispatchable"])

    def test_verify_while_the_in_game_status_is_pending(self):
        row = self.need(comments=[report()], statuses=[("wow-dev/in-game", "pending")])
        self.assertEqual(row["needs"], "verify")
        self.assertEqual(row["inGame"], {"sha": HEAD, "state": "pending"})

    def test_none_for_a_clean_green_draft_whose_in_game_check_failed(self):
        for state in ("failure", "error"):
            row = self.need(comments=[report()], statuses=[("wow-dev/review", "success"), ("wow-dev/in-game", state)])
            self.assertEqual(row["needs"], "none", state)
            self.assertIn("in-game check failed", row["why"])

    def test_ready_for_a_clean_green_draft(self):
        row = self.need(comments=[report()], statuses=[("wow-dev/review", "success")])
        self.assertEqual(row["needs"], "ready")

    def test_none_for_a_clean_draft_with_red_checks(self):
        row = self.need(comments=[report()], statuses=[("wow-dev/review", "success")], conclusion="failure")
        self.assertEqual(row["needs"], "none")
        self.assertIn("checks-red", row["why"])

    def test_none_for_a_clean_pr_that_is_not_a_draft(self):
        self.assertEqual(self.need(comments=[report()], isDraft=False)["needs"], "none")

    def test_a_v1_report_counts_by_its_short_sha(self):
        row = self.need(comments=[comment(f"## wow-dev review — {HEAD[:7]}\n\n### Verdict\n")])
        self.assertEqual(row["needs"], "none")
        self.assertEqual(row["lastReport"], {"sha": HEAD, "verdict": None, "legacy": True})
        stale = self.need(comments=[comment(f"## wow-dev review — {OLD[:7]}\n")])
        self.assertEqual((stale["needs"], stale["lastReport"]["legacy"]), ("review", True))

    def test_the_newest_report_wins(self):
        old = comment(f"## wow-dev review — {OLD[:7]}\n")
        self.assertFalse(self.need(comments=[old, report(cid=2)])["lastReport"]["legacy"])

    def test_bots_are_never_dispatchable_even_when_listed(self):
        for author in ({"login": "app/renovate", "is_bot": True}, {"login": "x[bot]"}):
            self.assertFalse(self.need(author=author)["dispatchable"], author)

    def test_an_unlisted_author_is_not_dispatchable(self):
        self.assertFalse(self.need(author={"login": "stranger"})["dispatchable"])


class StatusTests(GhCase):
    def test_groups_by_phase_across_onboarded_repos_and_the_plugin_repo(self):
        def issue(number, *labels, pr=False):
            row = {"number": number, "title": f"t{number}", "labels": [{"name": n} for n in labels]}
            return row | ({"pull_request": {}} if pr else {})

        self.use(
            issues={
                "O/addon": [issue(2, "phase:2"), issue(1, "phase:1", "v2", pr=True), issue(3, "v2")],
                org.plugin_repo(): [issue(9, "phase:1")],
            }
        )
        phases = org.status(CONFIG)["phases"]
        self.assertEqual(list(phases), ["phase:1", "phase:2"])
        self.assertEqual(
            [(i["repo"], i["number"], i["kind"]) for i in phases["phase:1"]],
            [("O/addon", 1, "pr"), (org.plugin_repo(), 9, "issue")],
        )


class TrackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="wow-dev-test-")
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = Path(tmp.name) / "wow-dev" / "sessions.json"

    def run_cli(self, *args: str) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = org.main(["track", *args])
            except SystemExit as exc:
                code = exc.code
        return code, json.loads(out.getvalue() or "{}")

    def add(self, session: str, number: int = 7) -> int:
        return self.run_cli(
            "add", "--session", session, "--repo", "O/addon", "--pr", str(number), "--kind", "review", "--sha", HEAD
        )[0]

    def states(self) -> list[tuple[str, str]]:
        return [(r["sessionId"], r["state"]) for r in self.run_cli("list")[1]["sessions"]]

    def test_add_refuse_duplicate_done_list_remove(self):
        self.assertEqual(self.states(), [])
        self.assertEqual(self.add("s1"), 0)
        self.assertEqual(self.add("s2"), 1)
        self.assertEqual(self.add("s3", 8), 0)
        self.assertEqual(self.states(), [("s1", "live"), ("s3", "live")])
        self.assertEqual(self.run_cli("done", "--session", "s1")[0], 0)
        self.assertEqual(self.add("s2"), 0)
        self.assertEqual(self.states(), [("s1", "done"), ("s3", "live"), ("s2", "live")])
        self.assertEqual(self.run_cli("remove", "--session", "s1")[0], 0)
        self.assertEqual(self.states(), [("s3", "live"), ("s2", "live")])

    def test_a_repo_name_in_another_case_is_the_same_pr(self):
        self.assertEqual(self.add("s1"), 0)
        code, _ = self.run_cli(
            "add", "--session", "s2", "--repo", "o/ADDON", "--pr", "7", "--kind", "review", "--sha", HEAD
        )
        self.assertEqual(code, 1)

    def test_an_unknown_session_fails(self):
        self.assertEqual(self.run_cli("done", "--session", "nope")[0], 1)

    def test_an_unreadable_file_is_not_overwritten(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(self.add("s1"), 1)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{")


class StatusQuotaTests(unittest.TestCase):
    def run_status(self, rate_proc):
        def runner(argv, cwd):
            if argv[:3] == ["gh", "api", "rate_limit"]:
                return rate_proc(argv)
            return subprocess.CompletedProcess(argv, 0, "[]", "")

        out = io.StringIO()
        with mock.patch.object(_gh, "RUNNER", runner), mock.patch.object(org, "load_config", return_value=CONFIG):
            with mock.patch.object(org, "status", wraps=org.status), contextlib.redirect_stdout(out):
                self.assertEqual(org.main(["status"]), 0)
        return json.loads(out.getvalue())

    def test_status_shows_graphql_and_rest_left_and_reset(self):
        rate = {"resources": {"graphql": {"limit": 5000, "remaining": 4000, "reset": 1800000000}, "core": {"limit": 5000, "remaining": 4900, "reset": 1800000100}}}
        data = self.run_status(lambda argv: subprocess.CompletedProcess(argv, 0, json.dumps(rate), ""))
        self.assertEqual(data["quota"]["graphql"], {"remaining": 4000, "limit": 5000, "resetAt": "2027-01-15T08:00:00Z"})
        self.assertEqual(data["quota"]["rest"]["remaining"], 4900)
        self.assertIn("phases", data)

    def test_malformed_rate_rows_give_null_quota(self):
        good = {"limit": 5000, "remaining": 1, "reset": 1800000000}
        for graphql in ({"limit": 5000, "reset": 1}, "x", {**good, "remaining": "5"}, {**good, "reset": None}):
            rate = {"resources": {"graphql": graphql, "core": good}}
            data = self.run_status(lambda argv: subprocess.CompletedProcess(argv, 0, json.dumps(rate), ""))
            self.assertIsNone(data["quota"])
            self.assertIn("phases", data)

    def test_unreadable_quota_keeps_status_output(self):
        data = self.run_status(lambda argv: subprocess.CompletedProcess(argv, 1, "", "boom"))
        self.assertIsNone(data["quota"])
        self.assertEqual(data["phases"], {})


class QuotaTests(unittest.TestCase):
    def cli(self, remaining: int, *args: str) -> tuple[int, dict, str]:
        rate = {"resources": {"graphql": {"limit": 5000, "remaining": remaining, "reset": 1800000000}}}

        def runner(argv, cwd):
            return subprocess.CompletedProcess(argv, 0, json.dumps(rate), "")

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(_gh, "RUNNER", runner):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = org.main(["quota", *args])
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_floor_grows_with_live_sessions(self):
        code, data, _ = self.cli(1000, "--live", "2")
        self.assertEqual((code, data["floor"], data["ok"]), (0, 950, True))
        code, data, err = self.cli(949, "--live", "2")
        self.assertEqual((code, data["ok"]), (1, False))
        self.assertIn("2027-01-15T08:00:00Z", err)

    def test_unreadable_rate_limit_fails(self):
        def runner(argv, cwd):
            return subprocess.CompletedProcess(argv, 1, "", "boom")

        with mock.patch.object(_gh, "RUNNER", runner), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(org.main(["quota"]), 1)


if __name__ == "__main__":
    unittest.main()
