"""Tests for ci.py: the log classifier, the verdicts and the once-per-head rerun, with a fake gh."""

from __future__ import annotations

import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401 - puts scripts/ on sys.path
import _common as C
import _gh
import ci

LOGS = _helpers.FIXTURES / "ci"
SHA = "a" * 40


def log(name: str) -> str:
    return (LOGS / f"{name}.log").read_text(encoding="utf-8")


class ClassifyLogTests(unittest.TestCase):
    def test_each_real_kind(self):
        for kind in ("busted", "trunk", "toc", "i18n", "title", "untracked"):
            with self.subTest(kind=kind):
                got = ci.classify_log(log(f"synthetic-{kind}"))
                self.assertEqual((got["verdict"], got["kind"]), ("real", kind))

    def test_each_flake_signature(self):
        for name, kind in (
            ("runner", "runner"), ("lost", "runner"), ("dns", "dns"), ("download", "download"), ("5xx", "github-5xx"),
        ):
            with self.subTest(name=name):
                got = ci.classify_log(log(f"synthetic-flake-{name}"))
                self.assertEqual((got["verdict"], got["kind"]), ("flake", kind))

    def test_real_logs_from_failed_runs(self):
        """Trimmed logs of failed runs in RPGLootFeed and wow-build-tools."""
        for name, kind in (
            ("i18n-not-organized", "i18n"), ("i18n-region-next", "i18n"),
            ("title-inconsistent", "title"), ("trunk-new-issue", "trunk"),
        ):
            with self.subTest(name=name):
                got = ci.classify_log(log(f"real-{name}"))
                self.assertEqual((got["verdict"], got["kind"]), ("real", kind))

    def test_real_logs_with_no_signature_are_unknown(self):
        for name in ("playwright-timeout", "git-auth", "go-tests", "integration-403"):
            with self.subTest(name=name):
                self.assertEqual(ci.classify_log(log(f"real-unknown-{name}"))["verdict"], "unknown")

    def test_unknown_is_never_a_flake(self):
        got = ci.classify_log(log("synthetic-unknown"))
        self.assertEqual((got["verdict"], got["kind"]), ("unknown", None))
        self.assertIn("Segmentation fault", got["excerpt"])

    def test_real_wins_over_flake(self):
        self.assertEqual(ci.classify_log(log("synthetic-both-real-and-flake"))["verdict"], "real")

    def test_excerpt_is_capped_around_the_match(self):
        text = "\n".join(f"line {i}" for i in range(200)) + "\nFailure → x\n" + "\n".join(f"after {i}" for i in range(200))
        got = ci.classify_log(text)["excerpt"].splitlines()
        self.assertEqual(len(got), ci.EXCERPT_LINES)
        self.assertIn("Failure → x", got)
        self.assertLessEqual(len(ci.classify_log("x\n" * 500)["excerpt"].splitlines()), ci.EXCERPT_LINES)

    def test_overall_order(self):
        self.assertEqual(ci.overall(["green", "flake", "real", "unknown"]), "real")
        self.assertEqual(ci.overall(["flake", "unknown", "pending"]), "unknown")
        self.assertEqual(ci.overall(["flake", "pending", "green"]), "flake")
        self.assertEqual(ci.overall(["pending", "green", "held"]), "pending")
        self.assertEqual(ci.overall(["held", "green"]), "green")
        self.assertEqual(ci.overall([]), "green")


