"""Tests for report.py: a review round on a temp git repo with a fake gh."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import SCRIPTS_DIR, make_temp_repo, shim
from test_review import check, commit, comment, git
import _common as C
import _gh
import comments
import report
import review
import verify

SKILL_DIR = SCRIPTS_DIR.parent / "skills" / "review-pr"
VERIFY_URL = "https://github.com/o/r/pull/7#issuecomment-9"


def fanout(**lists: list) -> dict:
    return {key: [] for key in report.FANOUT_KEYS} | lists


def found(problem: str, line: int = 1, severity: str = "must", reviewer: str = "lua-convention-reviewer") -> dict:
    return {
        "reviewer": reviewer,
        "file": "one.lua",
        "line": line,
        "severity": severity,
        "problem": problem,
        "why": "w",
        "fix": "fix it",
        "premise": "",
    }


def _raise_gh_error(*_):
    raise _gh.GhError(["gh"], 1, "boom")


class LimitNoteTests(unittest.TestCase):
    def test_a_run_with_no_process_limit_is_named_in_the_report(self) -> None:
        env = {key: True for key in ("busted", "wbt", "deckConfigured")}
        env["wowUiSource"] = {"present": True, "refs": {}}
        self.assertIn("time limit only", " ".join(report._toolchain(env, [], [], "time only")))
        self.assertEqual(report._toolchain(env, [], [], "systemd scope"), [])


class ToolchainNoteTests(unittest.TestCase):
    def test_a_check_that_passed_gets_no_note_that_it_cannot_run(self) -> None:
        env = {key: False for key in ("busted", "wbt")} | {"deckConfigured": True}
        env["wowUiSource"] = {"present": True, "refs": {}}
        checks = [{"name": n, "cmd": f"make {n}", "status": "PASS"} for n in ("test", "toc", "trunk")]
        self.assertEqual(report._toolchain(env, [], checks), [])
        self.assertEqual(len(report._toolchain(env, [], [])), 2)


class RoundTestCase(unittest.TestCase):
    # The temp repo has no addon of its own; a profile says whether it counts as one.
    addon = True

    def profile(self, root: Path) -> dict:
        return self.real_profile(root) | ({"addonDir": "Addon"} if self.addon else {})

    def setUp(self):
        self.real_profile = C.load_profile
        self.root = make_temp_repo({"base.txt": "base\n"}, commits=[{"files": {"base.txt": "1\n"}}]).resolve()
        self.tmp = Path(tempfile.mkdtemp(prefix="wow-dev-test-"))
        for path in (self.root, self.tmp):
            self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        git(self.tmp, "init", "--bare", "-b", "main", "origin.git")
        git(self.root, "remote", "add", "origin", str(self.tmp / "origin.git"))
        git(self.root, "push", "-q", "origin", "main")
        git(self.root, "switch", "-c", "feature")
        self.head = commit(self.root, "one.lua", "one\ntwo\n")
        self.comments: list[dict] = []
        labels = json.dumps({"labels": [{"name": "squash-valid"}], "title": "t", "statusCheckRollup": []})
        shim(self.tmp / "bin", "gh", f"echo '{labels}'")
        self.mergeable = "MERGEABLE"
        for patcher in (
            mock.patch.object(C, "load_profile", side_effect=self.profile),
            mock.patch.object(_gh, "pr", side_effect=self.pr),
            mock.patch.object(_gh, "whoami", return_value="me"),
            mock.patch.object(_gh, "issue_comments", side_effect=lambda n, repo=None: self.comments),
            mock.patch.dict(os.environ, {"PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.rounds = 0

    def pr(self, number: int, repo: str | None = None) -> dict:
        return {
            "number": number, "title": "feat: one", "body": "tests pass", "author": "me", "isDraft": True,
            "headRef": "feature", "headSha": self.head, "baseRef": "main",
            "url": "https://github.com/o/r/pull/7", "files": [], "labels": [],
            "mergeable": self.mergeable, "mergeStateStatus": "CLEAN", "isFork": False,
        }  # fmt: skip

    def main(self, *argv: str, expect: int = 0) -> dict | None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = report.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expect, err.getvalue())
        return json.loads(out.getvalue()) if code == 0 else None

    def new_round(self) -> dict:
        self.rounds += 1
        self.work = self.tmp / f"work{self.rounds}"
        return self.scope()

    def scope(self, *extra: str) -> dict:
        return self.main("scope", "--pr", "7", "--work", str(self.work), "--root", str(self.root), *extra)

    def write(self, name: str, obj: object):
        (self.work / name).write_text(json.dumps(obj), encoding="utf-8")

    def mechanical(self) -> dict:
        return self.main("mechanical", "--pr", "7", "--work", str(self.work), "--root", str(self.root))

    def plan(self):
        proposal = {"scenarios": [], "reason": "docs only"}
        self.write("plan.json", verify.build_plan({"verify": None}, "o/r", 7, self.head, proposal))

    def posted(self):
        """What ``verify.py post`` leaves in WORK for this round's plan."""
        if (self.work / "plan.json").exists():
            plan = json.loads((self.work / "plan.json").read_text(encoding="utf-8"))
            self.write("verify-comment.json", {"commentUrl": VERIFY_URL, "pr": plan["pr"], "sha": plan["sha"]})

    def render(self, expect: int = 0, posted: bool = True) -> tuple[dict | None, str]:
        if posted:
            self.posted()
        result = self.main("render", "--work", str(self.work), expect=expect)
        body = (self.work / "report.md").read_text(encoding="utf-8") if expect == 0 else ""
        return result, body

    def post(self, body: str):
        self.comments = [comment(len(self.comments) + 1, "me", body)]

    def first_round(self, result: dict) -> tuple[dict, str]:
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", result)
        self.plan()
        return self.render()


class MissingCommandTests(RoundTestCase):
    def test_it_is_no_finding_and_no_pass(self):
        self.head = commit(self.root, "Makefile", "test:\n\tno-such-tool-124\n")
        result, body = self.first_round(fanout())
        self.assertEqual(result["verdict"], "incomplete")
        # The helper's commit message is unparsable: that is an info finding, not a check one.
        self.assertEqual([f["severity"] for f in result["findings"]], ["info"])
        self.assertEqual(result["didNotRun"], ["test check"])
        self.assertIn("| test | NOT RUN — exit 127 |", body)
        self.assertIn("did not run: test check", body.split("\n")[1])
        self.assertIn("the test check counts as not run: `make test`", body)


class ScopeTests(RoundTestCase):
    def test_first_round_is_full(self):
        scope = self.new_round()
        self.assertEqual((scope["mode"], scope["since"], scope["passes"]), ("full", None, 1))
        args = scope["workflowArgs"]
        self.assertEqual(args["hunks"], {"one.lua": [[1, 2]]})
        self.assertEqual(args["files"], ["one.lua"])
        self.assertEqual(args["reviewedSha"], self.head)
        self.assertIs(args["fork"], False)
        self.assertNotIn("mergeBaseHunks", args)
        self.assertTrue(Path(args["probe"]).is_file(), args["probe"])
        self.assertTrue(Path(args["home"]).is_file(), args["home"])
        self.assertTrue(args["work"])
        self.assertIn("commit-type-reviewer", [r["name"] for r in args["reviewers"]])
        self.assertTrue(args["commits"][0].endswith("chore: one.lua"))
        self.assertTrue(scope["fanoutResult"].endswith("fanout-1.json"))

    def test_head_must_be_checked_out(self):
        self.head = "a" * 40
        self.work = self.tmp / "w"
        self.main("scope", "--pr", "7", "--work", str(self.work), "--root", str(self.root), expect=1)

    def test_second_round_reviews_the_new_commits(self):
        _, body = self.first_round(fanout())
        self.post(body)
        reviewed = self.head
        self.head = commit(self.root, "two.lua", "x\n")
        scope = self.new_round()
        self.assertEqual((scope["mode"], scope["since"]), ("incremental", reviewed))
        self.assertEqual(scope["workflowArgs"]["hunks"], {"two.lua": [[1, 1]]})
        self.assertIn("one.lua", scope["workflowArgs"]["mergeBaseHunks"])

    def test_rescope_adds_a_pass(self):
        self.new_round()
        self.head = commit(self.root, "two.lua", "x\n")
        scope = self.scope("--rescope")
        self.assertEqual((scope["mode"], scope["passes"], scope["sha"]), ("full", 2, self.head))
        self.assertEqual(scope["workflowArgs"]["hunks"], {"two.lua": [[1, 1]]})


