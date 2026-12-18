import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _helpers
import _gh
import stack

_TEMPLATE = "## Summary\n<!-- what -->\nReplace this with a summary\n\n## Changes\n"
_FOOTER = (
    '\n\n---\n\n<sub>Stack created with <a href="https://github.com/github/gh-stack">GitHub Stacks CLI</a>'
    ' - <a href="https://gh.io/stacks-feedback">Give Feedback</a></sub>\n'
)
_BODY = "## Summary\nA thing.\n\n## Changes\n- it\n"
_FILES = {
    "Makefile": "toc_check:\n\t@echo ok\n",
    "Addon/Addon.toc": "## Interface: 120100\n## Title: Addon\nCore.lua\n",
    "Addon/Core.lua": "return 1\n",
    ".github/pull_request_template.md": _TEMPLATE,
}


def _done(out="", code=0, err=""):
    return subprocess.CompletedProcess([], code, out, err)


class FakeGh:
    """Stands in for ``_gh.RUNNER``: PRs and stacks live in memory."""

    def __init__(self, remote: Path):
        self.remote = remote
        self.prs: dict[int, dict] = {}
        self.stacks: list[list[int]] = []
        self.calls: list[list[str]] = []
        self.link_silently_fails = False
        self.footer = False
        self.fail_create_at = None
        self.no_extension = False
        self.extra_rows: list[dict] = []

    def __call__(self, argv, cwd):
        self.calls.append(argv)
        opt = lambda name: argv[argv.index(name) + 1]
        kind = argv[1:3]
        if kind == ["pr", "list"]:
            head = opt("--head")
            rows = [self._row(n) for n, p in self.prs.items() if p["head"] == head]
            return _done(json.dumps(rows + [r for r in self.extra_rows if r["head"] == head]))
        if kind == ["pr", "create"]:
            if self.fail_create_at == len(self.prs):
                return _done(code=1, err="boom")
            number = len(self.prs) + 1
            self.prs[number] = {
                "head": opt("--head"), "base": opt("--base"), "title": opt("--title"),
                "body": Path(opt("--body-file")).read_text(encoding="utf-8"),
                "draft": "--draft" in argv, "state": "OPEN",
            }  # fmt: skip
            return _done(f"https://github.com/o/r/pull/{number}\n")
        if kind == ["pr", "view"]:
            p = self.prs[int(argv[3])]
            row = self._row(int(argv[3]))
            return _done(json.dumps({**row, "title": p["title"], "body": p["body"], "isDraft": p["draft"]}))
        if kind == ["pr", "edit"]:
            p = self.prs[int(argv[3])]
            if "--title" in argv:
                p["title"] = opt("--title")
            else:
                p["body"] = Path(opt("--body-file")).read_text(encoding="utf-8")
            return _done()
        if argv[1:4] == ["stack", "link", "--help"]:
            return _done(code=1, err='unknown command "stack"') if self.no_extension else _done()
        if kind == ["stack", "link"]:
            numbers = [int(a) for a in argv[5:]]
            if self.link_silently_fails:
                return _done("Failed to create stack on GitHub:\n")
            self.stacks.append(numbers)
            if self.footer:
                for n in numbers:
                    self.prs[n]["body"] += _FOOTER
            return _done()
        if argv[1] == "api" and "stacks?pull_request=" in argv[2]:
            n = int(argv[2].rsplit("=", 1)[1])
            found = [
                {"number": 9, "open": True, "pull_requests": [{"number": m} for m in s]}
                for s in self.stacks
                if n in s
            ]
            return _done(json.dumps(found))
        raise AssertionError(f"unexpected gh call: {argv}")

    def _row(self, n):
        p = self.prs[n]
        sha = p.get("sha") or _git(self.remote, "rev-parse", f"refs/heads/{p['head']}")
        return {"number": n, "state": p["state"], "headRefOid": sha, "baseRefName": p["base"]}


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


class StackCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.chdir, os.getcwd())
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"})
        env.start()
        self.addCleanup(env.stop)
        self.root = _helpers.make_temp_repo(_FILES, commits=[{"files": _FILES, "message": "chore: init"}])
        self.remote = Path(tempfile.mkdtemp(prefix="wow-dev-test-remote-"))
        self.plans = Path(tempfile.mkdtemp(prefix="wow-dev-test-plan-"))
        for path in (self.root, self.remote, self.plans):
            self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        _git(self.remote, "init", "--quiet", "--bare")
        _git(self.root, "remote", "add", "origin", str(self.remote))
        _git(self.root, "push", "--quiet", "origin", "main")
        _git(self.root, "switch", "--quiet", "-c", "feat/x")
        self.one = self.commit("Addon/One.lua", "one\n", "feat: one")
        self.tool = self.commit("docs/tool.md", "tool\n", "chore: tool")
        self.two = self.commit("Addon/Two.lua", "two\n", "fix: two")
        self.gh = FakeGh(self.remote)
        patcher = mock.patch.object(_gh, "RUNNER", self.gh)
        patcher.start()
        self.addCleanup(patcher.stop)

    def commit(self, rel, content, message):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        _git(self.root, "add", rel)
        _git(self.root, "commit", "--quiet", "-m", message)
        return _git(self.root, "rev-parse", "HEAD")

    def plan(self, units=None, **over):
        units = units or [("one", "feat: one", [self.one, self.tool]), ("two", "fix: two", [self.two])]
        rows = []
        for slug, title, commits in units:
            (self.plans / f"{slug}.md").write_text(over.get("body", _BODY), encoding="utf-8")
            rows.append({"slug": slug, "title": title, "bodyFile": f"{slug}.md", "commits": commits})
        data = {"base": "main", "source": "feat/x", "sourceSha": None, "units": rows}
        data.update({k: v for k, v in over.items() if k != "body"})
        data["sourceSha"] = data["sourceSha"] or _git(self.root, "rev-parse", data["source"])
        path = self.plans / "plan.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def run_stack(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = stack.main([*args, "--root", str(self.root)])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def branches(self):
        return _git(self.root, "for-each-ref", "--format=%(refname:short)", "refs/heads/stack").splitlines()

    def remote_branches(self):
        return _git(self.remote, "for-each-ref", "--format=%(refname:short)", "refs/heads/stack").splitlines()


class TestCommits(StackCase):
    def test_lists_oldest_first_with_kind_and_packaged(self):
        code, out, err = self.run_stack("commits", "--json")
        self.assertEqual(code, 0, err)
        rows = json.loads(out)["commits"]
        self.assertEqual([r["sha"] for r in rows], [self.one, self.tool, self.two])
        self.assertEqual([r["playerFacing"] for r in rows], [True, False, True])
        self.assertEqual([r["packaged"] for r in rows], [True, False, True])

    def test_refuses_a_source_behind_its_base(self):
        _git(self.root, "switch", "--quiet", "main")
        self.commit("other.txt", "x\n", "chore: other")
        _git(self.root, "push", "--quiet", "origin", "main")
        code, _, err = self.run_stack("commits", "--source", "feat/x")
        self.assertEqual(code, 1)
        self.assertIn("rebase it first", err)

    def test_refuses_merge_commits(self):
        _git(self.root, "switch", "--quiet", "-c", "side", "main")
        self.commit("side.txt", "s\n", "chore: side")
        _git(self.root, "switch", "--quiet", "feat/x")
        _git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge", "side")
        code, _, err = self.run_stack("commits")
        self.assertEqual(code, 1)
        self.assertIn("merge commits", err)