class FakeGh:
    """Answers the gh calls ci.py makes from a table; records every argv."""

    def __init__(self, runs, required=("test", "guard"), comments=(), logs=None, steps=None, fail_rerun=False, protection=None, race=False, same_run=False, extra_jobs=(), lag=False):
        self.runs, self.required, self.comments = runs, list(required), list(comments)
        self.logs, self.steps, self.fail_rerun = logs or {}, steps or {}, fail_rerun
        self.protection, self.race, self.same_run, self.extra_jobs, self.lag = protection, race, same_run, list(extra_jobs), lag
        self.stored = [(i, u, b) for i, (u, b) in enumerate(self.comments, 1)]
        self.next_id = 50
        self.calls: list[list[str]] = []

    def run_of(self, job):
        return 100 if self.same_run else 100 + job

    def __call__(self, argv, cwd):
        self.calls.append(argv)
        joined = " ".join(argv)
        out = "[]"
        if argv[:3] == ["gh", "pr", "view"]:
            out = json.dumps({"number": 5, "title": "feat: x", "body": "", "author": {"login": "a"}, "isDraft": True, "headRefOid": SHA, "headRefName": "f", "baseRefName": "main", "url": "u", "labels": [], "files": [], "isCrossRepository": False})
        elif joined.endswith("rules/branches/main"):
            out = json.dumps([{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": c} for c in self.required]}}, {"type": "deletion"}])
        elif "/protection/required_status_checks" in joined:
            if self.protection is None:
                return subprocess.CompletedProcess(argv, 1, "", "HTTP 404: Branch not protected")
            out = json.dumps(self.protection)
        elif joined.endswith("/check-runs"):
            out = json.dumps({"check_runs": [{"name": n, "status": s, "conclusion": c, "id": i, "app": {"slug": app}, "check_suite": {"id": 1}} for n, s, c, i, app in self.runs]})
        elif "actions/runs?head_sha" in joined:
            out = json.dumps({"workflow_runs": [{"check_suite_id": 1, "workflow_id": 2}]})
        elif "/jobs?per_page" in joined:
            run = int(joined.split("actions/runs/")[1].split("/")[0])
            jobs = [{"id": r[3], "conclusion": r[2]} for r in self.runs if self.run_of(r[3]) == run]
            out = json.dumps({"jobs": jobs + [{"id": i, "conclusion": c} for i, c in self.extra_jobs]})
        elif "actions/jobs/" in joined:
            job = int(argv[-1].rsplit("/", 1)[1])
            out = json.dumps({"run_id": self.run_of(job), "steps": [{"name": n, "conclusion": "failure"} for n in self.steps.get(job, [])]})
        elif argv[:3] == ["gh", "run", "view"]:
            out = self.logs[int(argv[argv.index("--job") + 1])]
        elif argv[:3] == ["gh", "run", "rerun"]:
            if self.fail_rerun and (self.fail_rerun is True or self.fail_rerun & set(argv)):
                return subprocess.CompletedProcess(argv, 1, "", "boom")
            out = ""
        elif argv == ["gh", "api", "user", "--jq", ".login"]:
            out = "me\n"
        elif joined.endswith("issues/5/comments") and "-X" not in argv:
            listed = [c for c in self.stored if not (self.lag and c[0] >= 50)]  # the re-read misses our own post
            out = json.dumps([{"id": i, "user": {"login": u}, "body": b, "html_url": "x", "created_at": "t", "updated_at": "t"} for i, u, b in listed])
        elif "-X" in argv and argv[argv.index("-X") + 1] == "POST":
            if self.race:  # another session's claim lands first, with an earlier id
                self.stored.append((self.next_id, "me", f"<!-- wow-dev:fix-ci sha={SHA} -->"))
                self.next_id += 1
            body = next(Path(a[len("body=@"):]).read_text() for a in argv if a.startswith("body=@"))
            self.stored.append((self.next_id, "me", body))
            out = json.dumps({"id": self.next_id, "user": {"login": "me"}, "body": body, "html_url": "x", "created_at": "t", "updated_at": "t"})
            self.next_id += 1
        elif "-X" in argv and argv[argv.index("-X") + 1] == "DELETE":
            cid = int(argv[-1].rsplit("/", 1)[1])
            self.stored = [c for c in self.stored if c[0] != cid]
        return subprocess.CompletedProcess(argv, 0, out, "")

    def reruns(self):
        """``job:<id>`` for ``--job`` calls, ``run:<id>`` for ``--failed`` calls."""
        return [f"job:{c[4]}" if c[3] == "--job" else f"run:{c[3]}" for c in self.calls if c[:3] == ["gh", "run", "rerun"]]

    def writes(self):
        return [c for c in self.calls if "-X" in c]


class VerdictTests(unittest.TestCase):
    def run_classify(self, fake):
        with mock.patch.object(_gh, "RUNNER", fake):
            return ci.classify(5)

    def test_green_and_not_required_ignored(self):
        fake = FakeGh([("test", "completed", "success", 1, "github-actions"), ("guard", "completed", "success", 2, "github-actions"), ("other", "completed", "failure", 3, "github-actions")])
        got = self.run_classify(fake)
        self.assertEqual((got["verdict"], got["headSha"]), ("green", SHA))
        self.assertEqual([j["name"] for j in got["jobs"]], ["guard", "test"])

    def test_missing_or_running_required_check_is_pending(self):
        got = self.run_classify(FakeGh([("test", "in_progress", None, 1, "github-actions")]))
        self.assertEqual(got["verdict"], "pending")

    def test_real_failure_with_ids(self):
        fake = FakeGh([("test", "completed", "failure", 1, "github-actions"), ("guard", "completed", "success", 2, "github-actions")], logs={1: log("synthetic-busted")})
        got = self.run_classify(fake)
        job = next(j for j in got["jobs"] if j["name"] == "test")
        self.assertEqual((got["verdict"], job["kind"], job["runId"], job["jobId"]), ("real", "busted", 101, 1))
        self.assertIn("Failure →", job["excerpt"])

    def test_flake_and_unknown(self):
        runs = [("test", "completed", "failure", 1, "github-actions"), ("guard", "completed", "success", 2, "github-actions")]
        self.assertEqual(self.run_classify(FakeGh(runs, logs={1: log("synthetic-flake-dns")}))["verdict"], "flake")
        self.assertEqual(self.run_classify(FakeGh(runs, logs={1: log("synthetic-unknown")}))["verdict"], "unknown")

    def test_cancelled_needs_a_flake_signature(self):
        runs = [("test", "completed", "cancelled", 1, "github-actions"), ("guard", "completed", "success", 2, "github-actions")]
        self.assertEqual(self.run_classify(FakeGh(runs, logs={1: ""}))["verdict"], "unknown")
        self.assertEqual(self.run_classify(FakeGh(runs, logs={1: log("synthetic-flake-runner")}))["verdict"], "flake")

    def test_unreadable_log_is_unknown(self):
        class Gone(FakeGh):
            def __call__(self, argv, cwd):
                if argv[:3] == ["gh", "run", "view"]:
                    return subprocess.CompletedProcess(argv, 1, "", "HTTP 410: gone")
                return super().__call__(argv, cwd)
        runs = [("test", "completed", "failure", 1, "github-actions"), ("guard", "completed", "success", 2, "github-actions")]
        self.assertEqual(self.run_classify(Gone(runs))["verdict"], "unknown")

    def test_no_required_set_never_reports_green(self):
        runs = [("test", "completed", "failure", 1, "github-actions")]
        got = self.run_classify(FakeGh(runs, required=(), logs={1: log("synthetic-flake-dns")}))
        self.assertEqual((got["verdict"], got["required"]), ("unknown", []))
        green = [("test", "completed", "success", 1, "github-actions")]
        self.assertEqual(self.run_classify(FakeGh(green, required=()))["verdict"], "unknown")
        real = self.run_classify(FakeGh(runs, required=(), logs={1: log("synthetic-busted")}))
        self.assertEqual(real["verdict"], "real")

    def test_classic_branch_protection_is_read(self):
        runs = [("test", "completed", "failure", 1, "github-actions")]
        fake = FakeGh(runs, required=(), protection={"contexts": ["test"], "checks": [{"context": "test"}]}, logs={1: log("synthetic-flake-dns")})
        got = self.run_classify(fake)
        self.assertEqual((got["verdict"], got["required"]), ("flake", ["test"]))

    def test_non_actions_failure_is_unknown(self):
        fake = FakeGh([("test", "completed", "failure", 1, "trunk-io"), ("guard", "completed", "success", 2, "github-actions")])
        self.assertEqual(self.run_classify(fake)["verdict"], "unknown")

    def test_held_guard_is_not_red(self):
        fake = FakeGh([("test", "completed", "success", 1, "github-actions"), ("guard", "completed", "failure", 2, "github-actions")], steps={2: ["Check the hold label"]})
        got = self.run_classify(fake)
        self.assertEqual(got["verdict"], "green")
        self.assertEqual(next(j for j in got["jobs"] if j["name"] == "guard")["verdict"], "held")

    def test_guard_failing_another_step_is_read(self):
        fake = FakeGh([("test", "completed", "success", 1, "github-actions"), ("guard", "completed", "failure", 2, "github-actions")], steps={2: ["Check the version and release path", "Check the hold label"]}, logs={2: log("synthetic-title")})
        got = self.run_classify(fake)
        self.assertEqual((got["verdict"], got["jobs"][0]["kind"]), ("real", "title"))


class RerunTests(unittest.TestCase):
    FLAKE_RUNS = [("test", "completed", "failure", 1, "github-actions"), ("guard", "completed", "success", 2, "github-actions")]

    def go(self, fake):
        with mock.patch.object(_gh, "RUNNER", fake):
            return ci.rerun(5)

    def test_reruns_a_flake_once_and_records_the_marker(self):
        fake = FakeGh(self.FLAKE_RUNS, logs={1: log("synthetic-flake-runner")})
        result, code = self.go(fake)
        self.assertEqual((result, code), ({"rerun": [1], "notRerun": [], "skipped": None}, C.OK))
        self.assertEqual(fake.reruns(), ["run:101"])
        body = next(a for c in fake.writes() for a in c if a.startswith("body=@"))
        self.assertTrue(body)

    def test_marker_is_written_before_the_rerun(self):
        fake = FakeGh(self.FLAKE_RUNS, logs={1: log("synthetic-flake-runner")})
        self.go(fake)
        kinds = ["rerun" if c[:3] == ["gh", "run", "rerun"] else "write" for c in fake.calls if "-X" in c or c[:3] == ["gh", "run", "rerun"]]
        self.assertEqual(kinds, ["write", "rerun"])

    def test_second_call_at_the_same_head_is_refused(self):
        marker = f"<!-- wow-dev:fix-ci sha={SHA} -->\nRe-ran."
        fake = FakeGh(self.FLAKE_RUNS, logs={1: log("synthetic-flake-runner")}, comments=[("me", marker)])
        result, code = self.go(fake)
        self.assertEqual((result, code), ({"rerun": [], "notRerun": [], "skipped": "already-rerun-at-head"}, C.FAIL))
        self.assertEqual(fake.reruns(), [])
        self.assertEqual(fake.writes(), [])

    def test_other_authors_other_heads_and_quoted_markers_do_not_count(self):
        old = f"<!-- wow-dev:fix-ci sha={'b' * 40} -->"
        for comments in ([("eve", f"<!-- wow-dev:fix-ci sha={SHA} -->")], [("me", old)], [("me", f"quote\n<!-- wow-dev:fix-ci sha={SHA} -->")]):
            fake = FakeGh(self.FLAKE_RUNS, logs={1: log("synthetic-flake-runner")}, comments=comments)
            self.assertEqual(self.go(fake)[1], C.OK)
            self.assertEqual(fake.reruns(), ["run:101"])

    def test_refuses_real_and_unknown(self):
        for name in ("synthetic-busted", "synthetic-unknown"):
            fake = FakeGh(self.FLAKE_RUNS, logs={1: log(name)})
            result, code = self.go(fake)
            self.assertEqual(code, C.FAIL)
            self.assertTrue(result["skipped"].startswith("verdict-"))
            self.assertEqual((fake.reruns(), fake.writes()), ([], []))

    def test_failed_first_rerun_removes_the_marker(self):
        fake = FakeGh(self.FLAKE_RUNS, logs={1: log("synthetic-flake-runner")}, fail_rerun={"--failed"})
        with self.assertRaises(_gh.GhError):
            self.go(fake)
        self.assertEqual([c[c.index("-X") + 1] for c in fake.writes()], ["POST", "DELETE"])

    TWO_FLAKES = [("test", "completed", "failure", 1, "github-actions"), ("guard", "completed", "failure", 2, "github-actions")]

    def test_marker_stays_when_a_later_rerun_fails(self):
        fake = FakeGh(self.TWO_FLAKES, logs={1: log("synthetic-flake-runner"), 2: log("synthetic-flake-dns")}, fail_rerun={"101"}, steps={2: ["Build"]})
        with self.assertRaises(_gh.GhError):
            self.go(fake)
        self.assertEqual([c[c.index("-X") + 1] for c in fake.writes()], ["POST"])
        self.assertEqual(fake.reruns(), ["run:102", "run:101"])
        self.assertEqual(self.go(fake)[0]["skipped"], "already-rerun-at-head")

    def test_a_real_failure_beside_a_flake_is_not_rerun(self):
        runs = [("test", "completed", "failure", 1, "github-actions"), ("guard", "completed", "failure", 2, "github-actions")]
        fake = FakeGh(runs, logs={1: log("synthetic-flake-runner"), 2: log("synthetic-busted")}, steps={2: ["Build"]})
        result, code = self.go(fake)
        self.assertEqual(code, C.FAIL)
        self.assertEqual(fake.reruns(), [])

    def test_flaky_jobs_of_one_run_restart_together_with_one_call(self):
        fake = FakeGh(self.TWO_FLAKES, same_run=True, logs={1: log("synthetic-flake-runner"), 2: log("synthetic-flake-dns")}, steps={2: ["Build"]})
        result, code = self.go(fake)
        self.assertEqual((sorted(result["rerun"]), result["notRerun"], code), ([1, 2], [], C.OK))
        self.assertEqual(fake.reruns(), ["run:100"])

    def test_separate_runs_each_restart_once(self):
        fake = FakeGh(self.TWO_FLAKES, logs={1: log("synthetic-flake-runner"), 2: log("synthetic-flake-dns")}, steps={2: ["Build"]})
        self.assertEqual(self.go(fake)[0]["rerun"], [2, 1])
        self.assertEqual(fake.reruns(), ["run:102", "run:101"])

    def test_a_non_flaky_failed_job_in_the_run_limits_it_to_one_flaky_job(self):
        # Another job of run 100 failed too (not required, so not classified): never re-run it.
        fake = FakeGh(self.TWO_FLAKES, same_run=True, extra_jobs=[(7, "failure")], logs={1: log("synthetic-flake-runner"), 2: log("synthetic-flake-dns")}, steps={2: ["Build"]})
        result, code = self.go(fake)
        self.assertEqual((result["rerun"], result["notRerun"], code), ([2], [1], C.OK))
        self.assertEqual(fake.reruns(), ["job:2"])
        self.assertFalse([c for c in fake.calls if "--failed" in c])

    def test_a_claim_not_yet_visible_counts_as_lost(self):
        fake = FakeGh(self.FLAKE_RUNS, logs={1: log("synthetic-flake-runner")}, lag=True)
        result, code = self.go(fake)
        self.assertEqual((result["skipped"], code), ("claim-unconfirmed", C.FAIL))
        self.assertEqual(fake.reruns(), [])
        self.assertEqual([c[c.index("-X") + 1] for c in fake.writes()], ["POST", "DELETE"])

    def test_losing_the_claim_race_refuses_and_withdraws(self):
        fake = FakeGh(self.FLAKE_RUNS, logs={1: log("synthetic-flake-runner")}, race=True)
        result, code = self.go(fake)
        self.assertEqual((result, code), ({"rerun": [], "notRerun": [], "skipped": "already-rerun-at-head"}, C.FAIL))
        self.assertEqual(fake.reruns(), [])
        self.assertEqual([c[c.index("-X") + 1] for c in fake.writes()], ["POST", "DELETE"])


class MainTests(unittest.TestCase):
    def test_bad_root_exits_2(self):
        err = io.StringIO()
        with mock.patch("sys.stderr", err), self.assertRaises(SystemExit) as cm:
            ci.main(["classify", "--pr", "5", "--root", "/nonexistent/wow-dev-ci-test"])
        self.assertEqual(cm.exception.code, C.USAGE)
        self.assertIn("not a directory", err.getvalue())


if __name__ == "__main__":
    unittest.main()
