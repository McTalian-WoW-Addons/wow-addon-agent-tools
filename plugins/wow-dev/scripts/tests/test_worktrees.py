"""Tests for worktrees.py: throwaway git repos with a local origin and a fake gh.

Every repository here lives in a temp directory; nothing touches a real one.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _helpers
import _gh
import worktrees as W

DAY = 86400


class FakeGh:
    """Answers ``gh pr list --head <branch>`` and ``--search <sha> is:pr`` from a dict; ``fail`` exits 1."""

    def __init__(self):
        self.prs: dict[str, list[dict]] = {}
        self.fail = False
        self.calls: list[list[str]] = []

    def __call__(self, argv, cwd):
        self.calls.append(argv)
        if self.fail:
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
        if "--search" in argv:
            sha = argv[argv.index("--search") + 1].split()[0]
            found = [p for prs in self.prs.values() for p in prs if p["headRefOid"] == sha]
            return subprocess.CompletedProcess(argv, 0, json.dumps(found), "")
        branch = argv[argv.index("--head") + 1]
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.prs.get(branch, [])), "")

    def add(self, branch: str, number: int, state: str, head: str, base: str = "main") -> None:
        merged = "2026-01-01T00:00:00Z" if state == "MERGED" else None
        pr = {"number": number, "state": state, "headRefOid": head, "mergedAt": merged}
        pr["baseRefName"] = base
        self.prs.setdefault(branch, []).append(pr)


class SweepCase(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(
            os.environ, {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        )
        env.start()
        self.addCleanup(env.stop)
        self.tmp = Path(tempfile.mkdtemp(prefix="wow-dev-sweep-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        seed = _helpers.make_temp_repo(
            {}, commits=[{"files": {".gitignore": ".claude/worktrees/\n"}, "message": "chore: a"}]
        )
        self.addCleanup(shutil.rmtree, seed, True)
        self.origin = self.tmp / "origin.git"
        self.main = self.tmp / "main"
        self.git(self.tmp, "clone", "-q", "--bare", str(seed), str(self.origin))
        self.git(self.tmp, "clone", "-q", str(self.origin), str(self.main))
        for key, value in (("user.name", "T"), ("user.email", "t@example.com")):
            self.git(self.main, "config", key, value)
        self.git(self.main, "config", "commit.gpgsign", "false")
        self.gh = FakeGh()
        runner = mock.patch.object(_gh, "RUNNER", self.gh)
        runner.start()
        self.addCleanup(runner.stop)

    # helpers --------------------------------------------------------------

    def git(self, cwd: Path, *args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"git {args}: {proc.stderr}")
        return proc.stdout.strip()

    def commit(self, tree: Path, name: str) -> str:
        (tree / name).write_text(name, encoding="utf-8")
        self.git(tree, "add", name)
        self.git(tree, "commit", "-q", "-m", f"chore: {name}")
        return self.git(tree, "rev-parse", "HEAD")

    def tree(self, name: str) -> Path:
        path = self.main / ".claude" / "worktrees" / name
        self.git(self.main, "worktree", "add", "-q", "--no-track", "-b", name, str(path), W.BASE)
        return path

    def push(self, tree: Path, branch: str) -> None:
        self.git(tree, "push", "-q", "-u", "origin", branch)

    def delete_remote(self, branch: str) -> None:
        self.git(self.origin, "branch", "-q", "-D", branch)

    def merged(self, name: str) -> Path:
        """A worktree whose commit reached origin/main through a merge commit."""
        path = self.tree(name)
        self.commit(path, f"{name}.txt")
        self.push(path, name)
        self.git(self.main, "fetch", "-q", "origin")
        self.git(self.main, "switch", "-q", "--detach", W.BASE)
        self.git(self.main, "merge", "-q", "--no-ff", "-m", "chore: merge", name)
        self.git(self.main, "push", "-q", "origin", "HEAD:main")
        self.git(self.main, "switch", "-q", "main")
        return path

    def squashed(self, name: str) -> tuple[Path, str]:
        """A worktree whose PR was squash-merged and whose remote branch is gone."""
        path = self.tree(name)
        sha = self.commit(path, f"{name}.txt")
        self.push(path, name)
        self.delete_remote(name)
        self.gh.add(name, 7, "MERGED", sha)
        return path, sha

    def sweep(self, apply: bool = False, idle_days: int = 3, later: int = 10, cwd=None) -> dict:
        return W.sweep(cwd or self.main, apply, idle_days, now=time.time() + later * DAY)

    def row(self, result: dict, name: str) -> dict:
        found = [r for r in result["rows"] if r["name"] == name]
        self.assertEqual(len(found), 1, result["rows"])
        return found[0]

    def verdict(self, result: dict, name: str) -> tuple[str, str]:
        row = self.row(result, name)
        return row["action"], row["reason"]

    def branches(self) -> set[str]:
        return {name for name, _ in W.local_branches(self.main)}

    def recovery(self, result: dict) -> dict:
        return json.loads(Path(result["recoveryFile"]).read_text(encoding="utf-8"))


class ClassifyTest(SweepCase):
    def test_merged_worktree_is_removable(self):
        self.merged("done")
        result = self.sweep()
        self.assertEqual(self.verdict(result, "done"), ("removable", "merged"))
        self.assertIsNone(result["recoveryFile"])
        self.assertEqual(result["count"], {"removable": 1, "keep": 0, "report": 0})

    def test_squash_merged_pr_is_removable(self):
        _, sha = self.squashed("squashed")
        row = self.row(self.sweep(), "squashed")
        self.assertEqual((row["action"], row["reason"]), ("removable", "pr-merged"))
        self.assertEqual(row["pr"], {"number": 7, "state": "MERGED", "headSha": sha})

    def test_squash_merged_branch_that_tracked_the_base(self):
        path = self.tree("tracked")
        self.git(path, "branch", "-q", "--set-upstream-to", W.BASE)
        self.gh.add("tracked", 8, "MERGED", self.commit(path, "t.txt"))
        self.assertEqual(self.verdict(self.sweep(), "tracked"), ("removable", "pr-merged"))

    def test_newest_pr_decides(self):
        _, sha = self.squashed("again")
        self.gh.add("again", 9, "CLOSED", sha)
        self.assertEqual(self.verdict(self.sweep(), "again"), ("report", "pr-closed"))

    def test_no_commits_is_removable(self):
        self.tree("empty")
        self.assertEqual(self.verdict(self.sweep(), "empty"), ("removable", "no-commits"))

    def test_dirty_is_reported(self):
        (self.tree("untracked") / "new.txt").write_text("x", encoding="utf-8")
        (self.tree("modified") / ".gitignore").write_text("x", encoding="utf-8")
        result = self.sweep()
        self.assertEqual(self.verdict(result, "untracked"), ("report", "dirty"))
        self.assertEqual(self.verdict(result, "modified"), ("report", "dirty"))

    def test_untracked_files_count_even_when_status_hides_them(self):
        self.git(self.main, "config", "status.showUntrackedFiles", "no")
        (self.tree("hidden") / "new.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self.verdict(self.sweep(), "hidden"), ("report", "dirty"))

    def test_check_record_alone_is_not_dirty(self):
        path = self.tree("checked")
        (path / ".claude").mkdir()
        (path / ".claude" / ".last-checks.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.verdict(self.sweep(), "checked"), ("removable", "no-commits"))
        (path / ".claude" / "other.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.verdict(self.sweep(), "checked"), ("report", "dirty"))

    def test_operation_in_progress_is_dirty(self):
        path = self.tree("bisecting")
        self.git(path, "bisect", "start")
        self.assertEqual(self.verdict(self.sweep(), "bisecting"), ("report", "dirty"))

    def test_unpushed_without_upstream(self):
        self.commit(self.tree("local"), "l.txt")
        self.assertEqual(self.verdict(self.sweep(), "local"), ("report", "unpushed"))

    def test_unpushed_beyond_upstream(self):
        path = self.tree("ahead")
        self.commit(path, "one.txt")
        self.push(path, "ahead")
        self.gh.add("ahead", 3, "OPEN", self.commit(path, "two.txt"))
        self.assertEqual(self.verdict(self.sweep(), "ahead"), ("report", "unpushed"))

    def test_commit_contained_in_a_pr_head_is_not_unpushed(self):
        path = self.tree("behind")
        first = self.commit(path, "one.txt")
        later = self.commit(path, "two.txt")
        self.git(path, "reset", "-q", "--hard", first)
        self.gh.add("behind", 4, "MERGED", later)
        self.assertEqual(self.verdict(self.sweep(), "behind"), ("report", "unclassified"))

    def test_open_pr_is_kept(self):
        path = self.tree("open")
        sha = self.commit(path, "o.txt")
        self.push(path, "open")
        self.gh.add("open", 5, "OPEN", sha)
        self.assertEqual(self.verdict(self.sweep(), "open"), ("keep", "open-pr"))

    def test_closed_pr_is_reported(self):
        path = self.tree("closed")
        sha = self.commit(path, "c.txt")
        self.push(path, "closed")
        self.gh.add("closed", 6, "CLOSED", sha)
        self.assertEqual(self.verdict(self.sweep(), "closed"), ("report", "pr-closed"))

    def test_pr_head_under_another_branch_name_is_found(self):
        path = self.tree("renamed")
        sha = self.commit(path, "r.txt")
        self.gh.add("other-name", 11, "MERGED", sha)
        self.assertEqual(self.verdict(self.sweep(), "renamed"), ("removable", "pr-merged"))

    def test_closed_pr_under_another_branch_name_is_only_reported(self):
        path = self.tree("renamed")
        self.gh.add("other-name", 12, "CLOSED", self.commit(path, "r.txt"))
        row = self.row(self.sweep(), "renamed")
        self.assertEqual((row["action"], row["reason"]), ("report", "pr-closed"))
        self.assertEqual(row["pr"]["number"], 12)

    def test_open_pr_under_another_branch_name_keeps(self):
        path = self.tree("renamed")
        self.gh.add("other-name", 13, "OPEN", self.commit(path, "r.txt"))
        self.assertEqual(self.verdict(self.sweep(), "renamed"), ("keep", "open-pr"))

    def test_reused_branch_name_matches_the_older_merged_pr(self):
        _, sha = self.squashed("reused")
        self.gh.add("reused", 14, "CLOSED", "0" * 40)
        row = self.row(self.sweep(), "reused")
        self.assertEqual((row["action"], row["reason"]), ("removable", "pr-merged"))
        self.assertEqual(row["pr"]["number"], 7)

    def test_a_lookup_by_commit_only_happens_when_the_name_gives_no_match(self):
        self.squashed("plain")
        self.sweep()
        self.assertFalse(any("--search" in c for c in self.gh.calls))

    def test_pushed_without_pr_is_unclassified(self):
        path = self.tree("pushed")
        self.commit(path, "p.txt")
        self.push(path, "pushed")
        self.assertEqual(self.verdict(self.sweep(), "pushed"), ("report", "unclassified"))

    def test_locked_is_kept(self):
        self.git(self.main, "worktree", "lock", str(self.tree("locked")))
        self.assertEqual(self.verdict(self.sweep(), "locked"), ("keep", "locked"))

    def test_recent_is_kept(self):
        self.tree("fresh")
        self.assertEqual(self.verdict(self.sweep(later=0), "fresh"), ("keep", "recent"))

    def test_recent_directory_alone_is_enough(self):
        path = self.tree("touched")
        later = time.time() + 10 * DAY
        os.utime(path, (later, later))
        self.assertEqual(self.verdict(self.sweep(), "touched"), ("keep", "recent"))

    def test_prunable_is_reported(self):
        shutil.rmtree(self.tree("gone"))
        result = self.sweep()
        self.assertEqual(self.verdict(result, "gone"), ("report", W.PRUNABLE_REASON))
        self.assertEqual([r["name"] for r in result["rows"]], ["gone"])

    def test_current_is_kept(self):
        path = self.tree("here")
        self.assertEqual(self.verdict(self.sweep(cwd=path), "here"), ("keep", "current"))

    def test_process_inside_is_in_use(self):
        path = self.tree("busy")
        (path / "sub").mkdir()
        proc = subprocess.Popen(["sleep", "30"], cwd=path / "sub")
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        if W.process_cwds() is None:
            self.skipTest("no readable /proc")
        self.assertEqual(self.verdict(self.sweep(), "busy"), ("keep", "in-use"))

    def test_unreadable_proc_keeps(self):
        self.tree("blind")
        with mock.patch.object(W, "PROC", self.tmp / "no-proc"):
            self.assertEqual(self.verdict(self.sweep(), "blind"), ("keep", "in-use"))

    def test_nested_worktree_protects_its_parent(self):
        outer = self.tree("outer")
        inner = outer / ".claude" / "worktrees" / "inner"
        self.git(self.main, "worktree", "add", "-q", "-b", "inner", str(inner), W.BASE)
        self.assertEqual(
            self.verdict(self.sweep(), "outer"), ("report", "unclassified: contains another worktree")
        )

    def test_detached_review_worktree_at_a_pushed_commit(self):
        author = self.tree("author")
        sha = self.commit(author, "a.txt")
        self.push(author, "author")
        review = self.tmp / "review"
        self.git(self.main, "worktree", "add", "-q", "--detach", str(review), sha)
        self.assertEqual(self.verdict(self.sweep(), "review"), ("report", "unclassified"))

    def test_detached_commit_on_no_remote_is_unpushed(self):
        review = self.tmp / "lonely"
        self.git(self.main, "worktree", "add", "-q", "--detach", str(review), W.BASE)
        self.commit(review, "d.txt")
        self.assertEqual(self.verdict(self.sweep(), "lonely"), ("report", "unpushed"))

    def test_loose_branches_get_rows_and_main_does_not(self):
        self.git(self.main, "branch", "loose", W.BASE)
        self.git(self.main, "switch", "-q", "-c", "parked")
        result = self.sweep()
        self.assertEqual([r["name"] for r in result["rows"]], ["loose"])
        row = self.row(result, "loose")
        self.assertEqual((row["kind"], row["path"], row["reason"]), ("branch", None, "no-commits"))

    def test_run_from_a_linked_worktree_uses_the_main_checkout(self):
        here = self.tree("here")
        self.tree("other")
        result = self.sweep(cwd=here)
        self.assertEqual({r["name"] for r in result["rows"]}, {"here", "other"})

    def test_fetch_failure_keeps_everything(self):
        self.merged("done")
        self.git(self.main, "branch", "loose", W.BASE)
        self.git(self.main, "remote", "set-url", "origin", str(self.tmp / "missing.git"))
        result = self.sweep(apply=True)
        self.assertEqual({(r["action"], r["reason"]) for r in result["rows"]}, {("keep", "fetch-failed")})
        self.assertEqual(len(result["rows"]), 2)
        self.assertIsNone(result["recoveryFile"])

    def test_gh_failure_keeps(self):
        self.tree("empty")
        self.gh.fail = True
        self.assertEqual(self.verdict(self.sweep(), "empty"), ("keep", "gh-failed"))

    def test_unreadable_pr_facts_keep(self):
        self.tree("odd")
        self.gh.prs["odd"] = [{"state": "OPEN"}]
        self.assertEqual(self.verdict(self.sweep(), "odd"), ("keep", "unreadable"))


class ProtectedBranchTest(SweepCase):
    def hold(self, branch: str) -> Path:
        """A linked worktree with *branch* checked out; the main checkout moves aside."""
        self.git(self.main, "switch", "-q", "-c", "parked")
        path = self.tmp / f"holds-{branch}"
        if branch not in self.branches():
            self.git(self.main, "branch", "--no-track", branch, W.BASE)
        self.git(self.main, "worktree", "add", "-q", str(path), branch)
        return path

    def remote_default(self, branch: str) -> None:
        self.git(self.origin, "branch", branch, "main")
        self.git(self.origin, "symbolic-ref", "HEAD", f"refs/heads/{branch}")

    def assert_survives(self, path: Path, branch: str) -> None:
        result = self.sweep(apply=True)
        self.assertEqual(self.verdict(result, path.name), ("report", "protected-branch"))
        self.assertTrue(path.exists())
        self.assertIn(branch, self.branches())

    def test_worktree_holding_main_is_reported(self):
        self.assert_survives(self.hold("main"), "main")

    def test_worktree_holding_master_is_reported(self):
        self.assert_survives(self.hold("master"), "master")

    def test_worktree_holding_the_remote_default_is_reported(self):
        self.remote_default("develop")
        self.assert_survives(self.hold("develop"), "develop")

    def test_branch_named_by_local_origin_head_is_protected(self):
        self.git(self.origin, "branch", "trunk", "main")
        self.git(self.main, "fetch", "-q", "origin")
        self.git(self.main, "remote", "set-head", "origin", "trunk")
        self.assert_survives(self.hold("trunk"), "trunk")

    def test_loose_default_branch_gets_no_row(self):
        self.remote_default("develop")
        self.git(self.main, "branch", "--no-track", "develop", W.BASE)
        self.assertEqual(self.sweep(apply=True)["rows"], [])
        self.assertIn("develop", self.branches())

    def test_unknown_default_branch_keeps_everything(self):
        self.tree("empty")
        self.git(self.main, "remote", "set-head", "origin", "--delete")
        self.git(self.origin, "symbolic-ref", "HEAD", "refs/heads/unborn")
        self.assertEqual(
            self.verdict(self.sweep(), "empty"), ("keep", "no-default: origin/HEAD unreadable")
        )


class MergedElsewhereTest(SweepCase):
    def stacked(self) -> tuple[Path, str]:
        path, sha = self.squashed("child")
        self.gh.prs["child"][0]["baseRefName"] = "parent"
        return path, sha

    def test_merged_into_another_branch_without_an_origin_ref_is_reported(self):
        path, _ = self.stacked()
        result = self.sweep(apply=True)
        self.assertEqual(
            self.verdict(result, "child"),
            ("report", "pr-merged-elsewhere: into parent, commit on no origin ref"),
        )
        self.assertTrue(path.exists())
        self.assertIn("child", self.branches())

    def test_merged_into_another_branch_that_still_holds_the_commit_is_removable(self):
        _, sha = self.stacked()
        self.git(self.main, "push", "-q", "origin", f"{sha}:refs/heads/parent")
        self.assertEqual(self.verdict(self.sweep(), "child"), ("removable", "pr-merged"))

    def test_unknown_pr_base_keeps(self):
        self.squashed("child")
        del self.gh.prs["child"][0]["baseRefName"]
        self.assertEqual(self.verdict(self.sweep(), "child"), ("keep", "unreadable"))

    def test_the_base_is_requested(self):
        self.tree("empty")
        self.sweep()
        self.assertIn("baseRefName", self.gh.calls[0][-1])


class HeldBranchTest(SweepCase):
    def history(self) -> None:
        for name in ("h1", "h2", "h3"):
            self.commit(self.main, name)
        self.git(self.main, "push", "-q", "origin", "main")

    def stop_rebase(self, tree: Path, *args: str) -> None:
        proc = subprocess.run(
            ["git", "rebase", "-f", "--exec", "false", *args], cwd=tree, capture_output=True
        )
        self.assertNotEqual(proc.returncode, 0)

    def names(self) -> list[str]:
        return [r["name"] for r in self.sweep()["rows"]]

    def test_branch_being_rebased_gets_no_row(self):
        self.history()
        self.stop_rebase(self.tree("rebasing"), "HEAD~1")
        self.assertEqual(self.names(), ["rebasing"])

    def test_branch_a_rebase_will_update_gets_no_row(self):
        self.history()
        path = self.tree("stack")
        self.git(self.main, "branch", "--no-track", "lower", f"{W.BASE}~1")
        self.stop_rebase(path, "--update-refs", "HEAD~2")
        self.assertEqual(self.names(), ["stack"])

    def test_branch_being_bisected_gets_no_row(self):
        self.history()
        self.git(self.tree("hunting"), "bisect", "start", "HEAD", "HEAD~3")
        self.assertEqual(self.names(), ["hunting"])

    def test_rebase_in_the_main_checkout_holds_its_branch(self):
        self.history()
        self.git(self.main, "switch", "-q", "-c", "work")
        self.stop_rebase(self.main, "HEAD~1")
        self.assertEqual(self.names(), [])


class IgnoredFileTest(SweepCase):
    def setUp(self):
        super().setUp()
        exclude = self.main / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text(".env*\nbuild/\nnode_modules/\n", encoding="utf-8")

    def write(self, tree: Path, name: str, text: str) -> Path:
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_differing_env_is_reported_and_survives_apply(self):
        self.write(self.main, ".env", "KEY=main")
        path = self.tree("secret")
        env = self.write(path, ".env", "KEY=tree")
        result = self.sweep(apply=True)
        self.assertEqual(self.verdict(result, "secret"), ("report", "local-only: .env"))
        self.assertEqual(env.read_text(encoding="utf-8"), "KEY=tree")
        self.assertIn("secret", self.branches())
        self.assertNotIn("KEY=", json.dumps(result))

    def test_env_missing_from_main_is_reported_wherever_it_is(self):
        path = self.tree("nested")
        self.write(path, "sub/.env.local", "x")
        self.write(path, "build/.env", "x")
        self.assertEqual(
            self.verdict(self.sweep(), "nested"),
            ("report", "local-only: build/.env, sub/.env.local"),
        )

    def test_identical_env_and_build_output_stay_removable(self):
        self.write(self.main, ".env", "KEY=same")
        path = self.tree("same")
        self.write(path, ".env", "KEY=same")
        self.write(path, "build/out.bin", "x")
        self.write(path, "node_modules/pkg/.env", "x")
        result = self.sweep(apply=True)
        self.assertEqual(self.verdict(result, "same"), ("removable", "no-commits"))
        self.assertFalse(path.exists())

    def test_env_changed_after_planning_is_not_removed(self):
        path = self.tree("late")
        planned = W.plan(self.main, now=time.time() + 10 * DAY)
        self.write(path, ".env", "x")
        W.apply(planned)
        self.assertEqual(planned["rows"][0]["reason"], "remove-failed: became local-only: .env")
        self.assertTrue((path / ".env").exists())

    def test_literal_pathspecs_do_not_hide_env(self):
        env = self.write(self.tree("literal"), ".env", "x")
        with mock.patch.dict(os.environ, {"GIT_LITERAL_PATHSPECS": "1"}):
            result = self.sweep(apply=True)
        self.assertEqual(self.verdict(result, "literal"), ("report", "local-only: .env"))
        self.assertTrue(env.exists())

    def test_files_under_env_named_directories_are_reported(self):
        names = [".env.d/prod", ".env/prod", ".envs/.production/.django"]
        path = self.tree("dirs")
        for name in names:
            self.write(path, name, "x")
        result = self.sweep(apply=True)
        self.assertEqual(
            self.verdict(result, "dirs"), ("report", f"local-only: {', '.join(names)}")
        )
        self.assertTrue(path.exists())

    def test_virtualenv_named_env_stays_removable(self):
        path = self.tree("venv")
        self.write(path, ".env/pyvenv.cfg", "x")
        self.write(path, ".env/lib/mod.py", "x")
        self.assertEqual(self.verdict(self.sweep(), "venv"), ("removable", "no-commits"))

    def test_main_copy_that_links_into_the_tree_is_no_copy(self):
        path = self.tree("linked")
        env = self.write(path, ".env", "x")
        (self.main / ".env").symlink_to(env)
        result = self.sweep(apply=True)
        self.assertEqual(self.verdict(result, "linked"), ("report", "local-only: .env"))
        self.assertTrue(env.exists())

    def test_ignored_nested_repo_is_reported(self):
        path = self.tree("holds-repo")
        self.git(path, "init", "-q", "build/clone")
        self.write(path, "build/clone/file", "x")
        self.assertEqual(
            self.verdict(self.sweep(), "holds-repo"), ("report", "local-only: build/clone/")
        )

    def test_unlistable_ignored_files_keep(self):
        self.tree("blind")
        real = W._run_git

        def refuse(cwd, *args):
            if args[0] == "ls-files":
                return subprocess.CompletedProcess(args, 128, "", "fatal: nope\n")
            return real(cwd, *args)

        with mock.patch.object(W, "_run_git", refuse):
            self.assertEqual(self.verdict(self.sweep(), "blind"), ("keep", "unreadable"))


class DryRunTest(SweepCase):
    def test_changes_nothing_but_remote_tracking_refs(self):
        path = self.tree("empty")
        shutil.rmtree(self.tree("gone"))
        self.git(self.main, "tag", "local-only")
        self.git(self.main, "config", "fetch.pruneTags", "true")
        # A newer mtime makes a plain `git status` rewrite the index.
        later = time.time() + 60
        os.utime(path / ".gitignore", (later, later))
        index = Path(self.git(path, "rev-parse", "--absolute-git-dir")) / "index"

        def snapshot():
            return (
                self.git(self.main, "for-each-ref", "refs/heads", "refs/tags"),
                self.git(self.main, "worktree", "list", "--porcelain"),
                (self.main / ".git" / "config").read_bytes(),
                index.read_bytes(),
            )

        before = snapshot()
        self.sweep()
        self.assertEqual(snapshot(), before)
        self.assertFalse((self.main / W.STATE_REL).exists())


class ApplyTest(SweepCase):
    def test_removes_only_removable_rows_after_writing_recovery(self):
        merged = self.merged("done")
        squashed, sha = self.squashed("squashed")
        self.git(self.main, "branch", "loose", W.BASE)
        dirty = self.tree("dirty")
        (dirty / "new.txt").write_text("x", encoding="utf-8")
        locked = self.tree("locked")
        self.git(self.main, "worktree", "lock", str(locked))
        calls: list[list[str]] = []
        real = W._run_git

        def spy(cwd, *args):
            if args[:2] == ("worktree", "remove"):
                state = self.main / W.STATE_REL
                self.assertTrue(list(state.glob("sweep-recovery-*.json")), "no recovery yet")
            calls.append(list(args))
            return real(cwd, *args)

        with mock.patch.object(W, "_run_git", spy):
            result = self.sweep(apply=True)

        self.assertFalse(merged.exists())
        self.assertFalse(squashed.exists())
        self.assertTrue(dirty.exists() and locked.exists())
        self.assertEqual(self.branches(), {"main", "dirty", "locked"})
        self.assertEqual(result["count"], {"removable": 3, "keep": 1, "report": 1})
        self.assertNotIn("removed", self.row(result, "dirty"))
        self.assertFalse([a for c in calls for a in c if a in ("--force", "-f")])
        self.assertFalse([c for c in calls if c[0] == "push"])
        self.assertEqual([c for c in calls if c[:2] == ["branch", "-D"]], [["branch", "-D", "squashed"]])

        removals = {r["branch"]: r for r in self.recovery(result)["removals"]}
        self.assertEqual(set(removals), {"done", "squashed", "loose"})
        self.assertEqual(removals["squashed"]["sha"], sha)
        for command in removals["squashed"]["restore"]:
            subprocess.run(command, shell=True, cwd=self.main, check=True, capture_output=True)
        self.assertEqual(self.git(squashed, "rev-parse", "HEAD"), sha)

    def test_merged_branch_goes_when_local_main_is_stale(self):
        self.merged("done")
        before = self.git(self.main, "rev-parse", "main")
        self.git(self.main, "worktree", "remove", str(self.main / ".claude" / "worktrees" / "done"))
        self.delete_remote("done")
        result = self.sweep(apply=True)
        self.assertEqual(self.verdict(result, "done"), ("removable", "merged"))
        self.assertNotIn("done", self.branches())
        self.assertEqual(self.git(self.main, "rev-parse", "main"), before)

    def test_in_use_is_probed_again_for_each_tree(self):
        trees = (self.tree("one"), self.tree("two"))

        def cwds():
            # Once either tree is gone, a process has moved into the other.
            if all(t.exists() for t in trees):
                return []
            return [str(t) for t in trees if t.exists()]

        with mock.patch.object(W, "process_cwds", cwds):
            result = self.sweep(apply=True)
        self.assertEqual(sum(t.exists() for t in trees), 1)
        self.assertIn("remove-failed: became in-use", {r["reason"] for r in result["rows"]})

    def test_recovery_records_the_pr_number(self):
        self.squashed("squashed")
        self.tree("empty")
        removals = self.recovery(self.sweep(apply=True))["removals"]
        self.assertEqual({r["branch"]: r["pr"] for r in removals}, {"squashed": 7, "empty": None})

    def test_detached_worktree_in_base_is_removed(self):
        review = self.tmp / "review"
        self.git(self.main, "worktree", "add", "-q", "--detach", str(review), W.BASE)
        result = self.sweep(apply=True)
        self.assertFalse(review.exists())
        restore = self.recovery(result)["removals"][0]["restore"]
        self.assertEqual(len(restore), 1)
        self.assertIn("worktree add --detach", restore[0])

    def test_worktree_with_only_the_check_record_is_removed(self):
        path = self.tree("checked")
        (path / ".claude").mkdir()
        (path / ".claude" / ".last-checks.json").write_text("{}", encoding="utf-8")
        self.sweep(apply=True)
        self.assertFalse(path.exists())

    def test_refused_removal_becomes_a_report_row(self):
        path = self.tree("checked")
        record = path / ".claude" / ".last-checks.json"
        record.parent.mkdir()
        record.write_text("{}", encoding="utf-8")
        real = W._run_git

        def refuse(cwd, *args):
            if args[:2] == ("worktree", "remove"):
                return subprocess.CompletedProcess(args, 128, "", "fatal: nope\n")
            return real(cwd, *args)

        with mock.patch.object(W, "_run_git", refuse):
            result = self.sweep(apply=True)
        self.assertEqual(self.verdict(result, "checked"), ("report", "remove-failed: fatal: nope"))
        self.assertIn("checked", self.branches())
        self.assertEqual(record.read_text(encoding="utf-8"), "{}")

    def test_changes_after_planning_are_not_removed(self):
        dirtied = self.tree("dirtied")
        self.git(self.main, "branch", "moved", W.BASE)
        planned = W.plan(self.main, now=time.time() + 10 * DAY)
        (dirtied / "new.txt").write_text("x", encoding="utf-8")
        other = self.tree("other")
        self.git(self.main, "branch", "-f", "moved", self.commit(other, "m.txt"))
        W.apply(planned)
        rows = {r["name"]: r["reason"] for r in planned["rows"]}
        self.assertEqual(rows["dirtied"], "remove-failed: became dirty")
        self.assertEqual(rows["moved"], "branch-delete-failed: tip moved")
        self.assertTrue(dirtied.exists())
        self.assertIn("moved", self.branches())

    def test_unwritable_recovery_removes_nothing(self):
        path = self.tree("empty")
        (self.main / W.STATE_REL).write_text("in the way", encoding="utf-8")
        with self.assertRaises(W.RecoveryError):
            self.sweep(apply=True)
        self.assertTrue(path.exists())
        self.assertIn("empty", self.branches())

    def test_recovery_files_are_never_overwritten(self):
        first = W.write_recovery(self.main, [], W.dt.datetime(2026, 1, 2, 3, 4, 5))
        second = W.write_recovery(self.main, [], W.dt.datetime(2026, 1, 2, 3, 4, 5))
        self.assertEqual(first.name, "sweep-recovery-20260102T030405Z.json")
        self.assertNotEqual(first, second)


class CliTest(SweepCase):
    def test_json_output_is_a_dry_run(self):
        path = self.tree("empty")
        out = io.StringIO()
        cwd = Path.cwd()
        os.chdir(self.main)
        self.addCleanup(os.chdir, cwd)
        with contextlib.redirect_stdout(out):
            code = W.main(["sweep", "--idle-days", "0", "--json"])
        self.assertEqual(code, 0)
        result = json.loads(out.getvalue())
        self.assertEqual(list(result), ["rows", "count", "recoveryFile"])
        self.assertEqual(
            list(result["rows"][0]),
            ["kind", "name", "path", "branch", "sha", "action", "reason", "pr"],
        )
        self.assertTrue(path.exists())
        self.assertEqual(
            self.gh.calls[0][:6], ["gh", "pr", "list", "--head", "empty", "--state"]
        )

    def test_negative_idle_days_is_a_usage_error(self):
        cp = _helpers.run_script("worktrees.py", "sweep", "--idle-days", "-1", cwd=self.main)
        self.assertEqual(cp.returncode, 2)


if __name__ == "__main__":
    unittest.main()