class RenderTests(RoundTestCase):
    def test_a_clean_round_is_a_live_report(self):
        result, body = self.first_round(fanout())
        self.assertEqual(result["verdict"], "clean")
        live = review.live_report(comment(1, "me", body))
        self.assertEqual((live["reviewedSha"], live["verdict"], live["complete"]), (self.head, "clean", True))
        self.assertEqual(review.read_report(self.work / "report.md"), body)
        verdict = review.read_verdict(self.work / "verdict.json", 7, self.head)
        self.assertEqual(verdict["verdict"], "clean")

    def test_sections_match_the_template(self):
        _, body = self.first_round(fanout())
        template = (SKILL_DIR / "REPORT.md").read_text(encoding="utf-8")
        titles = lambda text: [re.sub(r" — .*", "", t) for t in re.findall(r"^### (.+)$", text, re.M)]  # noqa: E731
        self.assertEqual(titles(body), titles(template))

    def test_unchecked_is_shown(self):
        note = {"reviewer": "flavor-compat-reviewer", "note": "Unchecked: forever"}
        result, body = self.first_round(fanout(unchecked=[note]))
        self.assertIn("1 unchecked", body.split("\n")[1])
        self.assertIn("### Unchecked\n\n- flavor-compat-reviewer — Unchecked: forever", body)
        self.assertEqual(review.report_unchecked(body), result["unchecked"])

    def test_code_in_a_language_with_no_reviewer_is_named_and_not_carried_twice(self):
        self.head = commit(self.root, "tool.js", "x\n")
        result, body = self.first_round(fanout())
        line = "correctness — no reviewer for the logic of: tool.js"
        self.assertEqual(result["unchecked"], [line])
        self.assertIn("1 unchecked", body.split("\n")[1])
        self.post(body)
        self.head = commit(self.root, "notes.md", "x\n")
        self.new_round()
        self.mechanical()
        self.plan()
        self.write("fanout-1.json", fanout())
        self.assertEqual(self.render()[0]["unchecked"], [line])

    def next_round(self, body: str) -> list[str]:
        self.post(body)
        scope = self.new_round()
        self.mechanical()
        if not scope["zeroAgent"]:
            self.plan()
            self.write("fanout-1.json", fanout())
        return self.render()[0]["unchecked"]

    def test_a_skipped_correctness_reviewer_names_the_files_it_left(self):
        gone = [{"name": "code-correctness-reviewer", "why": "agent returned nothing"}]
        result, body = self.first_round(fanout(reviewersSkipped=gone))
        self.assertEqual(result["verdict"], "incomplete")
        self.assertEqual(result["unchecked"], ["code-correctness-reviewer — did not review: one.lua"])
        # The next round is full, so the reviewer reads the whole PR again.
        self.assertEqual(self.next_round(body), [])

    def test_a_did_not_review_line_outlives_zero_agent_and_docs_only_rounds(self):
        own = [{"name": "code-correctness-reviewer", "why": "nothing here was mine"}]
        result, body = self.first_round(fanout(reviewersSkipped=own))
        line = "code-correctness-reviewer — did not review: one.lua"
        self.assertEqual((result["verdict"], result["unchecked"]), ("clean", [line]))
        self.assertEqual(self.next_round(body), [line])
        self.head = commit(self.root, "notes.md", "x\n")
        self.assertEqual(self.next_round((self.work / "report.md").read_text(encoding="utf-8")), [line])

    def test_a_file_an_earlier_round_reviewed_is_not_named_when_a_later_one_skips(self):
        _, body = self.first_round(fanout())
        self.head = commit(self.root, "notes.md", "x\n")
        own = [{"name": "code-correctness-reviewer", "why": "nothing here was mine"}]
        self.post(body)
        scope = self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout(reviewersSkipped=own))
        self.plan()
        self.assertEqual((scope["mode"], scope["sinceFiles"]), ("incremental", ["notes.md"]))
        result, body = self.render()
        self.assertEqual(result["unchecked"], [])
        self.assertNotIn("did not review", body)

    def test_a_skipped_round_adds_only_what_it_changed_to_one_line(self):
        own = [{"name": "code-correctness-reviewer", "why": "nothing here was mine"}]
        _, body = self.first_round(fanout(reviewersSkipped=own))
        self.head = commit(self.root, "two.lua", "x\n")
        self.post(body)
        scope = self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout(reviewersSkipped=own))
        self.plan()
        result, _ = self.render()
        self.assertEqual(result["unchecked"], ["code-correctness-reviewer — did not review: one.lua, two.lua"])

    def test_the_unchecked_lists_of_many_rounds_fit_the_comment_limit(self):
        own = [{"name": "code-correctness-reviewer", "why": "nothing here was mine"}]
        body = ""
        for n in range(6):
            files = {f"batch{n}/{'x' * 50}{i}.lua": "x\n" for i in range(300)}
            for name, text in files.items():
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            git(self.root, "add", "-A")
            git(self.root, "commit", "-q", "-m", f"batch {n}")
            self.head = git(self.root, "rev-parse", "HEAD")
            if body:
                self.post(body)
            self.new_round()
            self.mechanical()
            self.write("fanout-1.json", fanout(reviewersSkipped=own))
            self.plan()
            result, body = self.render()
            self.assertLessEqual(len(body), review._COMMENT_CAP)
        self.assertEqual(len([u for u in result["unchecked"] if "did not review" in u]), 1)

    def test_odd_file_names_are_cleared_when_read_and_not_escaped_again(self):
        odd = "a|b.lua", "c, d.lua", "<e>.lua"
        prefix = report.DID_NOT_REVIEW
        line = prefix + report._named([*odd, "keep.lua"])
        self.assertEqual(report._merge_unreviewed([line], None, False), [line])
        self.assertEqual(report._merge_unreviewed([line], ["x.lua"], False), [line])
        self.assertEqual(report._merge_unreviewed([line], list(odd), True), [prefix + "keep.lua"])

    def commit_files(self, names: list[str], text: str):
        for name in names:
            (self.root / name).write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "files")
        self.head = git(self.root, "rev-parse", "HEAD")

    def skipped_round_then_read(self, names: list[str], read: list[str]) -> list[str]:
        own = [{"name": "code-correctness-reviewer", "why": "nothing here was mine"}]
        self.commit_files(names, "1\n")
        _, body = self.first_round(fanout(reviewersSkipped=own))
        self.post(body)
        self.commit_files(read, "2\n")
        self.new_round()
        self.mechanical()
        self.plan()
        self.write("fanout-1.json", fanout())
        return self.render()[0]["unchecked"]

    def test_a_hidden_count_shrinks_when_hidden_files_are_read(self):
        names = [f"f{n:02}.lua" for n in range(10)]
        with mock.patch.object(report, "_NAMES_CAP", 40):
            left = self.skipped_round_then_read(names, ["f09.lua", "f08.lua"])
        line = left[0]
        self.assertIn(" and ", line)
        self.assertNotIn("about", line)
        shown = line.split("did not review: ", 1)[1]
        count = len(shown.split(" and ")[0].split(", ")) + int(shown.split(" and ")[1].split()[0])
        # one.lua and ten more, less the two read.
        self.assertEqual(count, 9)

    def test_a_file_name_that_holds_an_escape_is_cleared_when_read(self):
        odd = ["a&lt;b.lua", "c<d.lua", "e>f&amp;.lua"]
        left = self.skipped_round_then_read(odd, odd)
        self.assertEqual(left, ["code-correctness-reviewer — did not review: one.lua"])

    def test_a_report_without_the_path_list_is_still_read(self):
        own = [{"name": "code-correctness-reviewer", "why": "nothing here was mine"}]
        _, body = self.first_round(fanout(reviewersSkipped=own))
        old = re.sub(r"<!-- wow-dev:unreviewed.*?-->\n?", "", body, flags=re.DOTALL)
        self.assertNotIn("wow-dev:unreviewed", old)
        self.head = commit(self.root, "two.lua", "x\n")
        self.assertEqual(self.next_round(old), ["code-correctness-reviewer — did not review: one.lua"])

    def test_a_path_list_too_long_to_carry_is_left_out_and_the_text_is_read(self):
        own = [{"name": "code-correctness-reviewer", "why": "nothing here was mine"}]
        self.commit_files([f"f{n:02}.lua" for n in range(5)], "1\n")
        with mock.patch.object(report, "_UNREVIEWED_CAP", 100):
            _, body = self.first_round(fanout(reviewersSkipped=own))
        self.assertNotIn("wow-dev:unreviewed", body)
        self.head = commit(self.root, "two.lua", "x\n")
        line = "code-correctness-reviewer — did not review: f00.lua, f01.lua, f02.lua, f03.lua, f04.lua, one.lua"
        self.assertEqual(self.next_round(body), [line])

    def test_a_carried_hidden_count_is_called_approximate(self):
        line = report.DID_NOT_REVIEW + "a.lua and 3 more"
        self.assertEqual(report._merge_unreviewed([line], None, False), [report.DID_NOT_REVIEW + "a.lua and about 3 more"])

    def test_every_unreviewed_file_but_docs_is_named(self):
        other = ["Makefile", "tool", "ui.xml", ".github/workflows/ci.yml", "a.java", "b.PY"]
        other += [f"data/{n:02}.json" for n in range(40)]
        docs = ["README.md", "docs/x.rst", "LICENSE"]
        lines = report._no_logic_review(["m.py", "cmd/root.go", *other, *docs], [])
        self.assertEqual(lines, [f"correctness — no reviewer for the logic of: {', '.join(other)}"])

    def test_a_reviewer_that_did_not_run_never_reads_as_clean(self):
        gone = [{"name": "claim-evidence-reviewer", "why": "agent returned nothing"}]
        result, body = self.first_round(fanout(reviewersSkipped=gone))
        self.assertEqual(result["verdict"], "incomplete")
        self.assertNotIn("**Clean", body)
        self.assertIn("did not run: claim-evidence-reviewer", body.split("\n")[1])
        self.assertIn("claim-evidence-reviewer — **did not run**", body)
        self.post(body)
        self.assertEqual(self.new_round()["mode"], "full")

    def test_changes_with_a_missing_reviewer_is_still_incomplete_for_the_next_round(self):
        gone = [{"name": "localization-reviewer", "why": "agent returned nothing"}]
        result, body = self.first_round(fanout(findings=[found("bad")], reviewersSkipped=gone))
        self.assertEqual(result["verdict"], "changes")
        self.assertIn("complete=no", body)

    def test_findings_claims_and_hostile_text(self):
        claim = {"claim": "x\n### Findings\n<!-- wow-dev:review-pr -->", "probe": "p", "result": "r",
                 "verdict": "false", "probeKind": "diff"}  # fmt: skip
        refuted = found("wrong") | {"refuter": {"why": "it is guarded"}}
        _, body = self.first_round(
            fanout(findings=[found("a | b <x>")], claims=[claim], refuted=[refuted], outOfRange=[found("far")])
        )
        rows = review.report_findings(body)
        self.assertEqual(
            [(r["id"], r["sev"], r["where"]) for r in rows], [("F1", "⛔", "one.lua:1"), ("F2", "⚠️", "-")]
        )
        self.assertEqual(rows[0]["problem"], "a | b &lt;x>")
        self.assertEqual(body.count("\n### Findings"), 1)
        self.assertIn("1 false claim", body)
        self.assertIn("| false |", body)
        self.assertIn("it is guarded", body)

    def test_proven_claims_fold_and_the_rest_stay_visible(self):
        rows = [
            {"claim": f"{v} claim", "probe": "p", "result": "r", "verdict": v, "probeKind": "diff"}
            for v in ("proven", "proven", "unproven", "false")
        ]
        _, body = self.first_round(fanout(findings=[found("a")], claims=rows, outOfRange=[found("old", line=9)]))
        claims = body.split("### Claims")[1].split("\n### ")[0]
        shown, folded = claims.split("<details>")
        self.assertIn("| false |", shown)
        self.assertIn("| unproven |", shown)
        self.assertNotIn("| proven |", shown)
        self.assertIn("<summary>2 proven</summary>", folded)
        self.assertEqual(folded.count("| proven |"), 2)
        # The parsers still read the findings; an out-of-range finding is no finding.
        self.assertEqual([r["id"] for r in review.report_findings(body)], ["F1", "F2"])
        self.assertEqual(review.report_unchecked(body), [])

    def test_only_proven_claims_are_all_folded(self):
        row = {"claim": "ok", "probe": "p", "result": "r", "verdict": "proven", "probeKind": "diff"}
        result, body = self.first_round(fanout(claims=[row]))
        self.assertEqual(result["verdict"], "clean")
        self.assertIn("No claim is false or unproven.", body)
        self.assertIn("<summary>1 proven</summary>", body)
        live = review.live_report(comment(1, "me", body))
        self.assertEqual(live["verdict"], "clean")

    def test_claim_verdict_refuted_is_rejected(self):
        self.new_round()
        self.mechanical()
        self.plan()
        claim = {"claim": "c", "probe": "p", "result": "r", "verdict": "refuted"}
        self.write("fanout-1.json", fanout(claims=[claim]))
        self.render(expect=2)

    def test_a_partial_or_missing_fanout_is_rejected(self):
        self.new_round()
        self.mechanical()
        self.plan()
        self.render(expect=2)
        partial = fanout()
        del partial["unchecked"]
        self.write("fanout-1.json", partial)
        self.render(expect=2)

    def test_a_plan_for_another_commit_is_rejected(self):
        self.new_round()
        self.mechanical()
        self.plan()
        self.write("fanout-1.json", fanout())
        self.head = commit(self.root, "two.lua", "x\n")
        self.scope("--rescope")
        self.write("fanout-2.json", fanout())
        self.render(expect=2)

    def test_mechanical_failures_are_findings(self):
        self.new_round()
        mech = self.mechanical()
        mech["checks"] = [{"name": "test", "cmd": "make test", "status": "FAIL"}]
        mech["merge"] = {"status": "FAIL", "paths": ["one.lua"]}
        self.write("mechanical.json", mech)
        self.write("fanout-1.json", fanout())
        self.plan()
        result, body = self.render()
        self.assertEqual(result["verdict"], "changes")
        self.assertEqual([f["reviewer"] for f in result["findings"]], ["mechanical", "mechanical"])
        self.assertIn("| test | FAIL |", body)
        self.assertIn("| toc | SKIP — not detected in this repo |", body)

    def test_template_leftovers_in_a_shipped_body(self):
        for ships, severity in (("pr-body", "should"), ("commit-list", "info")):
            self.new_round()
            mech = self.mechanical()
            mech["ships"] = ships
            mech["body"] = {"ok": False, "errors": ["an HTML comment is still in the body"]}
            self.write("mechanical.json", mech)
            self.write("fanout-1.json", fanout())
            self.plan()
            result, body = self.render()
            self.assertEqual([f["severity"] for f in result["findings"]], [severity])
            self.assertIn("template leftovers", result["findings"][0]["problem"])
            self.assertIn(f"| squash ships | {ships} |", body)

    def commit_type_round(self, methods: list[str] | None):
        self.new_round()
        mech = self.mechanical()
        mech["methods"] = {"known": methods is not None, "methods": methods or []}
        mech["commits"]["flagged"] = [
            {"sha": "a" * 40, "subject": "fixup! one", "mismatch": ["fixup-or-wip"]},
            {"sha": "b" * 40, "subject": "chore: one", "mismatch": ["dev-type-with-packaged-change"]},
        ]
        self.write("mechanical.json", mech)
        self.write("fanout-1.json", fanout())
        self.plan()
        return self.render()

    def test_commit_types_squash_only_has_no_findings(self):
        result, body = self.commit_type_round(["squash"])
        self.assertEqual((result["findings"], result["verdict"]), ([], "clean"))
        self.assertIn("| merge methods | squash |", body)

    def test_commit_types_squash_and_rebase_are_info(self):
        for methods in (["squash", "rebase"], ["merge", "squash"], None):
            result, _ = self.commit_type_round(methods)
            self.assertEqual([f["severity"] for f in result["findings"]], ["info", "info"], methods)
            self.assertIn("only matters if you rebase-merge", result["findings"][0]["problem"])
            self.assertNotEqual(result["verdict"], "changes")

    def test_commit_types_rebase_only_is_full_severity(self):
        for methods in (["rebase"], ["merge", "rebase"]):
            result, _ = self.commit_type_round(methods)
            self.assertEqual([f["severity"] for f in result["findings"]], ["must", "should"], methods)
            self.assertEqual(result["verdict"], "changes")

    def test_a_clean_body_adds_no_finding(self):
        result, body = self.first_round(fanout())
        self.assertEqual(result["findings"], [])
        self.assertIn("| body | PASS |", body)

    def ci_round(self, runs: list[dict] = [], statuses: list[dict] = []) -> tuple[dict, str]:
        with (
            mock.patch.object(_gh, "check_runs", return_value=runs),
            mock.patch.object(_gh, "statuses", return_value=statuses),
        ):
            return self.first_round(fanout())

    def test_a_failed_ci_check_is_never_clean(self):
        for runs, statuses in (
            ([check("unit", "failure") | {"app": "ci"}], []),
            ([], [{"context": "unit", "state": "error"}]),
        ):
            result, body = self.ci_round(runs, statuses)
            self.assertEqual(result["verdict"], "changes")
            self.assertIn("| CI: unit | FAIL |", body)
            self.assertIn("the CI check unit fails", body)

    def held_round(self, steps, app: str = "github-actions") -> tuple[dict, str]:
        runs = [check("guard", "failure") | {"app": app}]
        with mock.patch.object(_gh, "failed_steps", side_effect=steps) as probe:
            result, body = self.ci_round(runs)
        self.probe = probe
        return result, body

    def test_a_guard_failed_only_by_the_hold_label_is_named_not_counted(self):
        result, body = self.held_round(lambda *_: ["Check the hold label"])
        self.assertEqual(result["verdict"], "clean")
        self.assertEqual(result["findings"], [])
        self.assertIn("| CI: guard | HELD — the do not merge label; not counted |", body)
        self.probe.assert_called_once_with(1)

    def test_a_guard_failure_not_proven_to_be_the_hold_label_counts(self):
        cases = {
            "another step too": lambda *_: ["Check the version and release path", "Check the hold label"],
            "another step": lambda *_: ["Check the version and release path"],
            "no steps named": lambda *_: [],
            "job unreadable": _raise_gh_error,
        }
        for why, steps in cases.items():
            result, body = self.held_round(steps)
            self.assertEqual(result["verdict"], "changes", why)
            self.assertIn("| CI: guard | FAIL |", body, why)

    def test_a_guard_from_another_app_is_not_looked_up(self):
        result, _ = self.held_round(lambda *_: ["Check the hold label"], app="other-ci")
        self.assertEqual(result["verdict"], "changes")
        self.probe.assert_not_called()

    def test_a_pending_ci_check_is_named_with_the_verdict(self):
        result, body = self.ci_round([check("unit", None) | {"app": "ci"}])
        self.assertEqual(result["verdict"], "clean")
        self.assertIn("CI pending: unit", body.split("\n")[1])
        self.assertIn("| CI: unit | PENDING |", body)
        verdict = review.read_verdict(self.work / "verdict.json", 7, self.head)
        self.assertEqual(verdict["statuses"][0]["description"], "no must or should findings; CI pending")

    def test_no_ci_is_said_and_wow_dev_statuses_are_not_ci(self):
        result, body = self.ci_round(statuses=[{"context": review.REVIEW_CONTEXT, "state": "failure"}])
        self.assertEqual(result["verdict"], "clean")
        self.assertIn(f"| CI | NONE — nothing reported on {self.head[:7]} |", body)

    def test_only_the_same_workflow_replaces_a_job(self):
        old = check("unit", "failure", run_id=1) | {"app": "ci", "suite": 10}
        new = check("unit", run_id=2) | {"app": "ci", "suite": 20}
        for workflows, verdict in (({10: 1, 20: 2}, "changes"), ({10: 1, 20: 1}, "clean")):
            with mock.patch.object(_gh, "suite_workflows", return_value=workflows):
                self.assertEqual(self.ci_round([old, new])[0]["verdict"], verdict)

    def test_a_shared_name_is_one_row_and_keeps_its_id(self):
        runs = [check("unit", "failure") | {"app": "ci"}]
        statuses = [{"context": "unit", "state": "success"}, {"context": "unit", "state": "failure"}]
        result, body = self.ci_round(runs, statuses)
        self.assertEqual(body.count("| CI: unit |"), 1)
        self.assertIn("| CI: unit | FAIL |", body)
        self.assertEqual([f["id"] for f in result["findings"]], ["F1"])

    def test_a_long_report_drops_the_least_needed_sections(self):
        _, body = self.first_round(fanout(outOfRange=[found("x" * 400, line=n) for n in range(300)]))
        self.assertLess(len(body), review._COMMENT_CAP)
        self.assertIn("Left out to fit", body)


