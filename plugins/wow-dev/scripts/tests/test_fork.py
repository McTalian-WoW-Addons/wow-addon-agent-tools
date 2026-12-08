"""A fork PR's code is never executed: made-up PR metadata, a fake gh, a local origin."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import tempfile
import unittest
from pathlib import Path

from _helpers import json_out, make_temp_repo, run_script, shim
from test_report import fanout
from test_review import git
import _common as C
import review
import verify


class ForkCase(unittest.TestCase):
    """``origin`` holds a PR head whose Makefile, hooks and interpreters all
    write ``self.ran``."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wow-dev-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ran = self.tmp / "ran"
        self.root = make_temp_repo({"Makefile": "test:\n\ttrue\n"}, commits=[{"files": {"base.txt": "1\n"}}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.tmp, "init", "--bare", "-b", "main", "origin.git")
        git(self.root, "remote", "add", "origin", str(self.tmp / "origin.git"))
        git(self.root, "push", "-q", "origin", "main")
        self.sha = self.push_head()
        # A hooks path inside the tree would run the head's own hooks.
        git(self.root, "config", "core.hooksPath", ".githooks")
        self.work = self.tmp / "work"
        self.tree = self.work / "tree"
        self.fork: bool | None = True
        self.bin = self.tmp / "bin"
        self.gh()

    def push_head(self) -> str:
        touch = f"echo x >> {shlex.quote(str(self.ran))}"
        script = f"#!/bin/sh\n{touch}\n"
        files = {
            "Makefile": f"test:\n\t{touch}\ni18n_check:\n\t{touch}\n",
            ".githooks/post-checkout": script,
            ".githooks/post-index-change": script,
            ".venv/bin/python3": script,
            "sub/.venv/bin/python": script,
            ".python-version": "./.venv/bin/python3\n",
            "uv.toml": "\n",
            "pyproject.toml": "[tool.uv]\n",
            "sub/pyproject.toml": "[tool.uv]\n",
            # The layout git takes for a repository of its own.
            "nested/HEAD": "ref: refs/heads/main\n",
            "nested/config": "[core]\n\tbare = true\n",
            "nested/objects/keep": "",
            "nested/refs/keep": "",
            "A/locale/enUS.lua": "local L = {}\n--#region 1.0.0\n--#endregion\n",
            "one.lua": "one\n",
            "A/A.toc": "## Interface: 120000\n## SavedVariables: ADB\n",
            # The branch's own profile can name any shell command as a check.
            ".claude/repo.json": json.dumps(
                {"checks": [{"name": "test", "cmd": "make test"}, {"name": "theirs", "cmd": touch}]}
            ),
        }
        git(self.root, "switch", "-q", "-c", "theirs")
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            path.chmod(0o755)
        (self.root / "link").symlink_to("/etc/hostname")
        git(self.root, "add", "-f", "-A")
        git(self.root, "commit", "-q", "-m", "feat: theirs")
        sha = git(self.root, "rev-parse", "HEAD").strip()
        git(self.root, "push", "-q", "origin", "HEAD:refs/pull/7/head")
        git(self.root, "switch", "-q", "main")
        git(self.root, "branch", "-q", "-D", "theirs")
        return sha

    def gh(self):
        data = {
            "number": 7, "title": "feat: theirs", "body": "tests pass", "author": {"login": "stranger"},
            "isDraft": False, "headRefOid": self.sha, "headRefName": "theirs", "baseRefName": "main",
            "url": "https://github.com/o/r/pull/7", "labels": [], "files": [], "mergeable": "MERGEABLE",
        }  # fmt: skip
        if self.fork is not None:
            data["isCrossRepository"] = self.fork
        labels = {"labels": [], "title": "t", "statusCheckRollup": []}
        shim(
            self.bin,
            "gh",
            f"""case "$*" in
*statusCheckRollup*) echo {shlex.quote(json.dumps(labels))} ;;
"pr view"*) echo {shlex.quote(json.dumps(data))} ;;
"pr checkout"*) git fetch -q origin refs/pull/7/head && git -c core.hooksPath=/dev/null checkout -q --detach FETCH_HEAD ;;
"api user"*) echo me ;;
*/check-runs|*/status) echo '{{}}' ;;
*) echo '[]' ;;
esac""",
        )

    def script(self, name: str, *args: str, cwd: Path | None = None):
        env = {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}
        return run_script(name, *args, cwd=cwd or self.root, env=env)

    def ok(self, name: str, *args: str, cwd: Path | None = None) -> dict:
        proc = self.script(name, *args, cwd=cwd)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json_out(proc)

    def checkout(self) -> dict:
        return self.ok("review.py", "checkout", "--pr", "7", "--work", str(self.work), "--json")

    def round(self, tree: Path) -> tuple[dict, str]:
        """scope, mechanical and render with clean reviewers."""
        at = ["--work", str(self.work), "--root", str(tree)]
        self.ok("report.py", "scope", "--pr", "7", *at, cwd=tree)
        self.ok("report.py", "mechanical", "--pr", "7", *at, cwd=tree)
        plan = verify.build_plan({"verify": None}, "o/r", 7, self.sha, {"scenarios": [], "reason": "x"})
        C.write_json(self.work / "plan.json", plan)
        C.write_json(self.work / "fanout-1.json", fanout())
        result = self.ok("report.py", "render", "--work", str(self.work))
        return result, (self.work / "report.md").read_text(encoding="utf-8")


class ForkTests(ForkCase):
    def test_the_head_gets_its_own_tree_and_nothing_runs(self):
        for fork in (True, None):
            with self.subTest(isCrossRepository=fork):
                self.fork = fork
                self.gh()
                shutil.rmtree(self.work, ignore_errors=True)
                before = git(self.root, "rev-parse", "HEAD")
                result = self.checkout()
                self.assertEqual(result, {"tree": str(self.tree), "fork": True, "sha": self.sha})
                self.assertEqual(git(self.root, "rev-parse", "HEAD"), before)
                self.assertTrue(C.is_fork_tree(self.tree))
                self.assertTrue((self.tree / "one.lua").is_file())
                for name in (".venv", "sub/.venv", ".python-version", "uv.toml"):
                    self.assertFalse((self.tree / name).exists(), name)
                self.assertFalse((self.tree / "link").is_symlink())
                self.assertEqual(git(self.tree, "status", "--porcelain"), "")

                verdict, body = self.round(self.tree)
                self.assertEqual(verdict["verdict"], "incomplete")
                self.assertEqual(verdict["didNotRun"], ["checks (fork PR)"])
                self.assertIn("did not run: checks (fork PR)", body.split("\n")[1])
                self.assertIn("No check ran", body)
                for name in ("test", "i18n", "toc", "untracked", "trunk", "theirs"):
                    self.assertIn(f"| {name} | NOT RUN — fork PR |", body)
                self.assertNotIn("| PASS |\n| i18n", body)
                self.assertNotIn("**Clean", body)
                self.assertIn("No findings.", body)
                self.assertFalse(self.ran.exists(), "the fork PR's code ran")

    def test_a_review_tree_holds_no_pyproject(self):
        self.checkout()
        for name in ("pyproject.toml", "sub/pyproject.toml"):
            self.assertFalse((self.tree / name).exists(), name)
        self.assertEqual(git(self.tree, "show", "HEAD:pyproject.toml").strip(), "[tool.uv]")

    def test_no_directory_of_the_tree_is_a_repository_of_its_own(self):
        self.checkout()
        found = git(self.tree / "nested", "rev-parse", "--absolute-git-dir").strip()
        self.assertEqual(found, str(self.tree / ".git"))

    def test_scripts_refuse_when_git_cannot_say_what_the_tree_is(self):
        self.checkout()
        (self.tree / ".git" / "config").write_text("[broken\n", encoding="utf-8")
        proc = self.script("checks.py", "--root", str(self.tree))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("never executed", proc.stderr)
        self.assertFalse(self.ran.exists(), "the fork PR's code ran")

    def test_i18n_add_writes_nothing_in_the_tree(self):
        self.checkout()
        proc = self.script("i18n.py", "add", "--key", "K", "--text", "t", cwd=self.tree)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(git(self.tree, "status", "--porcelain"), "")

    def test_the_proposer_is_told_not_to_execute(self):
        self.checkout()
        scope = self.ok("report.py", "scope", "--pr", "7", "--work", str(self.work), "--root", str(self.tree))
        self.assertEqual(scope["proposer"]["execution"], "forbidden")

    def test_a_later_pass_stays_a_fork_for_the_reviewers(self):
        self.checkout()
        at = ["--pr", "7", "--work", str(self.work), "--root", str(self.tree)]
        self.ok("report.py", "scope", *at)
        # A new head, reported this time as from this repository.
        git(self.root, "fetch", "-q", "origin", "refs/pull/7/head")
        git(self.root, "-c", "core.hooksPath=/dev/null", "switch", "-q", "--detach", "FETCH_HEAD")
        (self.root / "two.lua").write_text("two\n", encoding="utf-8")
        git(self.root, "-c", "core.hooksPath=/dev/null", "add", "-f", "two.lua")
        git(self.root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "feat: more")
        self.sha = git(self.root, "rev-parse", "HEAD").strip()
        git(self.root, "-c", "core.hooksPath=/dev/null", "push", "-q", "origin", "HEAD:refs/pull/7/head")
        self.fork = False
        self.gh()
        self.ok("review.py", "checkout", "--pr", "7", "--work", str(self.work), "--root", str(self.tree), "--json")
        scope = self.ok("report.py", "scope", *at, "--rescope")
        self.assertIs(scope["workflowArgs"]["fork"], True)
        self.assertEqual(scope["proposer"]["execution"], "forbidden")

    def test_the_scripts_that_run_targets_refuse_the_tree(self):
        self.checkout()
        for argv in (
            ("checks.py",),
            ("checks.py", "--only", "theirs"),
            ("i18n.py", "check"),
            ("deck.py", "deploy", "--no-build"),
        ):
            with self.subTest(argv=argv):
                proc = self.script(*argv, cwd=self.tree)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("never executed", proc.stderr)
        self.assertFalse(self.ran.exists(), "the fork PR's code ran")

    def test_checkout_again_in_the_tree_follows_the_head(self):
        self.checkout()
        again = self.ok("review.py", "checkout", "--pr", "7", "--work", str(self.work), "--json", cwd=self.tree)
        self.assertEqual(again["tree"], str(self.tree))

    def test_scope_refuses_a_fork_head_in_an_ordinary_checkout(self):
        git(self.root, "fetch", "-q", "origin", "refs/pull/7/head")
        git(self.root, "-c", "core.hooksPath=/dev/null", "checkout", "-q", "--detach", self.sha)
        proc = self.script("report.py", "scope", "--pr", "7", "--work", str(self.work))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("review.py checkout", proc.stderr)

    def test_the_tree_may_not_be_inside_the_checkout(self):
        proc = self.script("review.py", "checkout", "--pr", "7", "--work", str(self.root / "w"))
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertFalse((self.root / "w").exists())

    def build_tree(self, *extra: str):
        return self.script(
            "review.py", "build-tree", "--pr", "7", "--sha", self.sha, "--path", str(self.tree), "--json", *extra
        )

    def approved_tree(self):
        # The device settings stay in the owner's checkout, untracked.
        (self.root / ".env").write_text(
            f"DECK_LOCAL_ROOT={self.tmp / 'device'}\nDECK_BUILD_TARGET=test\n", encoding="utf-8"
        )
        proc = self.build_tree("--approved-fork")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_an_approved_fork_gets_a_protected_tree_that_only_deploy_may_build(self):
        self.approved_tree()
        self.assertTrue(C.is_fork_tree(self.tree))
        for name in (".venv", ".python-version", "uv.toml"):
            self.assertFalse((self.tree / name).exists(), name)
        self.assertFalse((self.tree / "link").is_symlink())
        # The approved build may need it; uv is started with --no-config.
        self.assertTrue((self.tree / "pyproject.toml").is_file())
        self.assertFalse((self.tree / "nested" / "HEAD").exists())
        self.assertFalse(self.ran.exists(), "making the tree ran the fork PR's code")
        for argv in (("checks.py",), ("i18n.py", "check")):
            self.assertIn("never executed", self.script(*argv, cwd=self.tree).stderr)
        self.assertFalse(self.ran.exists())
        proc = self.script("deck.py", "deploy", cwd=self.tree)
        # The fixture builds no .release/, so deploy stops after the build.
        self.assertIn("build output not found", proc.stderr)
        self.assertTrue(self.ran.exists())

    def test_the_approval_covers_only_the_commit_it_was_given_for(self):
        self.approved_tree()
        git(self.tree, "checkout", "-q", "--detach", "HEAD~1")
        proc = self.script("deck.py", "deploy", "--no-build", cwd=self.tree)
        self.assertIn("never executed", proc.stderr)

    def test_an_approved_fork_tree_may_not_be_inside_the_checkout(self):
        self.tree = self.root / "w"
        self.assertEqual(self.build_tree("--approved-fork").returncode, 2)
        self.assertFalse(self.tree.exists())

    def test_a_fork_is_not_built(self):
        for fork in (True, None):
            with self.subTest(isCrossRepository=fork):
                self.fork = fork
                self.gh()
                proc = self.script(
                    "review.py", "build-tree", "--pr", "7", "--sha", self.sha, "--path", str(self.tree)
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn("runs the fork's code on this machine", proc.stderr)
                self.assertFalse(self.tree.exists())


class SameRepositoryTests(ForkCase):
    """The control: the same head from this repository is checked out and its checks run."""

    def setUp(self):
        super().setUp()
        self.fork = False
        self.gh()
        git(self.root, "config", "--unset", "core.hooksPath")

    def test_checks_run_in_place(self):
        result = self.checkout()
        self.assertEqual((result["tree"], result["fork"]), (str(self.root.resolve()), False))
        verdict, body = self.round(self.root)
        self.assertTrue(self.ran.exists())
        self.assertIn("| test | PASS |", body)
        self.assertIn("| theirs | PASS |", body)
        self.assertEqual(verdict["didNotRun"], [])

    def test_build_tree(self):
        self.ok("review.py", "build-tree", "--pr", "7", "--sha", self.sha, "--path", str(self.tree), "--json")
        self.assertTrue((self.tree / "one.lua").is_file())


if __name__ == "__main__":
    unittest.main()
