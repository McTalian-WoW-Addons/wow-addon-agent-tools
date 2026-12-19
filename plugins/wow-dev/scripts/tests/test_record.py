"""Tests for ``verify.py record``: grading, the sticky comment and the PR writes, on a fake gh."""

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

from _helpers import fixture_repo
import _gh
import _markers
import review
import verify

SHA = "0123456789abcdef0123456789abcdef01234567"
NEW = "f" * 40
BUILD = "v1.0.0-2-g0123456"
SINCE = "2026-01-01T00:00:00Z"
CASES = ["Items: arrow shown"]


class FakeGitHub:
    """A stateful ``_gh.RUNNER``: one PR's head, body, labels, comments and statuses."""

    def __init__(self):
        self.head = SHA
        self.body = "## Summary\r\n\r\nText."
        self.labels: list[str] = []
        self.comments: dict[int, dict] = {}
        self.statuses: dict[str, dict] = {}
        self.writes: list[str] = []
        self.fail_status = False
        self.me = "me"

    def add_comment(self, login: str, body: str) -> dict:
        cid = len(self.comments) + 1
        self.comments[cid] = {
            "id": cid, "user": {"login": login}, "body": body, "html_url": f"https://example.test/c/{cid}",
            "created_at": f"2026-01-01T00:00:0{cid}Z", "updated_at": "2026-01-01T00:00:00Z",
        }  # fmt: skip
        return self.comments[cid]

    def __call__(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
        out = "{}"
        if argv[:3] == ["gh", "api", "user"]:
            out = f"{self.me}\n"
        elif argv[:3] == ["gh", "api", "--paginate"] and argv[3].endswith("/comments"):
            out = json.dumps(list(self.comments.values()))
        elif argv[:3] == ["gh", "api", "--paginate"] and argv[3].endswith("/status"):
            sha = argv[3].split("/")[-2]
            out = json.dumps({"statuses": [self.statuses[sha]] if sha in self.statuses else []})
        elif argv[:3] == ["gh", "api", "-X"] and "/statuses/" in argv[4] and self.fail_status:
            return subprocess.CompletedProcess(argv, 1, "", "gh: Bad Gateway (HTTP 502)")
        elif argv[:3] == ["gh", "api", "-X"] and "/statuses/" in argv[4]:
            fields = dict(a.split("=", 1) for a in argv[5:] if "=" in a)
            self.statuses[argv[4].rsplit("/", 1)[1]] = fields
            self.writes.append("status")
        elif argv[:3] == ["gh", "api", "-X"]:
            body = Path(argv[6].removeprefix("body=@")).read_text(encoding="utf-8")
            if argv[3] == "POST":
                made = self.add_comment(self.me, body)
            else:
                made = self.comments[int(argv[4].rsplit("/", 1)[1])]
                made["body"] = body
            self.writes.append(f"{argv[3]} comment")
            out = json.dumps(made)
        elif argv[:3] == ["gh", "pr", "view"]:
            out = json.dumps({
                "number": 7, "title": "t", "body": self.body, "isDraft": True, "headRefOid": self.head,
                "headRefName": "f", "baseRefName": "main", "url": "u",
                "labels": [{"name": n} for n in self.labels],
            })  # fmt: skip
        elif argv[:3] == ["gh", "pr", "edit"] and argv[4] == "--body-file":
            self.body = Path(argv[5]).read_bytes().decode("utf-8")
            self.writes.append("body")
        elif argv[:3] == ["gh", "pr", "edit"]:
            if argv[4] == "--add-label":
                self.labels += argv[5].split(",")
            else:
                self.labels.remove(argv[5])
        elif argv[:3] != ["gh", "label", "create"] and "/labels/" not in argv[2]:
            raise AssertionError(f"unexpected gh call: {argv}")
        return subprocess.CompletedProcess(argv, 0, out, "")


def scenario(sid: str = "S1", kind: str = "scripted", flavors=("retail",)) -> dict:
    s = {"id": sid, "title": f"title {sid}", "kind": kind, "flavors": list(flavors), "tags": ["items"]}
    if kind == "scripted":
        s.update(suite="Verify", cases=CASES)
    elif kind == "proposed":
        s["suggestedStep"] = {"name": "n", "assertions": ["Items: x"]}
    else:
        s.update(steps=["Look"], reason="appearance")
    return s


def plan(*scenarios: dict, sha: str = SHA, optional=()) -> dict:
    scenarios = list(scenarios) or [scenario()]
    names = dict.fromkeys(n for s in scenarios for n in s["flavors"])
    return {
        "schema": 1, "repo": "o/r", "pr": 7, "sha": sha, "suite": "Verify", "alsoRead": [],
        "command": {"base": "/a verify", "endsWith": "reload-click"},
        "flavors": [{"name": n, "required": n not in optional, "why": "", "words": "all"} for n in names],
        "scenarios": scenarios,
    }  # fmt: skip


def row(the_plan: dict, flavor: str = "retail", status: str = "pass", build: str = BUILD, **over) -> dict:
    """A ``deck.py check`` flavor row: scripted scenarios get *status*, the rest ``manual``."""
    graded = []
    for s in the_plan["scenarios"]:
        if flavor not in s["flavors"]:
            continue
        if s["kind"] != "scripted":
            graded.append({"id": s["id"], "status": "manual", "cases": []})
            continue
        ok = {"pass": True, "fail": False}.get(status)
        graded.append({"id": s["id"], "suite": s["suite"], "status": status, "cases": [{"name": n, "ok": ok} for n in s["cases"]]})
    suite = {"successes": 1, "failures": 0, "status": "pass"}
    ok = status == "pass"
    out = {
        "flavor": flavor, "installedVersion": build, "suites": {"Verify": suite}, "scenarios": graded,
        "bugs": 0, "ok": ok, "reasons": [] if ok else [f"scenario S1: {status}"],
    }  # fmt: skip
    return {**out, **over}


def answer(sid: str, value: str = "pass", flavor: str = "retail", note: str = "") -> dict:
    return {"scenario": sid, "flavor": flavor, "answer": value, "note": note}


class RecordCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = fixture_repo("verify", commits=[{"message": "chore: init"}])
        cls.addClassCleanup(shutil.rmtree, cls.root, ignore_errors=True)

    def setUp(self):
        self.gh = FakeGitHub()
        patcher = mock.patch.object(_gh, "RUNNER", self.gh)
        patcher.start()
        self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory(prefix="wow-dev-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.files = 0

    def file(self, data: object) -> str:
        self.files += 1
        path = self.tmp / f"{self.files}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def run_record(self, the_plan: dict, *rows: dict, answers=None, sha: str = SHA, flags=(), check=None):
        check = check or {"pr": 7, "sha": sha, "since": SINCE, "flavors": list(rows)}
        argv = ["record", "--pr", "7", "--sha", sha, "--plan", self.file(the_plan), "--check", self.file(check)]
        if answers is not None:
            argv += ["--eyeball", self.file({"pr": 7, "sha": sha, "answers": answers})]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = verify.main([*argv, *flags, "--root", str(self.root)])
            except SystemExit as exc:
                code = exc.code
        return code, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def recorded(self, the_plan: dict, *rows: dict, **kwargs) -> dict:
        code, result, err = self.run_record(the_plan, *rows, **kwargs)
        self.assertEqual(code, 0, err)
        return result

    def comment(self) -> str:
        return self.gh.comments[1]["body"]

    def records(self) -> list[dict]:
        return _markers.parse_json(self.comment(), "verify-result")["records"]


class WriteTests(RecordCase):
    def test_first_record_writes_comment_status_label_and_link(self):
        self.gh.labels = ["verify:needed"]
        p = plan()
        result = self.recorded(p, row(p))
        self.assertEqual(
            result,
            {
                "commentUrl": "https://example.test/c/1",
                "state": "success",
                "status": {"context": "wow-dev/in-game", "state": "success"},
                "labels": {"add": ["verify:passed"], "remove": ["verify:needed"]},
                "bodyLinkUpdated": True,
            },
        )
        self.assertEqual(self.comment().splitlines()[0], "<!-- wow-dev:verify -->")
        self.assertIn("| retail | v1.0.0-2-g0123456 | Verify 1/0 | 1/1 | 0 | 0 | — | pass |", self.comment())
        self.assertEqual(self.gh.statuses[SHA]["target_url"], "https://example.test/c/1")
        self.assertEqual(self.gh.labels, ["verify:passed"])
        self.assertEqual(
            self.gh.body,
            "## Summary\r\n\r\nText.\n\nIn-game verification: https://example.test/c/1 <!-- wow-dev:verify-link -->\n",
        )

    def test_a_second_run_updates_in_place_and_leaves_the_body(self):
        p = plan()
        self.recorded(p, row(p))
        body = self.gh.body
        result = self.recorded(p, row(p, status="fail"))
        self.assertEqual(len(self.gh.comments), 1)
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(result["labels"], {"add": ["verify:failed"], "remove": ["verify:passed"]})
        self.assertFalse(result["bodyLinkUpdated"])
        self.assertEqual(self.gh.body, body)

    def test_a_quoted_marker_in_a_fence_is_not_the_link(self):
        self.gh.body = "```\nx <!-- wow-dev:verify-link -->\n```"
        p = plan()
        self.assertTrue(self.recorded(p, row(p))["bodyLinkUpdated"])

    def test_a_link_to_a_deleted_comment_is_rewritten_in_place(self):
        quoted = "```\r\nIn-game verification: https://example.test/q <!-- wow-dev:verify-link -->\r\n```"
        stale = "In-game verification: https://example.test/c/9 <!-- wow-dev:verify-link -->"
        self.gh.body = f"{quoted}\r\n{stale}\r\n\r\nAfter."
        p = plan()
        self.assertTrue(self.recorded(p, row(p))["bodyLinkUpdated"])
        self.assertEqual(self.gh.body, f"{quoted}\r\n{stale}\r\n\r\nAfter.".replace("c/9", "c/1"))

    def test_an_unclosed_fence_gets_one_visible_link(self):
        self.gh.body = "Text\n\n```\nnever closed"
        p = plan()
        self.assertTrue(self.recorded(p, row(p))["bodyLinkUpdated"])
        self.assertFalse(self.recorded(p, row(p))["bodyLinkUpdated"])
        self.assertEqual(
            self.gh.body,
            "In-game verification: https://example.test/c/1 <!-- wow-dev:verify-link -->\n\n"
            "Text\n\n```\nnever closed",
        )

    def test_an_earlier_commit_folds_into_details(self):
        p = plan()
        self.recorded(p, row(p))
        self.gh.head = NEW
        newer = plan(sha=NEW)
        self.recorded(newer, row(newer, build="v1.0.0-3-gfffffff"), sha=NEW)
        self.assertEqual([r["sha"] for r in self.records()], [NEW, SHA])
        self.assertIn("## In-game verification — fffffff: verified", self.comment())
        self.assertIn("<details><summary>0123456 — verified</summary>", self.comment())

    def test_a_stranger_with_the_sentinel_is_not_the_record(self):
        self.gh.add_comment("stranger", "<!-- wow-dev:verify -->\nforged")
        p = plan()
        self.assertEqual(self.recorded(p, row(p))["commentUrl"], "https://example.test/c/2")
        self.assertEqual(self.gh.comments[1]["body"], "<!-- wow-dev:verify -->\nforged")

    def test_an_unreadable_record_is_not_overwritten(self):
        self.gh.add_comment("me", "<!-- wow-dev:verify -->\nedited by hand")
        p = plan()
        code, _, err = self.run_record(p, row(p))
        self.assertEqual(code, 1, err)
        self.assertEqual(self.gh.writes, [])

    def test_a_review_keeps_every_recorded_state(self):
        for status in ("pass", "fail", "missing"):
            p = plan()
            state = self.recorded(p, row(p, status=status))["state"]
            self.assertEqual(review._recorded_in_game(SHA), state)

    def test_a_note_cannot_close_the_hidden_block(self):
        p = plan(scenario("S1", "eyeball"))
        self.recorded(p, row(p), answers=[answer("S1", note="a --> b | <x>")])
        self.assertEqual(self.records()[0]["flavors"][0]["scenarios"][0]["note"], "a -> b | <x>")
        self.assertIn("a -> b \\| &lt;x>", self.comment())


class AccountTests(RecordCase):
    def test_a_commit_another_account_recorded_is_refused(self):
        p = plan(scenario(flavors=("retail", "classic_era")))
        self.recorded(p, row(p, status="fail"))
        self.gh.me = "other"
        writes = list(self.gh.writes)
        code, _, err = self.run_record(p, row(p, "classic_era"))
        self.assertEqual(code, 1, err)
        self.assertIn("recorded by me", err)
        self.assertEqual(self.gh.writes, writes)


class PartialWriteTests(RecordCase):
    def test_a_failed_status_says_what_was_written(self):
        p = plan()
        self.recorded(p, row(p))
        self.gh.fail_status = True
        code, _, err = self.run_record(p, row(p, status="fail"))
        self.assertEqual(code, 1)
        self.assertIn("HTTP 502", err)
        self.assertIn("written: comment; not written: status, labels, body link", err)
        self.assertIn("run the same command again", err)


class SizeCapTests(RecordCase):
    OLD = "a" * 40
    MID = "b" * 40

    def big(self, sha: str, size: int, **kwargs) -> None:
        """Record *sha* with a note of *size* characters, which the comment holds twice."""
        p = plan(scenario("S1", "eyeball"), sha=sha)
        checks = row(p, build=f"v1-g{sha[:7]}")
        note = [answer("S1", note="x" * size)]
        self.recorded(p, checks, sha=sha, answers=note, **kwargs)

    def test_older_records_are_dropped_oldest_first(self):
        for sha in (self.OLD, self.MID, NEW):
            self.gh.head = sha
            self.big(sha, 12000)
        self.assertEqual([r["sha"] for r in self.records()], [NEW, self.MID])
        self.assertLessEqual(len(self.comment()), 65536)

    def test_the_head_record_is_never_dropped(self):
        self.gh.head = NEW
        self.big(NEW, 20000)
        p = plan(scenario("S1", "eyeball"))
        writes = list(self.gh.writes)
        code, _, err = self.run_record(
            p, row(p), answers=[answer("S1", note="x" * 20000)], flags=["--allow-old"]
        )
        self.assertEqual(code, 1, err)
        self.assertIn("too long", err)
        self.assertEqual(self.gh.writes, writes)
        self.assertEqual([r["sha"] for r in self.records()], [NEW])


class HeadTests(RecordCase):
    def test_an_older_commit_is_refused(self):
        self.gh.head = NEW
        p = plan()
        code, _, err = self.run_record(p, row(p))
        self.assertEqual(code, 2, err)
        self.assertEqual(self.gh.writes, [])

    def test_allow_old_records_without_touching_labels(self):
        self.gh.head = NEW
        self.gh.labels = ["verify:needed"]
        p = plan()
        result = self.recorded(p, row(p), flags=["--allow-old"])
        self.assertEqual(result["labels"], {"add": [], "remove": []})
        self.assertEqual(self.gh.labels, ["verify:needed"])
        self.assertIn(SHA, self.gh.statuses)
        self.assertIn("**Stale:** the head is now fffffff", self.comment())

    def test_the_head_record_stays_on_top(self):
        self.gh.head = NEW
        newer = plan(sha=NEW)
        self.recorded(newer, row(newer, build="x-gfffffff"), sha=NEW)
        p = plan()
        self.recorded(p, row(p), flags=["--allow-old"])
        self.assertEqual([r["sha"] for r in self.records()], [NEW, SHA])


class StateTests(RecordCase):
    def state(self, the_plan: dict, *rows: dict, **kwargs) -> str:
        return self.recorded(the_plan, *rows, **kwargs)["state"]

    def test_scripted_results(self):
        p = plan()
        for status, state in (("fail", "failure"), ("missing", "pending"), ("skipped", "pending")):
            self.gh.comments.clear()
            self.assertEqual(self.state(p, row(p, status=status)), state, status)

    def test_a_failed_suite_or_an_addon_error_fails(self):
        p = plan()
        bad = {"successes": 0, "failures": 1, "status": "fail"}
        self.assertEqual(self.state(p, row(p, suites={"Verify": bad}, ok=False)), "failure")
        self.assertEqual(self.state(p, row(p, bugs=2, ok=False)), "failure")

    def test_a_check_that_is_not_ok_never_passes(self):
        p = plan()
        self.assertEqual(self.state(p, row(p, bugs=None, ok=False)), "pending")
        self.assertIn("not checked", self.comment())

    def test_another_build_counts_neither_way(self):
        p = plan()
        old = row(p, status="fail", build="v1.0.0-1-gaaaaaaa", bugs=3)
        self.assertEqual(self.state(p, old), "pending")
        self.assertIn("(not this commit)", self.comment())

    def test_unanswered_ungraded_kinds_are_not_verified(self):
        for kind in ("eyeball", "manual", "proposed"):
            self.gh.comments.clear()
            p = plan(scenario("S1", kind))
            self.assertEqual(self.state(p, row(p)), "pending", kind)
            self.assertIn(f"| S1 | title S1 | {kind} | retail | not verified | no answer |", self.comment())
            self.assertNotIn("| pass", self.comment())

    def test_answers(self):
        p = plan(scenario(), scenario("S2", "manual"))
        for value, state in (("pass", "success"), ("fail", "failure"), ("not-checked", "pending")):
            self.gh.comments.clear()
            self.assertEqual(self.state(p, row(p), answers=[answer("S2", value)]), state, value)

    def test_hand_only_pass_is_labelled_so(self):
        p = plan(scenario("S1", "proposed"))
        self.assertEqual(self.state(p, row(p), answers=[answer("S1")]), "success")
        self.assertIn("| 1/1 pass | pass (by hand only) |", self.comment())
        self.assertIn("pass (owner's answer)", self.comment())

    def test_every_required_flavor_is_needed(self):
        p = plan(scenario(flavors=("retail", "classic_era")))
        self.assertEqual(self.state(p, row(p)), "pending")
        self.assertIn("| classic_era | — | — | — | — | — | — | not verified |", self.comment())

    def test_a_later_run_adds_a_flavor_and_keeps_the_first(self):
        p = plan(scenario(flavors=("retail", "classic_era")))
        self.state(p, row(p, status="fail"))
        self.assertEqual(self.state(p, row(p, "classic_era")), "failure")
        self.assertEqual(self.state(p, row(p)), "success")

    def test_results_for_other_scenarios_are_dropped(self):
        p = plan(scenario(flavors=("retail", "classic_era")))
        self.state(p, row(p))
        changed = plan({**scenario("S9", flavors=("retail", "classic_era")), "cases": ["Items: other"]})
        self.assertEqual(self.state(changed, row(changed, "classic_era")), "pending")

    def test_a_check_of_other_cases_does_not_pass(self):
        p = plan()
        other = row(p)
        other["scenarios"][0]["cases"] = [{"name": "Items: other", "ok": True}]
        self.assertEqual(self.state(p, other), "pending")

    def test_a_check_of_another_suite_does_not_pass(self):
        p = plan()
        other = row(p)
        other["scenarios"][0]["suite"] = "Other"
        self.assertEqual(self.state(p, other), "pending")

    def test_an_optional_flavor_does_not_block_but_can_fail(self):
        p = plan(scenario(flavors=("retail", "classic_era")), optional=("classic_era",))
        self.assertEqual(self.state(p, row(p), row(p, "classic_era", "skipped", ok=True)), "success")
        self.assertEqual(self.records()[0]["flavors"][1]["result"], "unverified")
        self.assertEqual(self.state(p, row(p, "classic_era", "fail")), "failure")

    def test_nothing_required_is_never_success(self):
        p = plan(optional=("retail",))
        self.assertEqual(self.state(p, row(p)), "pending")


class KeptTests(RecordCase):
    """A failure or hand answer is not lost to a run that did not observe it."""

    def after(self, first: dict, second: dict, **kwargs) -> str:
        p = self.plan
        self.recorded(p, first, answers=kwargs.pop("answers", None))
        return self.recorded(p, second, **kwargs)["state"]

    def setUp(self):
        super().setUp()
        self.plan = plan()

    def test_a_check_of_another_build_keeps_the_failure(self):
        p = self.plan
        other = row(p, build="v1-g9999999")
        self.assertEqual(self.after(row(p, status="fail"), other), "failure")
        self.assertEqual(self.gh.labels, ["verify:failed"])

    def test_a_rerun_that_skips_the_case_keeps_the_failure(self):
        p = self.plan
        self.assertEqual(self.after(row(p, status="fail"), row(p, status="not-run")), "failure")

    def test_an_errorless_but_incomplete_rerun_keeps_the_errors(self):
        p = self.plan
        first = row(p, bugs=2, ok=False)
        self.assertEqual(self.after(first, row(p, status="not-run")), "failure")
        self.assertEqual(self.after(first, row(p, bugs=None, ok=False)), "failure")

    def test_a_good_retry_clears_the_failure(self):
        p = self.plan
        bad = {"successes": 0, "failures": 1, "status": "fail"}
        first = row(p, status="fail", suites={"Verify": bad}, bugs=2)
        self.assertEqual(self.after(first, row(p)), "success")

    def test_a_rerun_without_answers_keeps_them(self):
        self.plan = p = plan(scenario(), scenario("S2", "manual"))
        for value, state in (("fail", "failure"), ("pass", "success")):
            self.gh.comments.clear()
            self.assertEqual(self.after(row(p), row(p), answers=[answer("S2", value)]), state)

    def test_a_later_check_file_of_another_build_keeps_the_failure(self):
        p = self.plan
        checks = [{"pr": 7, "sha": SHA, "since": SINCE, "flavors": [r]}
                  for r in (row(p, status="fail"), row(p, build="v1-g9999999"))]  # fmt: skip
        result = self.recorded(p, check=checks[0], flags=["--check", self.file(checks[1])])
        self.assertEqual(result["state"], "failure")

    def test_a_new_plan_keeps_a_failure_it_did_not_observe(self):
        p = plan(scenario(flavors=("retail", "classic_era")))
        self.recorded(p, row(p, status="fail"))
        changed = plan({**scenario("S9", flavors=("retail", "classic_era")), "cases": ["Items: other"]})
        self.assertEqual(self.recorded(changed, row(changed, "classic_era"))["state"], "failure")
        # The same flavor, run for the new scenarios only.
        self.assertEqual(self.recorded(changed, row(changed))["state"], "failure")


    def test_notes_after_a_new_plan_do_not_blame_the_build(self):
        p = plan(scenario(flavors=("retail", "classic_era")))
        self.recorded(p, row(p), row(p, "classic_era", build="v1-g9999999"))
        both = ("retail", "classic_era")
        changed = plan(scenario(flavors=both), scenario("S2", "manual", flavors=both))
        self.recorded(changed, row(changed))
        self.recorded(changed, row(changed))
        retail, classic = self.records()[0]["flavors"]
        self.assertEqual(retail["scenarios"][1]["note"], "no answer")
        self.assertEqual(classic["build"], "v1-g9999999")
        self.recorded(p, row(p, "classic_era", build="v1-g9999999"))
        changed_again = plan(scenario(flavors=both), scenario("S3", "eyeball", flavors=both))
        self.recorded(changed_again, row(changed_again, "classic_era", build="v1-g9999999"))
        self.assertEqual(self.records()[0]["flavors"][0]["scenarios"][1]["note"], "not observed")


class InputTests(RecordCase):
    def refused(self, message: str, the_plan: dict, *rows: dict, **kwargs):
        code, _, err = self.run_record(the_plan, *rows, **kwargs)
        self.assertEqual(code, 2, err)
        self.assertIn(message, err)
        self.assertEqual(self.gh.writes, [])

    def test_check_files(self):
        p = plan()
        good = {"pr": 7, "sha": SHA, "since": SINCE, "flavors": [row(p)]}
        for change, message in (
            ({"pr": 8}, "grades PR #8"),
            ({"sha": NEW}, "grades PR #7 at"),
            ({"since": None}, "without --since"),
            ({"flavors": [{}]}, "not the output"),
            ({"flavors": []}, "graded no flavor"),
        ):
            self.refused(message, p, check={**good, **change})
        self.assertEqual(self.run_record(p, check={**good, "sha": SHA[:7]})[0], 0)

    def test_plan_for_another_commit_or_without_scenarios(self):
        self.refused("--plan is for PR #7", plan(sha=NEW), row(plan()))
        empty = {**plan(), "scenarios": [], "flavors": []}
        self.refused("nothing to record", empty, row(plan()))

    def test_answers_that_could_not_apply(self):
        p = plan(scenario(), scenario("S2", "eyeball", flavors=("retail", "classic_era")))
        for given, message in (
            (answer("S1"), "is scripted"),
            (answer("S9"), "no scenario S9"),
            (answer("S2", "yes"), "answer must be"),
            (answer("S2", flavor="classic_era"), "no --check graded classic_era"),
        ):
            self.refused(message, p, row(p), answers=[given])

    def test_a_repeated_answer_is_refused(self):
        p = plan(scenario("S2", "eyeball"))
        self.refused("answered twice", p, row(p), answers=[answer("S2", "fail"), answer("S2")])
        second = self.file({"pr": 7, "sha": SHA, "answers": [answer("S2")]})
        self.refused("answered twice", p, row(p), answers=[answer("S2", "fail")], flags=["--eyeball", second])

    def test_answers_name_their_pr_and_commit(self):
        p = plan(scenario("S2", "eyeball"))
        good = {"pr": 7, "sha": SHA, "answers": [answer("S2")]}
        for data, message in (
            ({**good, "sha": NEW}, "answers PR #7 at fffffff"),
            ({**good, "pr": 8}, "answers PR #8"),
            (good["answers"], "must hold"),
        ):
            self.refused(message, p, row(p), flags=["--eyeball", self.file(data)])


class PostTests(RecordCase):
    def run_verify(self, *argv: str) -> dict:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(verify.main([*argv, "--root", str(self.root)]), 0, err.getvalue())
        return json.loads(out.getvalue())

    def post(self, the_plan: dict | None = None) -> dict:
        args = [] if the_plan is None else ["--plan", self.file(the_plan)]
        return self.run_verify("post", "--pr", "7", *args)

    def show(self) -> dict:
        return self.run_verify("show", "--pr", "7")

    def test_a_plan_creates_one_comment_that_a_second_post_edits(self):
        self.assertEqual(self.post(plan())["commentUrl"], "https://example.test/c/1")
        self.post(plan())
        self.assertEqual(self.gh.writes, ["POST comment", "PATCH comment"])
        self.assertIn(f"## In-game verification — {SHA[:7]}: not verified\n", self.comment())
        self.assertIn("| S1 | title S1 | scripted |", self.comment())
        self.assertEqual(self.records(), [])
        self.assertEqual(verify.extract(7)[0]["sha"], SHA)
        self.assertFalse(self.show()["verified"])

    def test_results_keep_the_plan(self):
        self.post(plan())
        self.recorded(plan(), row(plan()))
        self.assertEqual(verify.extract(7)[0]["sha"], SHA)
        shown = self.show()
        self.assertEqual((shown["verified"], shown["stale"], shown["state"]), (True, False, "success"))
        self.assertEqual(shown["flavors"], [{"flavor": "retail", "result": "pass"}])

    def test_a_moved_head_is_stale(self):
        self.recorded(plan(), row(plan()))
        self.gh.head = NEW
        self.assertTrue(self.post()["stale"])
        self.assertIn("(stale)", self.comment())
        self.assertIn(f"**Stale:** the head is now {NEW[:7]}", self.comment())
        shown = self.show()
        self.assertEqual((shown["verified"], shown["stale"], shown["state"]), (False, True, None))

    def test_an_older_plan_does_not_replace_the_heads(self):
        self.gh.head = NEW
        self.post(plan(sha=NEW))
        self.post(plan())
        self.assertEqual(verify.extract(7)[0]["sha"], NEW)

    def test_a_plan_that_requires_more_reopens_the_record(self):
        self.recorded(plan(), row(plan()))
        self.post(plan(scenario(), scenario("S2", "eyeball", flavors=("classic",))))
        self.assertEqual(self.records()[0]["state"], "pending")

    def test_nothing_to_check_creates_no_comment(self):
        empty = plan() | {"scenarios": [], "flavors": []}
        self.assertIsNone(self.post(empty)["commentUrl"])
        self.assertIsNone(self.post()["commentUrl"])
        self.assertEqual(self.gh.writes, [])

    def test_another_users_look_alike_is_neither_read_nor_edited(self):
        self.recorded(plan(), row(plan()))
        forged = self.comment()
        self.gh.comments.clear()
        self.gh.statuses.clear()
        self.gh.add_comment("other", forged)
        self.assertEqual((self.show()["commentUrl"], self.show()["verified"]), (None, False))
        self.assertIsNone(verify.recorded_status(7, SHA))
        self.assertEqual(self.post(plan())["commentUrl"], "https://example.test/c/2")
        self.assertEqual(self.gh.comments[1]["body"], forged)

    def review_comment(self, sha: str) -> None:
        self.gh.add_comment(
            "me",
            "<!-- wow-dev:review-pr -->\n> **Clean — needs in-game check**\n"
            f"<!-- wow-dev:reviewed sha={sha} mode=full since=- -->\n",
        )

    def reworded(self) -> dict:
        p = plan(scenario("S1", "eyeball"))
        p["scenarios"][0]["steps"] = ["Look again"]
        return p

    def test_a_reworded_plan_holds_the_pass_for_the_plan_that_matches(self):
        first = plan(scenario("S1", "eyeball"))
        self.recorded(first, row(first), answers=[answer("S1", note="seen")])
        self.post(self.reworded())
        self.assertEqual(self.records()[0]["state"], "pending")
        self.assertEqual(self.gh.statuses[SHA]["state"], "pending")
        self.assertIn("verify:needed", self.gh.labels)
        self.assertNotIn("seen", self.comment().split("<!-- wow-dev:verify-result")[0])
        self.post(self.reworded())
        self.post(first)
        record = self.records()[0]
        self.assertEqual(record["state"], "success")
        self.assertEqual([(s["result"], s["note"]) for s in record["flavors"][0]["scenarios"]], [("pass", "seen")])
        self.assertEqual(self.gh.statuses[SHA]["state"], "success")

    def test_the_same_plan_keeps_notes_and_skips(self):
        p = plan(scenario(), scenario("S2", "eyeball"))
        self.recorded(p, row(p, status="skipped"), answers=[answer("S2", "not-checked", note="later")])
        before = self.records()[0]["flavors"][0]["scenarios"]
        self.post(p)
        self.assertEqual(self.records()[0]["flavors"][0]["scenarios"], before)

    def test_a_rerun_repairs_a_status_write_that_failed(self):
        self.recorded(plan(), row(plan()))
        argv = ["post", "--pr", "7", "--plan", self.file(self.reworded()), "--root", str(self.root)]
        self.gh.fail_status = True
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(verify.main(argv), 1)
        self.assertEqual(self.gh.statuses[SHA]["state"], "success")
        self.gh.fail_status = False
        self.post(self.reworded())
        self.assertEqual(self.gh.statuses[SHA]["state"], "pending")

    def test_a_plan_that_requires_no_flavor_leaves_no_success(self):
        self.recorded(plan(), row(plan()))
        self.post(plan(optional=("retail",)))
        self.assertEqual(self.gh.statuses[SHA]["state"], "pending")
        self.assertIn("no flavor is required", self.gh.statuses[SHA]["description"])
        self.assertNotIn("verify:passed", self.gh.labels)

    def twins(self, *ids: str) -> dict:
        return plan(*(scenario(i, "eyeball") for i in ids or ("S1", "S2")))

    def results(self) -> list[tuple]:
        return [(s["id"], s["result"]) for s in self.records()[0]["flavors"][0]["scenarios"]]

    def test_a_pass_is_not_copied_to_an_identical_scenario(self):
        for answered, other in (("S2", "S1"), ("S1", "S2")):
            with self.subTest(answered=answered):
                self.gh.comments.clear()
                p = self.twins()
                self.recorded(p, row(p), answers=[answer(answered)])
                want = sorted([(answered, "pass"), (other, "unverified")])
                for again in (lambda: self.post(p), lambda: self.recorded(p, row(p))):
                    again()
                    self.assertEqual(self.results(), want)
                    self.assertEqual(self.records()[0]["state"], "pending")

    def test_identical_scenarios_under_new_ids_are_left_unanswered(self):
        self.recorded(self.twins(), row(self.twins()), answers=[answer("S2")])
        self.post(self.twins("S3", "S4"))
        self.assertEqual(self.results(), [("S3", "unverified"), ("S4", "unverified")])
        self.post(self.twins())
        self.assertEqual(self.results(), [("S1", "unverified"), ("S2", "pass")])

    def test_a_replaced_failure_is_cleared_once_every_current_check_passes(self):
        self.recorded(self.twins(), row(self.twins()), answers=[answer("S1", "fail"), answer("S2")])
        self.post(self.twins("S3", "S4"))
        self.assertEqual(self.records()[0]["state"], "failure")
        self.assertEqual(self.results(), [("S3", "unverified"), ("S4", "unverified"), ("S1", "fail")])
        later = self.twins("S3", "S4")
        self.recorded(later, row(later), answers=[answer("S3"), answer("S4")])
        self.assertEqual(self.results(), [("S3", "pass"), ("S4", "pass")])
        self.assertEqual(self.records()[0]["state"], "success")
        self.post(self.twins("S3", "S4"))
        self.assertEqual(self.records()[0]["state"], "success")
        self.post(self.twins())
        self.assertEqual(self.results(), [("S1", "fail"), ("S2", "pass")])
        self.assertEqual(self.records()[0]["state"], "failure")

    def test_a_held_failure_is_not_revived_by_a_rename(self):
        self.recorded(self.twins(), row(self.twins()), answers=[answer("S1", "fail"), answer("S2")])
        later = self.twins("S3", "S4")
        self.recorded(later, row(later), answers=[answer("S3"), answer("S4")])
        self.assertEqual(self.records()[0]["state"], "success")
        for names in (("S5", "S6"), ("S7", "S8")):
            self.post(self.twins(*names))
            self.assertEqual(self.results(), [(n, "unverified") for n in names])
            self.assertEqual(self.records()[0]["state"], "pending")
            self.assertEqual(self.gh.statuses[SHA]["state"], "pending")
        self.post(self.twins())
        self.assertEqual(self.results(), [("S1", "fail"), ("S2", "pass")])

    def test_a_replaced_failure_stays_while_a_current_check_is_not_passing(self):
        self.recorded(self.twins(), row(self.twins()), answers=[answer("S1", "fail"), answer("S2")])
        self.post(self.twins("S3", "S4"))
        later = self.twins("S3", "S4")
        self.recorded(later, row(later), answers=[answer("S3")])
        self.assertEqual(self.records()[0]["state"], "failure")

    def test_one_renamed_scenario_keeps_its_pass(self):
        self.recorded(self.twins("S1"), row(self.twins("S1")), answers=[answer("S1")])
        self.post(self.twins("S9"))
        self.assertEqual(self.results(), [("S9", "pass")])
        self.assertNotIn("held", self.records()[0]["flavors"][0])

    def test_a_status_naming_another_comment_is_left_alone(self):
        self.recorded(plan(), row(plan()))
        self.gh.statuses[SHA]["target_url"] = "https://example.test/c/99"
        writes = self.gh.writes.count("status")
        self.post(self.reworded())
        self.assertEqual(self.gh.writes.count("status"), writes)

    def test_another_accounts_record_does_not_stop_a_post(self):
        self.recorded(plan(), row(plan()))
        self.gh.me = "second"
        writes = self.gh.writes.count("status")
        self.assertEqual(self.post(plan())["commentUrl"], "https://example.test/c/2")
        self.assertEqual(self.gh.writes.count("status"), writes)

    def test_an_older_heads_record_gives_no_status(self):
        self.recorded(plan(), row(plan()))
        self.gh.head = NEW
        self.assertIsNone(verify.recorded_status(7, NEW))
        self.review_comment(NEW)
        with mock.patch.object(_gh, "set_status") as set_status:
            review.act(7, NEW, review.verdict([], plan(sha=NEW)))
        in_game = [c.args for c in set_status.call_args_list if c.args[1] == "wow-dev/in-game"]
        self.assertEqual([a[2] for a in in_game], ["pending"])

    def test_a_record_that_requires_no_flavor_decides_nothing(self):
        p = plan(optional=("retail",))
        self.recorded(p, row(p))
        self.assertIsNone(verify.recorded_status(7, SHA))

    def test_a_posted_plan_has_private_paths_replaced(self):
        p = plan(scenario("S1", "eyeball"))
        p["scenarios"][0]["steps"] = ["Open /home/someone/notes.txt"]
        self.post(p)
        self.assertNotIn("/home/someone", self.comment())

    def test_a_comment_with_nothing_readable_is_named(self):
        self.gh.add_comment("me", "<!-- wow-dev:verify -->\n" + _markers.render_json("verify-result", {"records": []}))
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            verify.main(["post", "--pr", "7", "--root", str(self.root)])
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("cannot read the record in", err.getvalue())

    def test_a_review_takes_the_in_game_status_from_the_comment(self):
        self.recorded(plan(), row(plan()))
        self.gh.statuses.clear()
        self.gh.add_comment(
            "me",
            f"<!-- wow-dev:review-pr -->\n> **Clean — needs in-game check**\n<!-- wow-dev:reviewed sha={SHA} mode=full since=- -->\n",
        )
        result = review.verdict([], plan())
        with mock.patch.object(_gh, "set_status") as set_status:
            review.act(7, SHA, result)
        in_game = [c.args for c in set_status.call_args_list if c.args[1] == "wow-dev/in-game"]
        self.assertEqual([(a[2], a[4]) for a in in_game], [("success", "https://example.test/c/1")])
        self.assertIn("verify:passed", self.gh.labels)


if __name__ == "__main__":
    unittest.main()