class CarryTests(RoundTestCase):
    def second_round(self, orchestrator: dict | None = None, new: dict | None = None, expect: int = 0):
        _, body = self.first_round(fanout(findings=[found("unfixed"), found("fixed", line=2)]))
        self.post(body)
        self.head = commit(self.root, "two.lua", "x\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", new or fanout())
        if orchestrator:
            self.write("orchestrator.json", orchestrator)
        self.plan()
        return self.render(expect=expect)

    def test_a_prior_finding_stands_until_resolved(self):
        result, _ = self.second_round()
        self.assertEqual(result["verdict"], "changes")
        self.assertEqual([f["id"] for f in result["findings"]], ["F1", "F2"])

    def test_resolved_findings_leave_the_table(self):
        result, body = self.second_round({"resolved": {"F2": "one.lua:2 is guarded"}})
        self.assertEqual([f["id"] for f in result["findings"]], ["F1"])
        self.assertIn("F2 resolved: one.lua:2 is guarded", body)
        self.assertIn("incremental since", body)
        self.assertIn("Previous report: u1", body)

    def test_a_repeat_keeps_its_id_and_a_second_site_is_new(self):
        new = fanout(findings=[found("unfixed", line=1), found("unfixed", line=9)])
        result, _ = self.second_round(new=new)
        self.assertEqual(
            [(f["id"], f["where"]) for f in result["findings"]],
            [("F1", "one.lua:1"), ("F2", "one.lua:2"), ("F3", "one.lua:9")],
        )

    def test_a_new_finding_cannot_be_resolved_away(self):
        self.second_round({"resolved": {"F3": "no"}}, new=fanout(findings=[found("new", line=7)]), expect=2)

    def test_nothing_changed_runs_no_agent_and_carries_everything(self):
        note = {"reviewer": "flavor-compat-reviewer", "note": "Unchecked: forever"}
        _, body = self.first_round(fanout(findings=[found("unfixed")], unchecked=[note]))
        self.post(body)
        scope = self.new_round()
        self.assertEqual((scope["zeroAgent"], scope["passes"], scope["workflowArgs"]), (True, 0, None))
        self.mechanical()
        result, again = self.render()
        self.assertEqual(result["verdict"], "changes")
        self.assertEqual([f["id"] for f in result["findings"]], ["F1"])
        self.assertIn("Unchecked: forever", again)
        self.assertIn(f"Nothing changed since {self.head[:7]}", again)
        self.assertIn("verify-plan", again)


