import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401  (puts scripts/ on sys.path)
import _gh
import issues

REPO = "McTalian-WoW-Addons/wow-addon-agent-tools"
LIB = "McTalian-WoW-Addons/LibGameTest-1.0"
NEW_URL = f"https://github.com/{REPO}/issues/90"


def _issue_row(repo, number, state="open", title="t"):
    return {
        "number": number,
        "state": state,
        "title": title,
        "repository_url": f"https://api.github.com/repos/{repo}",
    }


class FakeGh:
    """Records every call; answers from ``rules`` (first matching predicate wins)."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.rules: list = []

    def on(self, predicate, stdout="", stderr="", code=0):
        self.rules.append((predicate, stdout, stderr, code))

    def __call__(self, argv, cwd):
        assert argv[0] == "gh"
        args = argv[1:]
        self.calls.append(list(args))
        for predicate, stdout, stderr, code in self.rules:
            if predicate(args):
                return subprocess.CompletedProcess(args, code, stdout, stderr)
        if args[:2] == ["issue", "create"]:
            return subprocess.CompletedProcess(args, 0, NEW_URL + "\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")


class _Base(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGh()
        patcher = mock.patch.object(_gh, "RUNNER", self.gh)
        patcher.start()
        self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.body = Path(tmp.name) / "body.md"
        self.body.write_text("## Problem\n", encoding="utf-8")

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = issues.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def create(self, *extra, title="feat: add a thing"):
        return self.run_main(
            "create", "--repo", REPO, "--title", title,
            "--body-file", str(self.body), "--json", *extra,
        )


class TestCreate(_Base):
    def test_create_with_labels(self):
        code, out, err = self.create("--label", "bug", "--label", "size:S")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            json.loads(out),
            {
                "url": NEW_URL,
                "number": 90,
                "repo": REPO,
                "labels": ["bug", "size:S"],
                "parent": None,
                "blockedBy": [],
            },
        )
        self.assertEqual(len(self.gh.calls), 1)
        call = self.gh.calls[0]
        self.assertEqual(call[:6], ["issue", "create", "--repo", REPO, "--title", "feat: add a thing"])
        self.assertEqual(call[-4:], ["--label", "bug", "--label", "size:S"])

    def test_create_labels_creates_only_missing(self):
        self.gh.on(lambda a: a[:2] == ["label", "list"], stdout='[{"name":"Bug"}]')
        code, _, err = self.create(
            "--create-labels", "--label", "bug", "--label", "size:S", "--label", "brand-new"
        )
        self.assertEqual(code, 0, err)
        made = [c for c in self.gh.calls if c[:2] == ["label", "create"]]
        self.assertEqual(
            made,
            [
                ["label", "create", "--repo", REPO, "size:S", "--color", "ededed"],
                ["label", "create", "--repo", REPO, "brand-new", "--color", issues.GREY],
            ],
        )
        self.assertEqual(self.gh.calls[-1][:2], ["issue", "create"])

    def test_label_table_color(self):
        self.gh.on(lambda a: a[:2] == ["label", "list"], stdout="[]")
        self.create("--create-labels", "--label", "tracker")
        self.assertIn(["label", "create", "--repo", REPO, "tracker", "--color", "0052cc"], self.gh.calls)

    def test_label_create_failure_files_nothing(self):
        self.gh.on(lambda a: a[:2] == ["label", "list"], stdout="[]")
        self.gh.on(lambda a: a[:2] == ["label", "create"], stderr="HTTP 403", code=1)
        code, _, err = self.create("--create-labels", "--label", "x")
        self.assertEqual(code, 1)
        self.assertIn("HTTP 403", err)
        self.assertFalse([c for c in self.gh.calls if c[:2] == ["issue", "create"]])

    def test_parent_and_blockers_linked_with_urls(self):
        code, out, err = self.create(
            "--parent", f"{REPO}#25", "--blocked-by", f"{LIB}#8", "--blocked-by", f"{REPO}#7"
        )
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["parent"], {"ref": f"{REPO}#25", "linked": True, "error": None})
        self.assertEqual([b["ref"] for b in result["blockedBy"]], [f"{LIB}#8", f"{REPO}#7"])
        self.assertTrue(all(b["linked"] for b in result["blockedBy"]))
        edit = ["issue", "edit", "90", "--repo", REPO]
        self.assertEqual(
            self.gh.calls[1:],
            [
                edit + ["--parent", f"https://github.com/{REPO}/issues/25"],
                edit + ["--add-blocked-by", f"https://github.com/{LIB}/issues/8"],
                edit + ["--add-blocked-by", f"https://github.com/{REPO}/issues/7"],
            ],
        )

    def test_one_blocker_failing_keeps_issue_and_other_links(self):
        self.gh.on(lambda a: a[-1].endswith(f"{LIB}/issues/8"), stderr="could not link\n", code=1)
        code, out, _ = self.create("--blocked-by", f"{LIB}#8", "--blocked-by", f"{REPO}#7")
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertEqual(result["url"], NEW_URL)
        self.assertEqual(
            result["blockedBy"],
            [
                {"ref": f"{LIB}#8", "linked": False, "error": "could not link"},
                {"ref": f"{REPO}#7", "linked": True, "error": None},
            ],
        )

    def test_parent_failing_exits_1(self):
        self.gh.on(lambda a: "--parent" in a, stderr="nope", code=1)
        code, out, _ = self.create("--parent", f"{REPO}#25")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["parent"]["error"], "nope")

    def test_text_output_names_failed_link(self):
        self.gh.on(lambda a: "--add-blocked-by" in a, stderr="nope", code=1)
        code, out, _ = self.run_main(
            "create", "--repo", REPO, "--title", "fix: x", "--body-file", str(self.body),
            "--blocked-by", f"{LIB}#8",
        )
        self.assertEqual(code, 1)
        self.assertIn(NEW_URL, out)
        self.assertIn(f"blocked-by {LIB}#8: FAILED: nope", out)

    def test_create_failure(self):
        self.gh.on(lambda a: a[:2] == ["issue", "create"], stderr="label 'x' not found", code=1)
        code, out, err = self.create("--label", "x", "--parent", f"{REPO}#25")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("label 'x' not found", err)
        self.assertEqual(len(self.gh.calls), 1)

    def test_rate_limit_reaches_the_user_with_its_reset_time(self):
        self.gh.on(lambda a: a[:2] == ["issue", "create"], stderr="gh: API rate limit exceeded (HTTP 403)", code=1)
        self.gh.on(lambda a: a[:3] == ["api", "rate_limit"], stdout='{"resources": {"core": {"reset": 1800000000}}}')
        code, _, err = self.create()
        self.assertEqual(code, 1)
        self.assertIn("rate limit hit (resets at 2027-01-15T08:00:00Z)", err)

    def test_bad_title_refused_before_any_gh_call(self):
        code, _, err = self.create("--create-labels", "--label", "x", title="Add a thing")
        self.assertEqual(code, 2)
        self.assertIn("bad title", err)
        self.assertEqual(self.gh.calls, [])

    def test_bad_input_refused_before_any_gh_call(self):
        for extra in (
            ["--parent", "#25"],
            ["--blocked-by", f"{REPO}#7", "--blocked-by", "o/r#0"],
            ["--body-file", "/nonexistent/body.md"],
            ["--repo", "not-a-repo"],
        ):
            with self.subTest(extra=extra):
                code, _, _ = self.create("--create-labels", "--label", "x", *extra)
                self.assertEqual(code, 2)
                self.assertEqual(self.gh.calls, [])


class TestLink(_Base):
    def test_parent(self):
        code, out, _ = self.run_main("--json", "link", "--issue", f"{LIB}#8", "--parent", f"{REPO}#25")
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(out),
            {"issue": f"{LIB}#8", "parent": {"ref": f"{REPO}#25", "linked": True, "error": None}},
        )
        self.assertEqual(
            self.gh.calls,
            [["issue", "edit", "8", "--repo", LIB, "--parent", f"https://github.com/{REPO}/issues/25"]],
        )

    def test_blocked_by_failure(self):
        self.gh.on(lambda a: True, stderr="nope", code=1)
        code, out, _ = self.run_main("link", "--issue", f"{REPO}#28", "--blocked-by", f"{LIB}#8", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(
            json.loads(out)["blockedBy"], [{"ref": f"{LIB}#8", "linked": False, "error": "nope"}]
        )

    def test_needs_exactly_one_target(self):
        for extra in ([], ["--parent", f"{REPO}#1", "--blocked-by", f"{REPO}#2"]):
            with self.subTest(extra=extra):
                code, _, _ = self.run_main("link", "--issue", f"{REPO}#28", *extra)
                self.assertEqual(code, 2)
                self.assertEqual(self.gh.calls, [])


class TestTree(_Base):
    def test_tree_across_repos_and_pages(self):
        pages = [[_issue_row(REPO, 26, "closed", "first")], [_issue_row(LIB, 8, "open", "second")]]
        self.gh.on(lambda a: "/issues/25/sub_issues" in a[-1], stdout="\n".join(json.dumps(p) for p in pages))
        self.gh.on(lambda a: f"{REPO}/issues/26/dependencies" in a[-1], stdout="[]")
        self.gh.on(
            lambda a: f"{LIB}/issues/8/dependencies" in a[-1],
            stdout=json.dumps([_issue_row(REPO, 26), _issue_row(LIB, 9)]),
        )
        code, out, err = self.run_main("tree", "--issue", f"{REPO}#25", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            json.loads(out),
            {
                "issue": f"{REPO}#25",
                "subIssues": [
                    {"ref": f"{REPO}#26", "state": "closed", "title": "first", "blockedBy": []},
                    {
                        "ref": f"{LIB}#8",
                        "state": "open",
                        "title": "second",
                        "blockedBy": [f"{REPO}#26", f"{LIB}#9"],
                    },
                ],
            },
        )
        self.assertEqual(
            self.gh.calls[0],
            ["api", "--paginate", f"repos/{REPO}/issues/25/sub_issues?per_page=100"],
        )

    def test_blocker_read_failure_is_not_reported_as_unblocked(self):
        self.gh.on(lambda a: "sub_issues" in a[-1], stdout=json.dumps([_issue_row(REPO, 26)]))
        self.gh.on(lambda a: "blocked_by" in a[-1], stderr="HTTP 502", code=1)
        code, out, err = self.run_main("tree", "--issue", f"{REPO}#25", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("HTTP 502", err)


if __name__ == "__main__":
    unittest.main()