class TestBuild(StackCase):
    def test_builds_a_chain_that_ends_at_the_source_tree(self):
        source = _git(self.root, "rev-parse", "feat/x")
        _git(self.root, "switch", "--quiet", "main")
        code, _, err = self.run_stack("build", "--plan", self.plan())
        self.assertEqual(code, 0, err)
        low, high = self.branches()
        self.assertEqual([low, high], ["stack/feat-x/01-one", "stack/feat-x/02-two"])
        self.assertEqual(_git(self.root, "rev-parse", f"{high}^{{tree}}"), _git(self.root, "rev-parse", "feat/x^{tree}"))
        _git(self.root, "merge-base", "--is-ancestor", low, high)
        self.assertEqual(_git(self.root, "rev-parse", "feat/x"), source)
        self.assertEqual(_git(self.root, "branch", "--show-current"), "main")
        self.assertEqual(_git(self.root, "worktree", "list").count("\n"), 0)
        self.assertEqual(self.remote_branches(), [])

    def test_reordering_independent_units_keeps_the_tree(self):
        units = [("two", "fix: two", [self.two]), ("one", "feat: one", [self.one, self.tool])]
        code, _, err = self.run_stack("build", "--plan", self.plan(units))
        self.assertEqual(code, 0, err)

    def test_regrouping_replaces_the_unpushed_branches(self):
        self.run_stack("build", "--plan", self.plan())
        units = [("a", "feat: one", [self.one]), ("b", "chore: tool", [self.tool]), ("c", "fix: two", [self.two])]
        code, _, err = self.run_stack("build", "--plan", self.plan(units))
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.branches()), 3)
        self.assertNotIn("stack/feat-x/01-one", self.branches())

    def test_refuses_a_branch_it_did_not_make(self):
        _git(self.root, "branch", "stack/feat-x/01-one", "main")
        code, _, err = self.run_stack("build", "--plan", self.plan())
        self.assertEqual(code, 1)
        self.assertIn("not left there by this script", err)
        self.assertEqual(_git(self.root, "rev-parse", "stack/feat-x/01-one"), _git(self.root, "rev-parse", "main"))

    def test_ordering_conflict_stops_and_names_the_dependency(self):
        three = self.commit("Addon/One.lua", "one changed\n", "fix: three")
        units = [("three", "fix: three", [three]), ("rest", "feat: one", [self.one, self.tool, self.two])]
        code, _, err = self.run_stack("build", "--plan", self.plan(units))
        self.assertEqual(code, 1)
        self.assertIn("ordering conflict", err)
        self.assertIn(f"{self.one[:10]} in rest", err)
        self.assertEqual(self.branches(), [])

    def test_tree_mismatch_creates_nothing(self):
        with mock.patch.object(stack, "_tree", side_effect=["a", "b"]):
            code, _, err = self.run_stack("build", "--plan", self.plan())
        self.assertEqual(code, 1)
        self.assertIn("differs from", err)
        self.assertEqual(self.branches(), [])

    def test_plan_problems_are_all_named(self):
        units = [("one", "feat: one", [self.one]), ("two", "feat: tool", [self.tool, self.one])]
        code, _, err = self.run_stack("build", "--plan", self.plan(units))
        self.assertEqual(code, 1)
        self.assertIn("already in one", err)
        self.assertIn("changes no packaged file", err)
        self.assertIn(f"in no unit: {self.two[:10]}", err)

    def test_body_must_be_final_text_from_the_template(self):
        body = "## Summary\nReplace this with a summary\n" + _FOOTER
        code, _, err = self.run_stack("build", "--plan", self.plan(body=body))
        self.assertEqual(code, 1)
        self.assertIn("placeholder", err)
        self.assertIn("footer", err)
        self.assertIn("template heading missing: ## Changes", err)

    def test_a_moved_source_needs_a_new_confirmation(self):
        path = self.plan()
        self.commit("late.txt", "l\n", "chore: late")
        code, _, err = self.run_stack("build", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("reconfirm", err)

    def test_one_unit_is_not_a_stack(self):
        code, _, err = self.run_stack("build", "--plan", self.plan([("a", "feat: a", [self.one, self.tool, self.two])]))
        self.assertEqual(code, 1)
        self.assertIn("two or more", err)


class TestSubmit(StackCase):
    def built(self):
        path = self.plan()
        code, _, err = self.run_stack("build", "--plan", path)
        self.assertEqual(code, 0, err)
        return path

    def test_opens_drafts_bottom_first_and_verifies_the_stack(self):
        path = self.built()
        code, out, err = self.run_stack("submit", "--plan", path, "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"stack": 9, "prs": [1, 2]})
        self.assertEqual([p["base"] for p in self.gh.prs.values()], ["main", "stack/feat-x/01-one"])
        self.assertTrue(all(p["draft"] and p["body"] == _BODY for p in self.gh.prs.values()))
        self.assertEqual(self.remote_branches(), self.branches())
        self.assertFalse([c for c in self.gh.calls if "merge" in c[1:3] or "--open" in c])

    def test_footer_added_by_linking_is_removed(self):
        self.gh.footer = True
        code, _, err = self.run_stack("submit", "--plan", self.built())
        self.assertEqual(code, 0, err)
        self.assertTrue(all(p["body"] == _BODY for p in self.gh.prs.values()))

    def test_link_that_exits_zero_without_a_stack_is_a_failure_and_reruns(self):
        path = self.built()
        self.gh.link_silently_fails = True
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("no stack", err)
        self.gh.link_silently_fails = False
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.gh.prs), 2)

    def test_a_failed_create_names_the_prs_already_open(self):
        path = self.built()
        self.gh.fail_create_at = 1
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("PRs so far: #1", err)

    def test_nothing_is_pushed_when_a_branch_moved(self):
        path = self.built()
        _git(self.root, "branch", "-f", "stack/feat-x/02-two", "main")
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("not where build left it", err)
        self.assertEqual(self.remote_branches(), [])
        self.assertEqual(self.gh.calls, [])

    def test_nothing_is_pushed_when_the_tip_tree_differs(self):
        path = self.built()
        with mock.patch.object(stack, "_tree", side_effect=["a", "b"]):
            code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("Nothing was pushed", err)
        self.assertEqual(self.remote_branches(), [])

    def test_someone_elses_remote_branch_is_not_updated(self):
        path = self.built()
        _git(self.root, "push", "--quiet", "origin", "main:refs/heads/stack/feat-x/01-one")
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("another commit", err)
        self.assertEqual(
            _git(self.remote, "rev-parse", "stack/feat-x/01-one"), _git(self.root, "rev-parse", "main")
        )

    def test_build_refuses_to_replace_pushed_branches(self):
        path = self.built()
        self.run_stack("submit", "--plan", path)
        code, _, err = self.run_stack("build", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("never rewrites a pushed branch", err)

    def test_submit_needs_a_matching_build(self):
        code, _, err = self.run_stack("submit", "--plan", self.plan())
        self.assertEqual(code, 1)
        self.assertIn("run build first", err)

    def theirs(self, **over):
        """An open PR submit did not open, at the first unit's pushed branch."""
        _git(self.root, "push", "--quiet", "origin", "stack/feat-x/01-one")
        row = {"head": "stack/feat-x/01-one", "base": "main", "title": "feat: one", "body": _BODY}
        self.gh.prs[1] = {**row, "draft": False, "state": "OPEN", **over}

    def assert_refused_before_push(self, path, text, pushed=()):
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn(text, err)
        self.assertEqual(self.remote_branches(), list(pushed))
        self.assertFalse([c for c in self.gh.calls if c[1:3] in (["pr", "create"], ["pr", "edit"])])

    def test_closed_and_old_merged_prs_do_not_block(self):  # F1
        path = self.built()
        head = "stack/feat-x/01-one"
        self.gh.extra_rows = [
            {"number": 80, "state": "CLOSED", "head": head, "headRefOid": self.one, "baseRefName": "main"},
            {"number": 81, "state": "MERGED", "head": head, "headRefOid": "0" * 40, "baseRefName": "main"},
        ]
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.gh.prs), 2)

    def test_a_unit_already_merged_refuses_before_the_push(self):  # F1
        path = self.built()
        sha = _git(self.root, "rev-parse", "stack/feat-x/01-one")
        self.gh.extra_rows = [
            {"number": 81, "state": "MERGED", "head": "stack/feat-x/01-one", "headRefOid": sha, "baseRefName": "main"}
        ]
        self.assert_refused_before_push(path, "#81 already merged")

    def advance_main(self):
        _git(self.root, "switch", "--quiet", "main")
        self.commit("other.txt", "x\n", "chore: other")
        _git(self.root, "push", "--quiet", "origin", "main")

    def test_a_partial_submit_finishes_after_main_advances(self):  # F2
        path = self.built()
        self.gh.fail_create_at = 1
        self.run_stack("submit", "--plan", path)
        self.advance_main()
        self.gh.fail_create_at = None
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 0, err)

    def test_a_resume_refuses_another_base(self):  # F11
        path = self.built()
        self.gh.fail_create_at = 1
        self.run_stack("submit", "--plan", path)
        _git(self.root, "push", "--quiet", "origin", "main:refs/heads/release")
        data = json.loads(Path(path).read_text())
        data["base"] = "release"
        Path(path).write_text(json.dumps(data))
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("built on main, not release", err)
        self.assertEqual(len(self.gh.prs), 1)

    def test_a_resume_on_the_same_base_goes_on(self):  # F11
        path = self.built()
        self.gh.fail_create_at = 1
        self.run_stack("submit", "--plan", path)
        self.gh.fail_create_at = None
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.gh.prs), 2)

    def test_an_unpushed_build_still_needs_the_latest_base(self):  # F2
        path = self.built()
        self.advance_main()
        self.assert_refused_before_push(path, "rebase it first")

    def test_a_partial_submit_refuses_a_changed_source(self):  # F2
        path = self.built()
        self.gh.fail_create_at = 1
        self.run_stack("submit", "--plan", path)
        _git(self.root, "switch", "--quiet", "feat/x")
        self.commit("late.txt", "l\n", "chore: late")
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("put feat/x back at", err)
        self.assertEqual(len(self.gh.prs), 1)

    def test_a_forks_pr_of_the_same_branch_name_is_ignored(self):  # F7
        path = self.built()
        row = {"number": 70, "state": "OPEN", "head": "stack/feat-x/01-one", "headRefOid": "0" * 40}
        self.gh.extra_rows = [{**row, "baseRefName": "main", "isCrossRepository": True}]
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 0, err)

    def test_push_publishes_no_tags(self):  # F8
        path = self.built()
        _git(self.root, "config", "push.followTags", "true")
        _git(self.root, "tag", "-a", "-m", "v1", "v1", "main")
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(_git(self.remote, "tag"), "")

    def test_another_prs_text_or_base_is_reported_not_overwritten(self):  # F9
        path = self.built()
        self.theirs(title="theirs", base="release")
        self.assert_refused_before_push(path, "#1: title, base differ", ["stack/feat-x/01-one"])
        self.assertEqual(self.gh.prs[1]["title"], "theirs")

    def test_a_matching_pr_from_elsewhere_is_adopted_unedited(self):  # F9
        path = self.built()
        self.theirs()
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.gh.prs), 2)
        self.assertFalse([c for c in self.gh.calls if c[1:3] == ["pr", "edit"]])

    def test_a_footer_on_another_pr_is_not_removed(self):  # F9
        path = self.built()
        self.theirs()
        self.gh.footer = True
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("#1: body differ", err)
        self.assertEqual(self.gh.prs[1]["body"], _BODY + _FOOTER)
        self.assertEqual(self.gh.prs[2]["body"], _BODY)

    def test_an_edit_to_a_pr_it_opened_survives_a_rerun(self):  # F9
        path = self.built()
        self.run_stack("submit", "--plan", path)
        self.gh.prs[2]["body"] = _BODY + "- the owner's line\n" + _FOOTER
        code, _, err = self.run_stack("submit", "--plan", path)
        self.assertEqual(code, 1)
        self.assertIn("#2: body differ", err)
        self.assertIn("owner's line", self.gh.prs[2]["body"])

    def test_a_missing_extension_stops_before_the_push(self):  # F10
        path = self.built()
        self.gh.no_extension = True
        self.assert_refused_before_push(path, "install github/gh-stack")