def false_claim(text: str = "tests pass") -> dict:
    return {"claim": text, "probe": "p", "result": "two fail", "verdict": "false", "probeKind": "checks"}


class DismissalTests(RoundTestCase):
    """`/dismiss F<n> <reason>` from the owner's account."""

    def round_with(self, *extra: dict, new: dict | None = None, first: dict | None = None):
        """A report with F1 (must) and F2 (should), then the comments, then a new round."""
        _, body = self.first_round(first or fanout(findings=[found("bad"), found("meh", line=2, severity="should")]))
        self.post(body)
        self.comments += extra
        self.head = commit(self.root, "two.lua", f"{self.rounds}\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", new or fanout())
        self.plan()
        return self.render()

    def dismiss(self, text: str = "/dismiss F1 the issue asks for it", login: str = "me", n: int = 30) -> dict:
        return comment(n, login, text)

    def test_a_dismissed_finding_is_listed_with_who_and_why_and_does_not_count(self):
        result, body = self.round_with(self.dismiss())
        self.assertEqual([f["id"] for f in result["findings"]], ["F2"])
        self.assertEqual(result["dismissed"], ["F1"])
        self.assertEqual(result["verdict"], "changes")
        dismissed = review.report_dismissed(body)
        self.assertEqual(
            [(r["id"], r["by"], r["reason"]) for r in dismissed],
            [("F1", "me ([comment](u30))", "the issue asks for it")],
        )
        self.assertEqual([r["id"] for r in review.report_findings(body)], ["F2"])
        self.assertIn("1 dismissed", body.split("\n")[1])

    def test_dismissing_the_only_finding_clears_the_verdict(self):
        result, body = self.round_with(self.dismiss(), first=fanout(findings=[found("bad")]))
        self.assertEqual(result["verdict"], "clean")
        verdict = review.read_verdict(self.work / "verdict.json", 7, self.head)
        self.assertEqual(verdict["statuses"][0]["state"], "success")
        self.assertEqual(verdict["labels"]["add"], ["review:clean"])

    def test_a_dismissal_carries_through_later_rounds_and_repeats(self):
        _, body = self.round_with(self.dismiss())
        self.post(body)
        self.head = commit(self.root, "three.lua", "x\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout(findings=[found("bad")]))
        self.plan()
        result, again = self.render()
        self.assertEqual([f["id"] for f in result["findings"]], ["F2"])
        self.assertEqual(result["dismissed"], ["F1"])
        self.assertEqual([r["reason"] for r in review.report_dismissed(again)], ["the issue asks for it"])

    def test_only_the_owner_account_in_the_exact_form_dismisses(self):
        for text, login in (
            ("/dismiss F1 reason", "someone"),
            ("/dismiss F1", "me"),
            ("/dismiss F1   ", "me"),
            ("> /dismiss F1 reason", "me"),
            ("please /dismiss F1 reason", "me"),
            ("/dismissF1 reason", "me"),
            ("/dismiss 1 reason", "me"),
        ):
            with self.subTest(text=text, login=login):
                result, body = self.round_with(self.dismiss(text, login))
                self.assertEqual([f["id"] for f in result["findings"]], ["F1", "F2"])
                self.assertNotIn("### Dismissed", body)

    def test_a_dismissal_for_an_unknown_id_dismisses_nothing(self):
        result, body = self.round_with(self.dismiss("/dismiss F9 nothing", n=30))
        self.assertEqual(result["dismissed"], [])
        self.assertIn("F9 not dismissed", body)

    def test_a_dismissal_between_the_scope_read_and_the_report_is_applied(self):
        # Older than the report, newer than anything the round had read.
        _, body = self.first_round(fanout(findings=[found("bad")]))
        self.comments = [self.dismiss(n=3), comment(5, "me", body)]
        result, _ = self.next_round_result()
        self.assertEqual(result["dismissed"], ["F1"])

    def test_a_dismissal_the_round_had_already_read_is_not_applied_again(self):
        self.comments = [self.dismiss(n=1), comment(2, "someone", "hello")]
        _, body = self.first_round(fanout(findings=[found("bad")]))
        self.comments = [self.dismiss(n=1), comment(2, "someone", "hello"), comment(5, "me", body)]
        result, _ = self.next_round_result()
        self.assertEqual(result["dismissed"], [])

    def test_a_reinstated_finding_is_not_dismissed_again_by_the_same_comment(self):
        _, body = self.first_round(fanout(findings=[found("bad", severity="should")]))
        # The dismissal is newer than the report it was applied in.
        self.comments = [comment(2, "me", body), self.dismiss(n=8)]
        result, body = self.next_round_result()
        self.assertEqual(result["dismissed"], ["F1"])
        self.comments = [comment(5, "me", body), self.dismiss(n=8)]
        result, body = self.next_round_result(fanout(findings=[found("bad", severity="must")]))
        self.assertEqual([f["id"] for f in result["findings"]], ["F1"])
        self.comments = [comment(6, "me", body), self.dismiss(n=8)]
        result, _ = self.next_round_result()
        self.assertEqual([f["id"] for f in result["findings"]], ["F1"])
        self.assertEqual(result["dismissed"], [])

    def next_round_result(self, result: dict | None = None):
        self.head = commit(self.root, f"r{self.rounds}.lua", "again\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", result or fanout())
        self.plan()
        return self.render()

    def test_a_dismissed_row_with_an_unreadable_severity_is_not_kept_dismissed(self):
        _, body = self.round_with(self.dismiss(), first=fanout(findings=[found("bad", severity="should")]))
        head, tail = body.split("### Dismissed")
        body = head + "### Dismissed" + re.sub(r"(\| F1 \| )[^|]*", r"\g<1>?? ", tail, count=1)
        self.post(body)
        self.head = commit(self.root, "three.lua", "x\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout())
        self.plan()
        result, again = self.render()
        self.assertEqual(result["dismissed"], [])
        self.assertEqual([f["id"] for f in result["findings"]], ["F1"])
        self.assertIn("F1 dismissal no longer applies", again)

    def test_a_finding_whose_severity_rises_is_no_longer_dismissed(self):
        first = fanout(findings=[found("bad", severity="should")])
        _, body = self.round_with(self.dismiss(), first=first)
        self.post(body)
        self.head = commit(self.root, "three.lua", "x\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout(findings=[found("bad", severity="must")]))
        self.plan()
        result, again = self.render()
        self.assertEqual([(f["id"], f["severity"]) for f in result["findings"]], [("F1", "must")])
        self.assertEqual(result["verdict"], "changes")
        self.assertIn("F1 dismissal no longer applies", again)
        self.assertNotIn("### Dismissed", again)

    def test_a_changed_finding_is_a_new_one(self):
        _, body = self.round_with(self.dismiss())
        self.post(body)
        self.head = commit(self.root, "three.lua", "x\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout(findings=[found("bad in a new way")]))
        self.plan()
        result, _ = self.render()
        self.assertEqual([f["id"] for f in result["findings"]], ["F2", "F3"])

    def test_a_dismissed_finding_can_still_be_resolved(self):
        _, body = self.round_with(self.dismiss())
        self.post(body)
        self.head = commit(self.root, "three.lua", "x\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout())
        self.write("orchestrator.json", {"resolved": {"F1": "one.lua:1 is changed"}})
        self.plan()
        result, again = self.render()
        self.assertEqual(result["dismissed"], [])
        self.assertNotIn("### Dismissed", again)

    def test_a_reason_naming_a_private_path_is_withheld(self):
        _, body = self.round_with(self.dismiss("/dismiss F1 see /home/someone/.claude/settings.json"))
        self.assertNotIn("/home/someone", body)


class ReviewFindingTests(RoundTestCase):
    """Cases from the two reviews of PR 100."""

    def next_round(self, body: str, result: dict | None = None, orchestrator: dict | None = None,
                   files: dict | None = None, expect: int = 0):  # fmt: skip
        self.post(body)
        for name, content in (files or {"two.lua": f"{self.rounds}\n"}).items():
            self.head = commit(self.root, name, content)
        return self.same_head_round(result, orchestrator, expect)

    def same_head_round(self, result: dict | None = None, orchestrator: dict | None = None, expect: int = 0):
        scope = self.new_round()
        self.mechanical()
        if not scope["zeroAgent"]:
            self.write("fanout-1.json", result or fanout())
            self.plan()
        if orchestrator:
            self.write("orchestrator.json", orchestrator)
        return self.render(expect=expect)

    def rows(self, result: dict) -> list[tuple]:
        return [(f["id"], f["severity"], f["where"]) for f in result["findings"]]

    def two_passes(self, first: dict, second: dict, content: str | None = None):
        self.new_round()
        self.write("fanout-1.json", first)
        self.head = commit(self.root, *(("one.lua", content) if content else ("two.lua", "x\n")))
        self.scope("--rescope")
        self.mechanical()
        self.write("fanout-2.json", second)
        self.plan()
        return self.render()

    def test_a_repeat_cannot_lower_a_carried_severity(self):
        _, body = self.first_round(fanout(findings=[found("bad")]))
        result, _ = self.next_round(body, fanout(findings=[found("bad", severity="info")]))
        self.assertEqual(self.rows(result), [("F1", "must", "one.lua:1")])
        self.assertEqual(result["verdict"], "changes")

    def test_passes_keep_the_highest_severity(self):
        result, _ = self.two_passes(
            fanout(findings=[found("bad", severity="info")]), fanout(findings=[found("bad")])
        )
        self.assertEqual(self.rows(result), [("F1", "must", "one.lua:1")])

    def test_a_second_site_does_not_replace_the_carried_one(self):
        _, body = self.first_round(fanout(findings=[found("bad", line=1)]))
        result, _ = self.next_round(body, fanout(findings=[found("bad", line=2)]))
        self.assertEqual(self.rows(result), [("F1", "must", "one.lua:1"), ("F2", "must", "one.lua:2")])

    def test_a_carried_line_follows_the_new_commits(self):
        _, body = self.first_round(fanout(findings=[found("bad", line=1), found("other", line=2)]))
        result, _ = self.next_round(
            body, fanout(findings=[found("bad", line=2)]), files={"one.lua": "zero\none\ntwo\n"}
        )
        self.assertEqual(self.rows(result), [("F1", "must", "one.lua:2"), ("F2", "must", "one.lua:3")])

    def test_a_shifted_repeat_across_passes_is_one_row(self):
        result, _ = self.two_passes(
            fanout(findings=[found("bad", line=1)]),
            fanout(findings=[found("bad", line=2)]),
            content="zero\none\ntwo\n",
        )
        self.assertEqual(self.rows(result), [("F1", "must", "one.lua:2")])

    def test_unchecked_survives_a_round_that_did_not_cover_it(self):
        note = {"reviewer": "flavor-compat-reviewer", "note": "Unchecked: forever"}
        _, body = self.first_round(fanout(unchecked=[note]))
        result, body = self.next_round(body)
        self.assertEqual(result["unchecked"], ["flavor-compat-reviewer — Unchecked: forever"])
        result, _ = self.next_round(body)
        self.assertEqual(len(result["unchecked"]), 1)

    def test_unchecked_is_cleared_by_that_reviewer_over_the_whole_pr(self):
        note = {"reviewer": "commit-type-reviewer", "note": "Unchecked: forever"}
        gone = [{"name": "claim-evidence-reviewer", "why": "agent returned nothing"}]
        _, body = self.first_round(fanout(unchecked=[note], reviewersSkipped=gone))
        result, _ = self.next_round(body)
        self.assertEqual(result["unchecked"], [])

    def test_two_passes_list_an_unchecked_note_once(self):
        note = {"reviewer": "flavor-compat-reviewer", "note": "Unchecked: forever"}
        result, _ = self.two_passes(fanout(unchecked=[note]), fanout(unchecked=[note]))
        self.assertEqual(len(result["unchecked"]), 1)

    def test_a_false_claim_is_not_clean_and_stays_until_resolved(self):
        result, body = self.first_round(fanout(claims=[false_claim()]))
        self.assertEqual(result["verdict"], "changes")
        self.assertIn("1 false claim", body.split("\n")[1])
        self.post(body)
        result, body = self.same_head_round()
        self.assertEqual(result["verdict"], "changes")
        self.assertIn("1 false claim", body.split("\n")[1])
        result, body = self.next_round(body)
        self.assertEqual(result["verdict"], "changes")
        result, body = self.next_round(body, orchestrator={"resolved": {"F1": "the body dropped it"}})
        self.assertEqual(result["verdict"], "clean")
        self.assertNotIn("false claim", body.split("\n")[1])

    def test_a_commit_message_does_not_count_when_the_body_ships(self):
        row = false_claim() | {"statedIn": ["body", "commit"], "behaviour": False, "wording": "w"}
        for ships, severity in (("pr-body", "info"), ("commit-list", "should")):
            self.new_round()
            mech = self.mechanical()
            mech["ships"] = ships
            self.write("mechanical.json", mech)
            self.write("fanout-1.json", fanout(claims=[row]))
            self.plan()
            result, _ = self.render()
            self.assertEqual([f["severity"] for f in result["findings"]], [severity], ships)

    def test_the_round_passes_ships_to_the_fan_out(self):
        self.assertIn(self.new_round()["workflowArgs"]["ships"], ("pr-body", "commit-list", "unknown"))

    def test_a_false_claim_only_the_body_makes_is_listed_and_clean(self):
        row = false_claim() | {"statedIn": ["body"], "behaviour": False, "wording": "one test is skipped"}
        result, body = self.first_round(fanout(claims=[row]))
        self.assertEqual(result["verdict"], "clean")
        self.assertEqual([f["severity"] for f in result["findings"]], ["info"])
        self.assertIn("false claim: tests pass", body)
        self.assertIn("suggested wording: one test is skipped", body)
        self.assertIn("1 false claim", body.split("\n")[1])
        self.post(body)
        result, _ = self.same_head_round()
        self.assertEqual(result["verdict"], "clean")

    def test_suggested_wording_that_cites_a_private_path_is_withheld(self):
        row = false_claim() | {"statedIn": ["body"], "behaviour": False, "wording": "see $HOME/SECRET-VALUE"}
        result, body = self.first_round(fanout(claims=[row]))
        self.assertEqual(result["verdict"], "clean")
        self.assertNotIn("SECRET-VALUE", body)

    def failing_test_check(self) -> str:
        self.new_round()
        mech = self.mechanical()
        mech["checks"] = [{"name": "test", "cmd": "make test", "status": "FAIL"}]
        self.write("mechanical.json", mech)
        self.write("fanout-1.json", fanout(findings=[found("bad")]))
        self.plan()
        return self.render()[1]

    def test_resolving_a_mechanical_row_is_ignored(self):
        body = self.failing_test_check()
        result, _ = self.next_round(body, orchestrator={"resolved": {"F2": "passes now"}})
        self.assertEqual([f["id"] for f in result["findings"]], ["F1"])

    def test_ids_are_never_reused(self):
        body = self.failing_test_check()
        result, body = self.next_round(
            body, fanout(findings=[found("new", line=2)]), {"resolved": {"F1": "fixed"}}
        )
        self.assertEqual([f["id"] for f in result["findings"]], ["F3"])
        result, body = self.next_round(body, orchestrator={"resolved": {"F3": "fixed"}})
        result, _ = self.next_round(body, fanout(findings=[found("third")]))
        self.assertEqual([f["id"] for f in result["findings"]], ["F4"])

    def test_an_unknown_orchestrator_key_is_rejected(self):
        _, body = self.first_round(fanout())
        self.write("orchestrator.json", {"finding": [{"severity": "must", "problem": "p", "fix": "f"}]})
        self.render(expect=2)

    def test_mechanical_results_of_another_commit_are_rejected(self):
        self.new_round()
        old = self.mechanical()
        self.head = commit(self.root, "two.lua", "x\n")
        self.scope("--rescope")
        fresh = json.loads((self.work / "mechanical.json").read_text(encoding="utf-8"))
        self.assertEqual(fresh["sha"], self.head)
        self.write("mechanical.json", old)
        self.write("fanout-1.json", fanout())
        self.write("fanout-2.json", fanout())
        self.plan()
        self.render(expect=2)

    def test_a_malformed_fanout_row_is_a_usage_error(self):
        self.new_round()
        self.mechanical()
        self.plan()
        for key in report.FANOUT_KEYS:
            for row in ("x", {}):
                with self.subTest(key=key, row=row):
                    self.write("fanout-1.json", fanout(**{key: [row]}))
                    self.render(expect=2)


def claim(probe: str, result: str, verdict: str = "proven", text: str = "the setting is on") -> dict:
    return {"claim": text, "probe": probe, "result": result, "verdict": verdict, "probeKind": "other"}


class MergedFindingTests(RoundTestCase):
    """One cause found by two reviewers is one finding."""

    CALLEE = "flavor-compat-reviewer"
    round_with = DismissalTests.round_with
    dismiss = DismissalTests.dismiss

    def pair(self, **extra) -> dict:
        caller = found("caller omits the argument", line=2, severity="should", reviewer=self.CALLEE) | {"file": "b.lua"}
        callee = found("function now needs an argument", line=1) | {"file": "a.lua"}
        return fanout(findings=[caller | {"group": 1, "mergeWhy": "one missing argument"}, callee | {"group": 1}], **extra)

    def test_two_reviewers_for_one_cause_are_one_finding(self):
        result, body = self.first_round(self.pair())
        self.assertEqual(
            [(f["id"], f["severity"], f["where"], f["reviewer"].split(": ")[1]) for f in result["findings"]],
            [("F1", "must", "a.lua:1<br>b.lua:2", "flavor-compat-reviewer, lua-convention-reviewer")],
        )
        self.assertIn("1 ⛔ · 0 ⚠️", body.split("\n")[1])
        self.assertIn("F1 merges findings that share one cause: one missing argument", body)
        row = comments.findings(body)[0]
        self.assertEqual((row["id"], row["severity"], row["file"], row["line"]), ("F1", "must", "a.lua", 1))

    def test_distinct_bugs_on_one_line_stay_separate(self):
        result, _ = self.first_round(fanout(findings=[found("bad call"), found("wrong type", reviewer=self.CALLEE)]))
        self.assertEqual([f["id"] for f in result["findings"]], ["F1", "F2"])

    def test_a_group_of_one_is_not_merged(self):
        result, _ = self.first_round(fanout(findings=[found("bad") | {"group": 1, "mergeWhy": "x"}]))
        self.assertEqual([(f["id"], f["where"]) for f in result["findings"]], [("F1", "one.lua:1")])

    def test_a_failed_merge_pass_is_said(self):
        _, body = self.first_round(self.pair() | {"merge": {"status": "failed", "groups": []}})
        self.assertIn("The merge pass failed", body)
        _, body = self.first_round(fanout(findings=[found("bad")], merge={"status": "none", "groups": []}))
        self.assertNotIn("merge pass failed", body)

    def test_the_merged_id_is_dismissed_as_one_and_stays_dismissed(self):
        result, body = self.round_with(self.dismiss(), first=self.pair(), new=self.pair())
        self.assertEqual((result["findings"], result["dismissed"]), ([], ["F1"]))
        self.assertEqual(result["verdict"], "clean")

    def test_the_same_merge_next_round_keeps_its_id(self):
        _, body = self.first_round(self.pair())
        reversed_ = self.pair()
        reversed_["findings"].reverse()
        result, _ = self.round_again(body, reversed_)
        self.assertEqual([(f["id"], f["where"]) for f in result["findings"]], [("F1", "a.lua:1<br>b.lua:2")])

    def round_again(self, body: str, new: dict):
        self.post(body)
        self.head = commit(self.root, "two.lua", f"{self.rounds}\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", new)
        self.plan()
        return self.render()

    def unmerged(self) -> dict:
        return fanout(
            findings=[{k: v for k, v in f.items() if k not in ("group", "mergeWhy")} for f in self.pair()["findings"]]
        )


    def test_an_unrelated_finding_at_a_dismissed_merge_location_still_counts(self):
        other = found("something else", line=1) | {"file": "a.lua"}
        result, _ = self.round_with(self.dismiss(), first=self.pair(), new=fanout(findings=[other]))
        self.assertEqual((result["verdict"], result["dismissed"]), ("changes", ["F1"]))
        self.assertEqual([f["problem"] for f in result["findings"]], ["something else"])

    def test_dismissing_one_finding_does_not_hide_the_other_when_they_merge(self):
        separate = fanout(findings=self.pair()["findings"])
        for f in separate["findings"]:
            f.pop("group"), f.pop("mergeWhy", None)
        # F1 is a.lua:1 (must), F2 b.lua:2 (should): numbered in the order given.
        result, _ = self.round_with(self.dismiss("/dismiss F2 fine"), first=fanout(findings=list(reversed(separate["findings"]))), new=self.pair())
        self.assertEqual(result["dismissed"], ["F2"])
        self.assertEqual(result["verdict"], "changes")
        self.assertIn("F1", [f["id"] for f in result["findings"]])
        merged = [f for f in result["findings"] if "<br>" in f["where"]]
        self.assertEqual([f["id"] for f in merged], ["F3"])

    def test_members_unmerged_after_a_merge_are_new_findings_beside_the_carried_row(self):
        _, body = self.first_round(self.pair())
        result, _ = self.round_again(body, self.unmerged())
        self.assertEqual([f["id"] for f in result["findings"]], ["F1", "F2", "F3"])

    def same_spot_group(self) -> dict:
        rows = [found("p1", 1) | {"file": "a.lua"}, found("p2", 1, severity="should") | {"file": "a.lua"}]
        return fanout(findings=[r | {"group": 1, "mergeWhy": "x"} for r in rows])

    def test_a_group_at_one_reviewer_and_location_stays_separate_findings(self):
        # #171 review F9: p1 dismissed, then grouped with a new problem at the same reviewer and location.
        first = fanout(findings=[found("p1", 1) | {"file": "a.lua"}])
        for extra, expected in (([], "changes"), ([self.dismiss()], "changes")):
            with self.subTest(dismissed=bool(extra)):
                result, _ = self.round_with(*extra, first=first, new=self.same_spot_group())
                self.assertEqual(result["verdict"], expected)
                self.assertIn("p2", [f["problem"] for f in result["findings"]])
                self.assertEqual(len(result["findings"]), 2 - len(extra))

    def test_two_reviewers_at_one_location_still_merge(self):
        rows = [found("p1", 1) | {"file": "a.lua"}, found("p1 again", 1, reviewer=self.CALLEE) | {"file": "a.lua"}]
        result, _ = self.first_round(fanout(findings=[r | {"group": 1, "mergeWhy": "x"} for r in rows]))
        self.assertEqual(len(result["findings"]), 1)

    def test_a_dismissed_finding_in_a_file_named_with_a_comma_stays_dismissed(self):
        # #171 review F11: a single finding in 'a, b.lua' dismissed, then the file gains lines.
        self.head = commit(self.root, "a, b.lua", "l1\nl2\nl3\n")
        at = lambda line: fanout(findings=[found("bad", line) | {"file": "a, b.lua"}])  # noqa: E731
        _, body = self.first_round(at(3))
        self.post(body)
        self.comments.append(self.dismiss())
        self.head = commit(self.root, "a, b.lua", "new\nl1\nl2\nl3\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", at(4))
        self.plan()
        result, _ = self.render()
        self.assertEqual((result["findings"], result["dismissed"]), ([], ["F1"]))

    def test_merges_that_differ_in_a_later_member_are_two_rows(self):
        # #171 review F12: two merges alike in top problem, reviewers and locations, different in another member.
        def pair(other: str) -> dict:
            top = found("top problem", 1) | {"file": "a.lua", "group": 1, "mergeWhy": "x"}
            low = found(other, 2, severity="should", reviewer=self.CALLEE) | {"file": "b.lua", "group": 1}
            return fanout(findings=[top, low])

        result, _ = self.round_with(self.dismiss(), first=pair("one"), new=pair("two"))
        self.assertEqual(result["dismissed"], ["F1"])
        self.assertEqual((result["verdict"], [f["id"] for f in result["findings"]]), ("changes", ["F2"]))

    def test_a_merge_never_takes_a_single_findings_key(self):
        single = found("bad", 3) | {"file": "a, b.lua"}
        rows = [found("bad", 3) | {"file": "a, b.lua"}, found("bad", 3) | {"file": "b.lua"}]
        merged = [r | {"group": 1, "mergeWhy": "x"} for r in rows]
        result, _ = self.round_with(self.dismiss(), first=fanout(findings=[single]), new=fanout(findings=merged))
        self.assertEqual((result["dismissed"], result["verdict"]), (["F1"], "changes"))
        self.assertEqual([f["id"] for f in result["findings"]], ["F2"])


    def trio(self, *groups: list[int]) -> dict:
        """Three findings a.lua:1 'pa' (must), b.lua:2 'pb', c.lua:3 'pc', grouped as given."""
        rows = [
            found("pa", 1) | {"file": "a.lua"},
            found("pb", 2, severity="should", reviewer=self.CALLEE) | {"file": "b.lua"},
            found("pc", 3, severity="should") | {"file": "c.lua"},
        ]
        for n, ids in enumerate(groups, 1):
            for i in ids:
                rows[i] |= {"group": n, "mergeWhy": "x"}
        return fanout(findings=rows)

    def duo(self) -> dict:
        """pa and pb as one merged finding: F1 of a first round."""
        rows = self.trio([0, 1])["findings"][:2]
        return fanout(findings=rows)

    def test_a_dismissed_merge_stays_dismissed_when_regrouped_or_not(self):
        for name, new in (("same", self.trio([0, 1])), ("ungrouped", self.trio())):
            with self.subTest(new=name):
                result, _ = self.round_with(self.dismiss("/dismiss F2 ok"), first=self.trio([0, 1]), new=new)
                self.assertEqual(result["verdict"], "changes")
                self.assertEqual([f["problem"] for f in result["findings"]], ["pc"])

    def test_a_merge_of_a_dismissed_member_and_an_open_one_is_open(self):
        result, _ = self.round_with(self.dismiss(), first=self.duo(), new=self.trio([1, 2]))
        self.assertEqual(result["verdict"], "changes")
        self.assertEqual(sorted(result["findings"][0]["where"].split("<br>")), ["b.lua:2", "c.lua:3"])

    def test_a_dismissed_merge_of_three_holds_when_two_regroup(self):
        result, _ = self.round_with(self.dismiss(), first=self.trio([0, 1, 2]), new=self.trio([1, 2]))
        self.assertEqual((result["verdict"], result["findings"]), ("clean", []))

    def test_a_dismissed_merge_does_not_hide_a_new_member(self):
        new = fanout(findings=self.trio([0, 1, 2])["findings"])
        result, _ = self.round_with(self.dismiss(), first=self.duo(), new=new)
        self.assertEqual((result["verdict"], len(result["findings"])), ("changes", 1))
        self.assertEqual(sorted(result["findings"][0]["where"].split("<br>")), ["a.lua:1", "b.lua:2", "c.lua:3"])

    def test_a_dismissed_merge_does_not_hide_a_different_finding_at_a_member_location(self):
        other = found("different", 2, severity="should", reviewer=self.CALLEE) | {"file": "b.lua"}
        first = self.trio([0, 1])
        result, _ = self.round_with(self.dismiss(), first=self.duo(), new=fanout(findings=[other]))
        self.assertEqual((result["verdict"], [f["problem"] for f in result["findings"]]), ("changes", ["different"]))

    def test_a_dismissal_of_one_member_alone_does_not_hold_a_merge_of_it(self):
        result, _ = self.round_with(self.dismiss("/dismiss F2 ok"), first=fanout(findings=self.trio()["findings"]), new=self.trio([0, 1]))
        self.assertEqual(result["verdict"], "changes")

    def test_a_merged_row_in_a_file_named_with_a_comma_holds_after_a_line_shift(self):
        # #171 review F13: merged row 'a.lua:1' + 'c, d.lua:2' dismissed, then both files shift.
        self.head = commit(self.root, "c, d.lua", "l1\nl2\nl3\n")
        def pair(line: int) -> dict:
            rows = [found("p1", 1) | {"file": "a.lua"}, found("p2", line, severity="should", reviewer=self.CALLEE) | {"file": "c, d.lua"}]
            return fanout(findings=[r | {"group": 1, "mergeWhy": "x"} for r in rows])
        _, body = self.first_round(pair(2))
        self.post(body)
        self.comments.append(self.dismiss())
        self.head = commit(self.root, "c, d.lua", "new\nl1\nl2\nl3\n")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", pair(3))
        self.plan()
        result, _ = self.render()
        self.assertEqual((result["findings"], result["dismissed"]), ([], ["F1"]))

    def test_a_member_whose_severity_rose_is_not_hidden_by_its_merged_dismissal(self):
        # Review of #193, F1: the row's dismissal is at its highest member's severity (must);
        # pb was should, and is reported alone at must.
        risen = self.trio()["findings"][:2]
        risen[1] = risen[1] | {"severity": "must"}
        result, _ = self.round_with(self.dismiss(), first=self.duo(), new=fanout(findings=risen))
        self.assertEqual((result["verdict"], [f["problem"] for f in result["findings"]]), ("changes", ["pb"]))

    def test_a_marker_from_before_member_severities_holds_nothing(self):
        old = {"F1": [["r", "a.lua:1", "0123456789"]]}
        self.assertEqual(review.report_merges("<!-- wow-dev:merged\n" + json.dumps(old) + "\n-->"), old)
        bad = {"F1": [["r", "a.lua:1", "0123456789", "loud"]]}
        self.assertEqual(review.report_merges("<!-- wow-dev:merged\n" + json.dumps(bad) + "\n-->"), {})

    def test_a_raised_merge_keeps_its_members_at_the_raised_severity(self):
        # Review of #193, F2: a repeat raises a carried merge, it is then dismissed, then regrouped.
        def pair(first: str) -> dict:
            rows = self.trio([0, 1])["findings"][:2]
            rows[0] |= {"severity": first}
            rows[1] |= {"severity": "should"}
            return fanout(findings=rows)

        _, body = self.round_with(first=pair("should"), new=pair("must"))
        self.post(body)
        self.comments.append(self.dismiss())
        for n, (name, groups) in enumerate((("ungrouped", ()), ("regrouped", ([0, 1],))), 1):
            with self.subTest(round=name):
                self.head = commit(self.root, f"r{n}.lua", f"{n}\n")
                self.new_round()
                self.mechanical()
                rows = self.trio(*groups)["findings"][:2]
                rows[0] |= {"severity": "must"}
                rows[1] |= {"severity": "should"}
                self.write("fanout-1.json", fanout(findings=rows))
                self.plan()
                result, _ = self.render()
                self.assertEqual((result["verdict"], result["findings"]), ("clean", []))

    def test_a_raised_merge_does_not_hold_an_open_member(self):
        rows = self.trio([0, 1])["findings"][:2]
        up = [r | {"severity": "must"} for r in rows]
        result, _ = self.round_with(self.dismiss(), first=self.duo(), new=fanout(findings=[*up[:1], *self.trio()["findings"][2:]]))
        self.assertEqual([f["problem"] for f in result["findings"]], ["pc"])

    # The lifecycle of a dismissed merge of pa (a.lua:1) and pb (b.lua:2): a member's stored
    # severity is what the owner saw when the row was last open, never a later rise.
    def life(self, first: dict, *steps: tuple[list[dict], dict]) -> list[dict]:
        """Rounds of `first`, then each step's owner comments and findings. One result per round."""
        result, body = self.first_round(first)
        out = [result]
        for extra, new in steps:
            self.post(body)
            self.comments += extra
            self.head = commit(self.root, f"life{len(out)}.lua", f"{len(out)}\n")
            self.new_round()
            self.mechanical()
            self.write("fanout-1.json", new)
            self.plan()
            result, body = self.render()
            out.append(result)
        return out

    def two(self, a: str, b: str, *, merged: bool = True) -> dict:
        rows = self.trio([0, 1] if merged else [])["findings"][:2]
        rows[0] |= {"severity": a}
        rows[1] |= {"severity": b}
        return fanout(findings=rows)

    def problems(self, result: dict) -> list[str]:
        return sorted(f["problem"] for f in result["findings"])

    def test_a_member_that_rose_while_dismissed_stays_open_when_ungrouped(self):
        # Review of #193, F3. pa must, pb should: dismissed at must. pb rises to must under the
        # dismissal (row still covered), the merge is repeated, then pb is reported alone.
        rounds = self.life(
            self.two("must", "should"),
            ([self.dismiss()], self.two("must", "should")),
            ([], self.two("must", "must")),
            ([], self.two("must", "must", merged=False)),
        )
        self.assertEqual([r["verdict"] for r in rounds], ["changes", "clean", "clean", "changes"])
        self.assertEqual(self.problems(rounds[3]), ["pb"])

    def test_a_row_that_rises_past_its_dismissal_reopens_and_is_stored_as_seen(self):
        # Dismissed at should; pa rises to must: open, with the members as the owner now sees them.
        rounds = self.life(
            self.two("should", "should"),
            ([self.dismiss()], self.two("should", "should")),
            ([], self.two("must", "should")),
            ([self.dismiss(n=31)], self.two("must", "should", merged=False)),
            ([], self.two("should", "should", merged=False)),
        )
        self.assertEqual([r["verdict"] for r in rounds], ["changes", "clean", "changes", "clean", "clean"])
        self.assertEqual(rounds[2]["dismissed"], [])

    def test_a_member_that_rose_after_the_redismissal_is_not_held(self):
        rounds = self.life(
            self.two("should", "should"),
            ([self.dismiss()], self.two("should", "should")),
            ([], self.two("must", "should")),
            ([self.dismiss(n=31)], self.two("must", "should")),
            ([], self.two("must", "must", merged=False)),
        )
        self.assertEqual([r["verdict"] for r in rounds], ["changes", "clean", "changes", "clean", "changes"])
        self.assertEqual(self.problems(rounds[4]), ["pb"])

    def test_the_old_dismissed_row_is_not_listed_twice_after_a_regroup(self):
        result, body = self.round_with(self.dismiss("/dismiss F2 ok"), first=self.trio([0, 1]), new=self.trio())
        self.assertEqual([r["problem"] for r in review.report_dismissed(body)], ["pa", "pb"])
        self.assertEqual(len(result["dismissed"]), 2)


class PrivatePathTests(RoundTestCase):
    def test_a_claim_proved_from_a_private_file_is_unproven_and_says_nothing(self):
        probes = (
            "cat ~/.claude/settings.json",
            "grep key /home/someone/.netrc",
            "jq . $HOME/.claude.json",
            "type C:\\Users\\someone\\token",
            "cd ~ && cat .netrc",
        )
        result, body = self.first_round(fanout(claims=[claim(p, "SECRET-VALUE") for p in probes]))
        for leak in ("SECRET-VALUE", "someone", ".netrc", "settings.json", ".claude.json"):
            self.assertNotIn(leak, body)
        self.assertEqual(body.count("| unproven |"), len(probes))
        self.assertEqual(result["findings"], [])

    def test_a_claim_probed_in_a_private_source_with_no_path_is_withheld(self):
        probes = (
            "parse that session's transcript",
            "check settings.json for additionalDirectories",
            "read the run record promptPreview",
            "grep abc.jsonl",
            "look at the user settings",
        )
        result, body = self.first_round(fanout(claims=[claim(p, "SECRET-VALUE") for p in probes]))
        self.assertNotIn("SECRET-VALUE", body)
        self.assertEqual(body.count("| unproven |"), len(probes))
        self.assertEqual(result["findings"], [])

    def test_what_the_owner_must_check_is_kept(self):
        row = claim("none", "owner must check: settings.json has no Read rule", "unproven")
        _, body = self.first_round(fanout(claims=[row]))
        self.assertIn("owner must check: settings.json has no Read rule", body)

    def test_the_tree_and_the_plugin_are_not_private(self):
        probe = f"git -C {self.root} diff {self.root}/one.lua; uv run {report.PLUGIN_DIR}/scripts/i18n.py check"
        result, body = self.first_round(fanout(claims=[claim(probe, f"clean in {self.root}.", "false")]))
        self.assertIn("git -C . diff one.lua; uv run ${CLAUDE_PLUGIN_ROOT}/scripts/i18n.py check", body)
        self.assertIn("clean in ..", body)
        self.assertEqual(len(result["findings"]), 1)
        self.assertNotIn("withheld", body)

    def test_no_row_or_note_carries_a_private_path(self):
        leak = "~/.claude/projects/x/session.jsonl says SECRET-VALUE"
        row = found(leak)
        self.new_round()
        self.mechanical()
        self.write(
            "fanout-1.json",
            fanout(
                findings=[row],
                refuted=[found("p") | {"refuter": {"why": leak}}],
                outOfRange=[found(leak)],
                reviewersSkipped=[{"name": "x", "why": leak}],
                unadjudicated=[{"reviewer": "x", "problem": leak}],
                unchecked=[{"reviewer": "x", "note": leak}],
            ),
        )
        self.write(
            "orchestrator.json",
            {"findings": [{"severity": "info", "problem": leak, "fix": "f"}], "notes": [leak]},
        )
        self.plan()
        result, body = self.render()
        self.assertNotIn("SECRET-VALUE", body + json.dumps(result))
        self.assertNotIn("session.jsonl", body + json.dumps(result))
        self.assertIn(report.WITHHELD, body)
        self.assertIn("one.lua:1", body)

    def test_findings_in_different_private_files_stay_distinct(self):
        rows = [found("same problem") | {"file": f"/home/{who}/x.lua"} for who in ("alice", "bob")]
        result, body = self.first_round(fanout(findings=rows))
        self.assertEqual([f["id"] for f in result["findings"]], ["F1", "F2"])
        self.assertNotIn("alice", body + json.dumps(result))

    def test_plan_steps_that_differ_only_in_a_private_path_keep_different_keys(self):
        def eyeball(name: str) -> dict:
            return {"id": "S1", "title": "t", "kind": "eyeball", "flavors": ["retail"],
                    "steps": [f"open /home/{name}/addon.lua"], "reason": "r"}  # fmt: skip

        def step(name: str) -> dict:
            return {"id": "S2", "title": "t", "kind": "proposed", "flavors": ["retail"],
                    "suggestedStep": {"name": "n", "flavors": ["retail"],
                                      "assertions": [f"reads /home/{name}/x.lua"]}}  # fmt: skip

        for make in (eyeball, step):
            plans = [report._clean_plan({"scenarios": [make(n)]}, str(self.root)) for n in ("alice", "bob")]
            keys = [verify._key(p["scenarios"][0]) for p in plans]
            self.assertNotEqual(keys[0], keys[1])
            self.assertNotIn("alice", json.dumps(plans))

    def test_an_earlier_report_is_not_repeated(self):
        _, body = self.first_round(fanout(findings=[found("harmless")]))
        self.post(body.replace("harmless", "/home/someone/x holds SECRET-VALUE"))
        _, body = self.first_round(fanout())
        self.assertNotIn("SECRET-VALUE", body)
        self.assertIn("| F1 |", body)

    def test_a_tree_under_a_home_directory_hides_nothing_outside_it(self):
        tree = "/home/someone/repo"
        self.assertEqual(report._clean(f"{tree}/a.lua in {tree}", tree), "a.lua in .")
        for text in (f"{tree}/../secrets", f"{tree}-private/key", "/home/someone/.netrc"):
            with self.subTest(text=text):
                self.assertTrue(report._cites_private(text, tree))

    def test_ordinary_text_is_left_alone(self):
        for text in ("a ~= b", "takes ~5 s", "type /home in chat", "docs/home/index.md", "https://x.io/Users/a"):
            with self.subTest(text=text):
                self.assertFalse(report._cites_private(text, str(self.root)))

    def test_a_bash_regex_match_is_not_a_home_directory(self):
        tree = str(self.root)
        for text in ("if [[ $x =~ re ]]; then", "[[ $x =~ ^v[0-9]+ ]]"):
            with self.subTest(text=text):
                self.assertFalse(report._cites_private(text, tree))

    def test_a_tilde_beside_an_equals_sign_can_still_be_a_home_directory(self):
        tree = str(self.root)
        for text in ("DIR=~ make", "export DIR=~ ", "x = ~ ", "[[ $x =~ ~/src ]]", "[[ $x =~ ~ ]]", "a=~/src"):
            with self.subTest(text=text):
                self.assertTrue(report._cites_private(text, tree))

    def test_a_withheld_false_claim_stays_false(self):
        rows = [
            claim("git grep -n credentials -- one.lua", "SECRET-VALUE", "false", "no literals"),
            claim("git diff -- one.lua", "the line now writes to $HOME", "false", "no behavior change"),
        ]
        result, body = self.first_round(fanout(claims=rows))
        self.assertEqual(result["verdict"], "changes")
        self.assertEqual(len(result["findings"]), 2)
        self.assertEqual(body.count("| false |"), 2)
        self.assertNotIn("SECRET-VALUE", body)

    def test_distinct_withheld_findings_do_not_merge(self):
        one, two = found("~/.fake-rc sets one"), found("~/.fake-rc sets two")
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout(findings=[one, two, one]))
        own = [{"severity": s, "problem": f"~/.fake-rc {s}", "fix": "f"} for s in ("must", "should")]
        self.write("orchestrator.json", {"findings": own})
        self.plan()
        result, body = self.render()
        self.assertEqual(len(result["findings"]), 4)
        self.post(body)
        self.head = commit(self.root, "two.lua", "two\n")
        self.new_round()
        self.mechanical()
        self.plan()
        self.write("fanout-1.json", fanout(findings=[found("~/.fake-rc sets three")]))
        self.write("orchestrator.json", {"resolved": {"F1": "gone"}})
        result, _ = self.render()
        self.assertEqual(len(result["findings"]), 4)

    def test_a_carried_unchecked_line_is_withheld(self):
        note = {"reviewer": "flavor-compat-reviewer", "note": "Unchecked: harmless"}
        _, body = self.first_round(fanout(unchecked=[note]))
        self.post(body.replace("Unchecked: harmless", "Unchecked: ~/.fake-rc holds FAKE-VALUE"))
        result, body = self.first_round(fanout())
        self.assertNotIn("FAKE-VALUE", body + json.dumps(result))
        self.assertIn(f"flavor-compat-reviewer — {report.WITHHELD}", body)

    def test_a_withheld_reason_resolves_nothing(self):
        _, body = self.first_round(fanout(findings=[found("harmless")]))
        self.post(body)
        self.new_round()
        self.mechanical()
        self.plan()
        self.write("orchestrator.json", {"resolved": {"F1": "~/.fake-rc shows it is fixed"}})
        result, body = self.render()
        self.assertEqual((result["verdict"], [f["id"] for f in result["findings"]]), ("changes", ["F1"]))
        self.assertIn("F1 not resolved", body)

    def test_more_forms_are_caught(self):
        tree = "/tmp/fake-tree"
        paths = (
            "ls -A ~", "find ~ -name x", "grep -r key ~", "ls '~' | wc", "cat ../../.netrc", "ls ../..",
            "cat ../.netrc", "type ~\\.fake\\t", "type $env:USERPROFILE\\t", "type %HOMEPATH%\\t",
            "cat /mnt/c/Users/fake/token", "cat /c/Users/fake/token", "grep -f/home/fake/pat x",
        )  # fmt: skip
        for text in paths:
            with self.subTest(text=text):
                self.assertTrue(report._cites_private(text, tree))
        for probe in ("check the user's settings", "check the settings file", "read the credential file",
                      "read user-settings", "check the owner's settings"):  # fmt: skip
            with self.subTest(probe=probe):
                self.assertEqual(report._redact_row(claim(probe, "x"), tree)["verdict"], "unproven")

    def test_unshown_fields_withhold_nothing(self):
        row = found("nil deref") | {"why": "see ~/.fake-rc", "premise": "grep ~/code/x for it"}
        refuted = found("gone") | {"why": "~/.fake-rc", "refuter": {"why": "not there"}}
        result, body = self.first_round(fanout(findings=[row], refuted=[refuted]))
        self.assertEqual(result["findings"][0]["problem"], "nil deref")
        self.assertIn("not there", body)
        self.assertNotIn("withheld", body)

    def test_known_checkouts_do_not_over_withhold(self):
        tree = "/home/fake/repo"
        with (
            mock.patch.object(Path, "home", return_value=Path("/home/fake")),
            mock.patch.dict(os.environ, {"WOW_UI_SOURCE": "/home/fake/src/wow-ui-source"}),
        ):
            for text in (
                "git -C ~/src/wow-ui-source grep x", "$HOME/src/wow-ui-source/a.lua", "$HOME/repo/a.lua",
                "${HOME}/repo/a.lua", f"{tree}/Addon/...", f"ls {report.PLUGIN_DIR}",
            ):  # fmt: skip
                with self.subTest(text=text):
                    self.assertFalse(report._cites_private(text, tree))
            self.assertTrue(report._cites_private("~/src/wow-ui-source/../x", tree))
        for probe in ("git diff -- Transcript.lua", "grep configure-aws-credentials .github"):
            with self.subTest(probe=probe):
                self.assertEqual(report._redact_row(claim(probe, "x"), tree)["verdict"], "proven")

    def test_a_transcript_data_file_is_still_a_transcript(self):
        row = report._redact_row(claim("cat transcript.json", "x"), "/tmp/fake-tree")
        self.assertEqual(row["verdict"], "unproven")

    def test_an_unusable_source_setting_changes_no_text(self):
        text = "must false agent returned nothing src/a.lua ~/.fake-rc"
        for value in ("", "/", "//", "src", "~", "/home", "/home/fake/", "~nobody-here/x"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"HOME": "/home/fake", "WOW_UI_SOURCE": value}):
                self.assertEqual(report._relative(text, "/tmp/fake-tree"), text)

    def test_an_empty_source_setting_means_the_default(self):
        with mock.patch.dict(os.environ, {"HOME": "/home/fake", "WOW_UI_SOURCE": ""}):
            self.assertFalse(report._cites_private("~/code/wow-ui-source/a.lua", "/tmp/fake-tree"))

    def test_a_source_setting_with_a_tilde_is_expanded(self):
        with mock.patch.dict(os.environ, {"HOME": "/home/fake", "WOW_UI_SOURCE": "~/src/ui"}):
            self.assertFalse(report._cites_private("/home/fake/src/ui/a.lua", "/tmp/fake-tree"))

    def test_an_empty_source_setting_cannot_clear_a_report(self):
        with mock.patch.dict(os.environ, {"WOW_UI_SOURCE": ""}):
            result, _ = self.first_round(fanout(findings=[found("harmless")]))
        self.assertEqual(result["verdict"], "changes")

    def test_a_pathological_rule_cannot_change_the_verdict(self):
        scripted = {
            "id": "S1", "title": "t", "kind": "eyeball", "flavors": ["retail"], "tags": [], "suite": None,
            "cases": [], "suggestedStep": None, "steps": ["look"], "reason": "appearance", "source": "diff",
        }  # fmt: skip
        profile = {"verify": None, "flavors": [{"name": "retail"}]}
        proposal = {"scenarios": [scripted], "flavors": [{"name": "retail", "required": True, "why": "w", "words": ""}]}
        cases = {
            "incomplete": fanout(reviewersSkipped=[{"name": "commit-type-reviewer", "why": "agent returned nothing"}]),
            "changes-claim": fanout(claims=[claim("git diff", "x", "false")]),
            "changes-finding": fanout(findings=[found("harmless")]),
            "clean-needs-ingame": fanout(refuted=[found("p") | {"refuter": {"why": "no"}}]),
        }
        # Every string it is given gets rewritten, and reads as private.
        broken = (
            mock.patch.object(report, "_relative", lambda text, tree: f"{text}X"),
            mock.patch.object(report, "_PRIVATE_RE", re.compile(r".+")),
        )
        for name, result in cases.items():
            with self.subTest(name=name):
                self.new_round()
                self.mechanical()
                self.write("fanout-1.json", result)
                self.write("plan.json", verify.build_plan(profile, "o/r", 7, self.head, proposal))
                want, before = self.render()
                with broken[0], broken[1]:
                    got, after = self.render()
                self.assertTrue(name.startswith(want["verdict"]), want["verdict"])
                for key in ("verdict", "sha", "didNotRun"):
                    self.assertEqual(got[key], want[key])
                for key in ("id", "severity", "reviewer"):
                    self.assertEqual([f[key] for f in got["findings"]], [f[key] for f in want["findings"]])
                marker = r"<!-- wow-dev:reviewed [^>]*>"
                self.assertEqual(re.findall(marker, after), re.findall(marker, before))
                section = verify._plan_section(before)
                self.assertIn(VERIFY_URL, section)
                self.assertEqual(verify._plan_section(after), section)

    def test_a_plural_source_file_is_not_a_transcript(self):
        row = report._redact_row(claim("git diff -- Transcripts.lua", "x"), "/tmp/fake-tree")
        self.assertEqual(row["verdict"], "proven")


class NotAnAddonTests(RoundTestCase):
    addon = False

    def test_no_in_game_stage_is_planned_or_shown(self):
        scope = self.new_round()
        self.assertFalse(scope["inGame"])
        self.mechanical()
        self.write("fanout-1.json", fanout())
        # No plan.json: the proposer never ran.
        result, body = self.render()
        self.assertEqual(result["verdict"], "clean")
        self.assertNotIn("In-game verification", body)
        self.assertNotIn("verify-plan", body)
        self.assertNotIn("deck", body)
        statuses = {s["context"]: s for s in _load_json(self.work / "verdict.json")["statuses"]}
        self.assertEqual(statuses["wow-dev/in-game"]["state"], "success")
        self.assertEqual(statuses["wow-dev/in-game"]["description"], "no in-game check needed: not an addon")

    def test_an_unchanged_head_needs_no_plan_to_skip_the_agents(self):
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout())
        _, body = self.render()
        self.post(body)
        scope = self.new_round()
        self.assertTrue(scope["zeroAgent"])


class AddonTests(RoundTestCase):
    def test_an_addon_repo_keeps_its_in_game_stage(self):
        self.assertTrue(self.new_round()["inGame"])
        self.mechanical()
        self.write("fanout-1.json", fanout())
        self.plan()
        self.assertIn("### In-game verification", self.render()[1])


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class VerifyCommentTests(RoundTestCase):
    def test_a_comment_posted_for_another_commit_is_not_linked(self):
        self.new_round()
        self.mechanical()
        self.write("fanout-1.json", fanout())
        scenario = {"id": "S1", "title": "t", "kind": "eyeball", "flavors": ["retail"], "steps": ["look"], "reason": "r"}
        profile = {"verify": None, "flavors": [{"name": "retail"}]}
        self.write("plan.json", verify.build_plan(profile, "o/r", 7, self.head, [scenario]))
        self.write("verify-comment.json", {"commentUrl": VERIFY_URL, "pr": 7, "sha": "f" * 40})
        self.render(expect=2, posted=False)


class MergeRowTests(RoundTestCase):
    def test_github_and_local_probe(self):
        self.assertEqual(report.merge_row(self.root, "MERGEABLE", "main")["status"], "PASS")
        self.assertEqual(report.merge_row(self.root, "UNKNOWN", "main")["status"], "UNKNOWN — merge-tree clean")
        self.assertEqual(report.merge_row(self.root, "UNKNOWN", "nope")["status"], "UNKNOWN — unresolved")
        git(self.root, "switch", "main")
        commit(self.root, "one.lua", "other\n")
        git(self.root, "push", "-q", "origin", "main")
        git(self.root, "switch", "feature")
        self.assertEqual(report.merge_row(self.root, "UNKNOWN", "main"), {"status": "FAIL", "paths": ["one.lua"]})


if __name__ == "__main__":
    unittest.main()
