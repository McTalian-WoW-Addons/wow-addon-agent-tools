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

    def __call__(self, argv, cwd):
        self.calls.append(argv)
        opt = lambda name: argv[argv.index(name) + 1]
        kind = argv[1:3]
        if kind == ["pr", "list"]:
            head = opt("--head")
            return _done(json.dumps([self._row(n) for n, p in self.prs.items() if p["head"] == head]))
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
        if kind == ["stack", "link"]:
            numbers = [int(a) for a in argv[5:]]
            if self.link_silently_fails:
                return _done("Failed to create stack on GitHub:\n")
            self.stacks.append(numbers)
            if self.footer:
                for n in numbers:
                    self.prs[n]["body"] += "\n---\nStack created with GitHub Stacks CLI\n"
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
        sha = _git(self.remote, "rev-parse", f"refs/heads/{p['head']}")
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
        data = {"base": "main", "source": "feat/x", "sourceSha": _git(self.root, "rev-parse", "feat/x"), "units": rows}
        data.update({k: v for k, v in over.items() if k != "body"})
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
        body = "## Summary\nReplace this with a summary\nStack created with GitHub Stacks CLI\n"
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


if __name__ == "__main__":
    unittest.main()