class TestEdges(StackCase):
    def test_non_ascii_packaged_file_counts(self):  # F3
        sha = self.commit("Addon/Ünï.lua", "u\n", "feat: unicode")
        code, out, err = self.run_stack("commits", "--json")
        self.assertEqual(code, 0, err)
        row = json.loads(out)["commits"][-1]
        self.assertEqual((row["sha"], row["files"], row["packaged"]), (sha, ["Addon/Ünï.lua"], True))

    def test_a_source_name_without_ascii_still_makes_branches(self):  # F4
        _git(self.root, "branch", "-m", "функция")
        code, _, err = self.run_stack("build", "--plan", self.plan(source="функция", sourceSha=self.two))
        self.assertEqual(code, 0, err)
        self.assertRegex(self.branches()[0], r"^stack/src-[0-9a-f]{8}/01-one$")

    def test_a_failure_between_branches_can_be_rebuilt(self):  # F5
        path = self.plan()
        real = stack._git

        def flaky(root, *args):
            if args[:2] == ("branch", "--no-track") and args[2].endswith("02-two"):
                raise SystemExit(1)
            return real(root, *args)

        with mock.patch.object(stack, "_git", flaky):
            self.run_stack("build", "--plan", path)
        self.assertEqual(len(self.branches()), 1)
        code, _, err = self.run_stack("build", "--plan", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.branches()), 2)

    def test_a_base_that_looks_like_an_option_is_refused(self):  # F6
        code, _, err = self.run_stack("commits", "--base=--upload-pack=x")
        self.assertEqual(code, 2)
        self.assertIn("not a branch name", err)


if __name__ == "__main__":
    unittest.main()
