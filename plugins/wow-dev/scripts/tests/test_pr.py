import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import _helpers
import _common as C

_MAKEFILE = "help:\n\t@echo ok\n\ntoc_check:\n\t@echo ok\n"


def _addon_repo(commits=None):
    """Temp git repo that repo_profile.py detects as kind=addon, guardPaths=['Addon/']."""
    files = {
        "Makefile": _MAKEFILE,
        "Addon/Addon.toc": "## Interface: 120100\n## Title: Addon\nCore.lua\n",
        "Addon/Core.lua": "local addonName, ns = ...\nreturn ns\n",
    }
    return _helpers.make_temp_repo(files, commits=commits)


def _unknown_repo(commits=None):
    """Temp git repo with no .toc, no tests, no go.mod: kind=unknown, guardPaths=[]."""
    files = {"README.md": "# nothing detectable\n"}
    return _helpers.make_temp_repo(files, commits=commits)


class TestTouchesPackagedStaged(unittest.TestCase):
    def setUp(self):
        self.root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def _stage(self, rel: str, content: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        _helpers.subprocess.run(
            ["git", "add", rel], cwd=str(self.root), check=True, capture_output=True
        )

    def test_default_is_staged_packaged_true(self):
        self._stage("Addon/New.lua", "return {}\n")
        cp = _helpers.run_script("pr.py", "touches-packaged", "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertTrue(out["packaged"])
        self.assertEqual(out["packagedFiles"], ["Addon/New.lua"])
        self.assertEqual(out["otherFiles"], [])
        self.assertEqual(out["allowedTypes"], list(C.ALL_TYPES))

    def test_explicit_staged_flag_same_as_default(self):
        self._stage("Addon/New.lua", "return {}\n")
        cp = _helpers.run_script(
            "pr.py", "touches-packaged", "--staged", "--json", cwd=self.root
        )
        out = _helpers.json_out(cp)
        self.assertTrue(out["packaged"])

    def test_dev_only_change_packaged_false(self):
        self._stage("docs/x.md", "# doc\n")
        cp = _helpers.run_script("pr.py", "touches-packaged", "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertFalse(out["packaged"])
        self.assertEqual(out["packagedFiles"], [])
        self.assertEqual(out["otherFiles"], ["docs/x.md"])
        self.assertEqual(out["allowedTypes"], list(C.DEV_TYPES))

    def test_mixed_change_splits_files(self):
        self._stage("Addon/New.lua", "return {}\n")
        self._stage("docs/x.md", "# doc\n")
        cp = _helpers.run_script("pr.py", "touches-packaged", "--json", cwd=self.root)
        out = _helpers.json_out(cp)
        self.assertTrue(out["packaged"])
        self.assertEqual(out["packagedFiles"], ["Addon/New.lua"])
        self.assertEqual(out["otherFiles"], ["docs/x.md"])

    def test_text_mode_smoke(self):
        self._stage("Addon/New.lua", "return {}\n")
        cp = _helpers.run_script("pr.py", "touches-packaged", "--text", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("packaged: True", cp.stdout)


class TestTouchesPackagedFiles(unittest.TestCase):
    def setUp(self):
        self.root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_files_flag_no_git_state_needed(self):
        cp = _helpers.run_script(
            "pr.py",
            "touches-packaged",
            "--files",
            "Addon/x.lua",
            "docs/x.md",
            "--json",
            cwd=self.root,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertTrue(out["packaged"])
        self.assertEqual(out["packagedFiles"], ["Addon/x.lua"])
        self.assertEqual(out["otherFiles"], ["docs/x.md"])


class TestTouchesPackagedRange(unittest.TestCase):
    def setUp(self):
        self.root = _addon_repo(
            commits=[
                {"message": "chore: init"},
                {"files": {"docs/x.md": "# doc\n"}, "message": "docs: add doc"},
            ]
        )
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_range_only_sees_delta(self):
        cp = _helpers.run_script(
            "pr.py", "touches-packaged", "--range", "HEAD~1..HEAD", "--json", cwd=self.root
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertFalse(out["packaged"])
        self.assertEqual(out["packagedFiles"], [])
        self.assertEqual(out["otherFiles"], ["docs/x.md"])


class TestTouchesPackagedNoGuardPaths(unittest.TestCase):
    def test_packaged_null_when_guard_paths_empty(self):
        root = _unknown_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "misc.txt").write_text("x\n", encoding="utf-8")
        _helpers.subprocess.run(
            ["git", "add", "misc.txt"], cwd=str(root), check=True, capture_output=True
        )
        cp = _helpers.run_script("pr.py", "touches-packaged", "--json", cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertIsNone(out["packaged"])
        self.assertEqual(out["allowedTypes"], list(C.DEV_TYPES))


class TestLintTitle(unittest.TestCase):
    def setUp(self):
        # lint-title does not need a profile, but main() always resolves --root
        # via repo_root(cwd), so run it inside a throwaway repo rather than
        # depending on the test runner's own cwd being a git repo.
        self.root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_valid_simple(self):
        cp = _helpers.run_script(
            "pr.py", "lint-title", "fix: something", "--json", cwd=self.root
        )
        out = _helpers.json_out(cp)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertTrue(out["ok"])
        self.assertEqual(out["type"], "fix")
        self.assertEqual(out["errors"], [])

    def test_valid_with_scope_and_bang(self):
        cp = _helpers.run_script(
            "pr.py", "lint-title", "feat(toc)!: bump interface", "--json", cwd=self.root
        )
        out = _helpers.json_out(cp)
        self.assertTrue(out["ok"])
        self.assertEqual(out["type"], "feat")

    def test_invalid_type_fails(self):
        cp = _helpers.run_script(
            "pr.py", "lint-title", "nonsense: whatever", "--json", cwd=self.root
        )
        out = _helpers.json_out(cp)
        self.assertEqual(cp.returncode, 1)
        self.assertFalse(out["ok"])
        self.assertIsNone(out["type"])
        self.assertTrue(out["errors"])

    def test_missing_colon_fails(self):
        cp = _helpers.run_script(
            "pr.py", "lint-title", "fix something", "--json", cwd=self.root
        )
        out = _helpers.json_out(cp)
        self.assertFalse(out["ok"])

    def test_multiline_is_error(self):
        cp = _helpers.run_script(
            "pr.py", "lint-title", "fix: a\nb", "--json", cwd=self.root
        )
        out = _helpers.json_out(cp)
        self.assertEqual(cp.returncode, 1)
        self.assertFalse(out["ok"])
        self.assertEqual(out["errors"], ["multi-line title"])

    def test_long_title_is_warning_but_ok(self):
        long_desc = "x" * 70
        cp = _helpers.run_script(
            "pr.py", "lint-title", f"fix: {long_desc}", "--json", cwd=self.root
        )
        out = _helpers.json_out(cp)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["errors"]), 1)
        self.assertTrue(out["errors"][0].startswith("warning:"))


class TestLintCommits(unittest.TestCase):
    def test_clean_range_all_types(self):
        root = _addon_repo(
            commits=[
                {"message": "chore: init"},
                {"files": {"Addon/New.lua": "return {}\n"}, "message": "feat: add module"},
                {"files": {"docs/x.md": "# doc\n"}, "message": "docs: add doc"},
            ]
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script(
            "pr.py", "lint-commits", "HEAD~2..HEAD", "--json", cwd=root
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertEqual(len(out["commits"]), 2)
        # git log lists newest first.
        docs, feat = out["commits"]
        self.assertEqual(feat["type"], "feat")
        self.assertTrue(feat["ok"])
        self.assertTrue(feat["packaged"])
        self.assertEqual(feat["mismatch"], [])
        self.assertEqual(docs["type"], "docs")
        self.assertFalse(docs["packaged"])
        self.assertEqual(docs["mismatch"], [])
        self.assertTrue(out["rebaseValid"])
        self.assertTrue(out["publishes"])
        self.assertEqual(out["releaseType"], "minor")

    def test_publishing_type_without_packaged_change_blocks(self):
        root = _addon_repo(
            commits=[
                {"message": "chore: init"},
                {"files": {"docs/x.md": "# doc\n"}, "message": "fix: docs typo"},
            ]
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("pr.py", "lint-commits", "HEAD~1..HEAD", "--json", cwd=root)
        out = _helpers.json_out(cp)
        self.assertEqual(cp.returncode, 1)
        commit = out["commits"][0]
        self.assertTrue(commit["ok"])
        self.assertFalse(commit["packaged"])
        self.assertIn("publishing-type-without-packaged-change", commit["mismatch"])
        self.assertFalse(out["rebaseValid"])
        self.assertEqual(out["releaseType"], "patch")

    def test_dev_type_with_packaged_change_is_warning_only(self):
        root = _addon_repo(
            commits=[
                {"message": "chore: init"},
                {"files": {"Addon/New.lua": "return {}\n"}, "message": "chore: tidy module"},
            ]
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("pr.py", "lint-commits", "HEAD~1..HEAD", "--json", cwd=root)
        out = _helpers.json_out(cp)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        commit = out["commits"][0]
        self.assertEqual(commit["mismatch"], ["dev-type-with-packaged-change"])
        self.assertTrue(out["rebaseValid"])
        self.assertEqual(out["releaseType"], "none")

    def test_fixup_and_unparsable_block(self):
        root = _addon_repo(
            commits=[
                {"message": "chore: init"},
                {"files": {"docs/a.md": "a\n"}, "message": "fixup! chore: tidy module"},
                {"files": {"docs/b.md": "b\n"}, "message": "not conventional at all"},
            ]
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("pr.py", "lint-commits", "HEAD~2..HEAD", "--json", cwd=root)
        out = _helpers.json_out(cp)
        self.assertEqual(cp.returncode, 1)
        # git log lists newest first.
        unparsable, fixup = out["commits"]
        self.assertFalse(fixup["ok"])
        self.assertEqual(fixup["mismatch"], ["fixup-or-wip"])
        self.assertFalse(unparsable["ok"])
        self.assertEqual(unparsable["mismatch"], ["unparsable"])
        self.assertFalse(out["rebaseValid"])

    def test_a_commit_the_base_already_holds_under_another_sha_is_left_out(self):
        root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)

        def git(*a):
            _helpers.subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
                cwd=str(root), check=True, capture_output=True,
            )

        (root / "docs").mkdir()
        git("checkout", "-q", "-b", "topic")
        (root / "docs/a.md").write_text("a\n", encoding="utf-8")
        git("add", "docs/a.md")
        git("commit", "-q", "-m", "not conventional at all")
        (root / "docs/b.md").write_text("b\n", encoding="utf-8")
        git("add", "docs/b.md")
        git("commit", "-q", "-m", "docs: add b")
        git("checkout", "-q", "main")
        (root / "docs").mkdir(exist_ok=True)
        (root / "docs/c.md").write_text("c\n", encoding="utf-8")
        git("add", "docs/c.md")
        git("commit", "-q", "-m", "docs: add c")
        git("cherry-pick", "topic~1")  # the base takes the first commit by rebase
        git("checkout", "-q", "topic")
        cp = _helpers.run_script("pr.py", "lint-commits", "main..topic", "--json", cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual([c["subject"] for c in _helpers.json_out(cp)["commits"]], ["docs: add b"])

    def test_an_empty_commit_in_the_pr_is_linted_when_the_base_holds_one(self):
        root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)

        def git(*a):
            _helpers.subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
                cwd=str(root), check=True, capture_output=True,
            )

        git("checkout", "-q", "-b", "topic")
        git("commit", "-q", "--allow-empty", "-m", "feat: nothing packaged")
        git("checkout", "-q", "main")
        git("commit", "-q", "--allow-empty", "-m", "chore: empty on main")
        git("checkout", "-q", "topic")
        cp = _helpers.run_script("pr.py", "lint-commits", "main..topic", "--json", cwd=root)
        out = _helpers.json_out(cp)
        self.assertEqual([c["subject"] for c in out["commits"]], ["feat: nothing packaged"])
        self.assertIn("publishing-type-without-packaged-change", out["commits"][0]["mismatch"])
        self.assertFalse(out["rebaseValid"])
        self.assertEqual(out["releaseType"], "minor")

    def test_empty_range_is_valid_and_publishes_nothing(self):
        root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("pr.py", "lint-commits", "HEAD..HEAD", "--json", cwd=root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertEqual(out["commits"], [])
        self.assertTrue(out["rebaseValid"])
        self.assertFalse(out["publishes"])
        self.assertEqual(out["releaseType"], "none")

    def test_revert_publishes_nothing(self):
        root = _addon_repo(
            commits=[
                {"message": "chore: init"},
                {"files": {"docs/x.md": "x\n"}, "message": "revert: undo docs change"},
            ]
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = _helpers.run_script("pr.py", "lint-commits", "HEAD~1..HEAD", "--json", cwd=root)
        out = _helpers.json_out(cp)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertFalse(out["publishes"])
        self.assertEqual(out["releaseType"], "none")
        self.assertTrue(out["rebaseValid"])


class TestLabels(unittest.TestCase):
    def setUp(self):
        self.root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.bindir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.bindir, ignore_errors=True)

    def _env(self):
        return dict(os.environ, PATH=f"{self.bindir}:{os.environ['PATH']}")

    def test_rebase_valid_checks_passed_no_mismatch(self):
        _helpers.shim(
            self.bindir,
            "gh",
            "echo '{\"labels\":[{\"name\":\"rebase-valid\"},{\"name\":\"release:minor\"}],"
            "\"title\":\"feat: x\","
            "\"statusCheckRollup\":[{\"conclusion\":\"SUCCESS\"},{\"conclusion\":\"NEUTRAL\"}]}'",
        )
        cp = _helpers.run_script(
            "pr.py", "labels", "7", "--json", cwd=self.root, env=self._env()
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertTrue(out["rebaseValid"])
        self.assertFalse(out["squashValid"])
        self.assertEqual(out["release"], "minor")
        self.assertTrue(out["checksPassed"])
        self.assertFalse(out["mismatchSuspected"])

    def test_unlabelled_passing_pr_is_mismatch_suspected(self):
        _helpers.shim(
            self.bindir,
            "gh",
            "echo '{\"labels\":[],\"title\":\"chore: x\","
            "\"statusCheckRollup\":[{\"conclusion\":\"SUCCESS\"}]}'",
        )
        cp = _helpers.run_script(
            "pr.py", "labels", "9", "--json", cwd=self.root, env=self._env()
        )
        out = _helpers.json_out(cp)
        self.assertFalse(out["squashValid"])
        self.assertFalse(out["rebaseValid"])
        self.assertIsNone(out["release"])
        self.assertTrue(out["checksPassed"])
        self.assertTrue(out["mismatchSuspected"])

    def test_empty_rollup_is_null_checks_passed(self):
        _helpers.shim(
            self.bindir,
            "gh",
            "echo '{\"labels\":[{\"name\":\"squash-valid\"}],\"title\":\"fix: x\","
            "\"statusCheckRollup\":[]}'",
        )
        cp = _helpers.run_script(
            "pr.py", "labels", "3", "--json", cwd=self.root, env=self._env()
        )
        out = _helpers.json_out(cp)
        self.assertIsNone(out["checksPassed"])
        self.assertTrue(out["squashValid"])
        self.assertFalse(out["mismatchSuspected"])

    def test_failing_check_is_checks_passed_false(self):
        _helpers.shim(
            self.bindir,
            "gh",
            "echo '{\"labels\":[{\"name\":\"squash-valid\"}],\"title\":\"fix: x\","
            "\"statusCheckRollup\":[{\"conclusion\":\"FAILURE\"}]}'",
        )
        cp = _helpers.run_script(
            "pr.py", "labels", "4", "--json", cwd=self.root, env=self._env()
        )
        out = _helpers.json_out(cp)
        self.assertFalse(out["checksPassed"])
        self.assertFalse(out["mismatchSuspected"])

    def _labels_run(self, defined: str):
        _helpers.shim(
            self.bindir,
            "gh",
            'if [ "$1" = label ]; then echo \'' + defined + '\'; exit 0; fi\n'
            "echo '{\"labels\":[],\"title\":\"fix: x\","
            "\"statusCheckRollup\":[{\"conclusion\":\"SUCCESS\"}]}'",
        )
        cp = _helpers.run_script("pr.py", "labels", "9", "--json", cwd=self.root, env=self._env())
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return _helpers.json_out(cp)

    def test_repo_without_merge_labels_is_not_a_mismatch(self):
        out = self._labels_run('[{"name":"bug"},{"name":"size:S"}]')
        self.assertFalse(out["labelsInUse"])
        self.assertIsNone(out["squashValid"])
        self.assertIsNone(out["rebaseValid"])
        self.assertFalse(out["mismatchSuspected"])

    def test_repo_with_merge_labels_keeps_mismatch_check(self):
        out = self._labels_run('[{"name":"bug"},{"name":"squash-valid"}]')
        self.assertTrue(out["labelsInUse"])
        self.assertFalse(out["squashValid"])
        self.assertTrue(out["mismatchSuspected"])

    def test_gh_failure_exits_fail(self):
        _helpers.shim(self.bindir, "gh", "echo 'boom' >&2; exit 1")
        cp = _helpers.run_script(
            "pr.py", "labels", "5", "--json", cwd=self.root, env=self._env()
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("gh pr view failed", cp.stderr)


class TestCreate(unittest.TestCase):
    def setUp(self):
        self.root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.bindir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.bindir, ignore_errors=True)
        self.body_file = self.root / "body.md"
        self.body_file.write_text("Closes #N\n", encoding="utf-8")

    def _env(self):
        return dict(os.environ, PATH=f"{self.bindir}:{os.environ['PATH']}")

    def test_create_success(self):
        _helpers.shim(
            self.bindir,
            "gh",
            (
                'if [ "$1 $2" = "pr create" ]; then\n'
                "  echo '{\"url\":\"https://example.com/pr/7\"}'\n"
                "  exit 0\n"
                'fi\n'
                'if [ "$1 $2" = "pr view" ]; then\n'
                "  echo '{\"number\":7,\"title\":\"feat: add thing\","
                "\"url\":\"https://example.com/pr/7\"}'\n"
                "  exit 0\n"
                'fi\n'
                'echo "unexpected: $*" >&2\n'
                "exit 1"
            ),
        )
        cp = _helpers.run_script(
            "pr.py",
            "create",
            "--title",
            "feat: add thing",
            "--body-file",
            str(self.body_file),
            "--json",
            cwd=self.root,
            env=self._env(),
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        out = _helpers.json_out(cp)
        self.assertEqual(out["number"], 7)
        self.assertEqual(out["title"], "feat: add thing")
        self.assertEqual(out["url"], "https://example.com/pr/7")

    def _create_args(self, *extra: str) -> list[str]:
        """Run `create` against a gh stub and return the argv of its `pr create`."""
        log = self.bindir / "create.log"
        _helpers.shim(
            self.bindir,
            "gh",
            (
                'if [ "$1 $2" = "pr create" ]; then\n'
                f'  printf "%s\\n" "$@" > "{log}"\n'
                "  exit 0\n"
                "fi\n"
                "echo '{\"number\":7,\"title\":\"feat: add thing\"}'"
            ),
        )
        cp = _helpers.run_script(
            "pr.py",
            "create",
            "--title",
            "feat: add thing",
            "--body-file",
            str(self.body_file),
            *extra,
            cwd=self.root,
            env=self._env(),
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return log.read_text(encoding="utf-8").splitlines()

    def test_create_is_draft_by_default(self):
        self.assertIn("--draft", self._create_args())
        self.assertIn("--draft", self._create_args("--draft"))

    def test_create_ready_omits_draft(self):
        argv = self._create_args("--ready")
        self.assertNotIn("--draft", argv)
        self.assertNotIn("--ready", argv)

    def test_invalid_title_never_calls_gh(self):
        _helpers.shim(self.bindir, "gh", 'echo "gh should not be called" >&2; exit 1')
        cp = _helpers.run_script(
            "pr.py",
            "create",
            "--title",
            "not a valid title",
            "--body-file",
            str(self.body_file),
            "--json",
            cwd=self.root,
            env=self._env(),
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("invalid PR title", cp.stderr)
        self.assertNotIn("gh should not be called", cp.stderr)

    def test_title_mismatch_after_create_fails(self):
        _helpers.shim(
            self.bindir,
            "gh",
            (
                'if [ "$1 $2" = "pr create" ]; then\n'
                "  echo '{\"url\":\"https://example.com/pr/8\"}'\n"
                "  exit 0\n"
                'fi\n'
                'if [ "$1 $2" = "pr view" ]; then\n'
                "  echo '{\"number\":8,\"title\":\"feat: something else\","
                "\"url\":\"https://example.com/pr/8\"}'\n"
                "  exit 0\n"
                'fi\n'
                "exit 1"
            ),
        )
        cp = _helpers.run_script(
            "pr.py",
            "create",
            "--title",
            "feat: add thing",
            "--body-file",
            str(self.body_file),
            "--json",
            cwd=self.root,
            env=self._env(),
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("title mismatch", cp.stderr)

    def test_missing_body_file_is_usage_error(self):
        cp = _helpers.run_script(
            "pr.py",
            "create",
            "--title",
            "feat: add thing",
            "--body-file",
            str(self.root / "nope.md"),
            "--json",
            cwd=self.root,
        )
        self.assertEqual(cp.returncode, C.USAGE)


class TestShips(unittest.TestCase):
    def setUp(self):
        self.root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.bindir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.bindir, ignore_errors=True)

    def ships(self, gh_body):
        _helpers.shim(self.bindir, "gh", gh_body)
        env = dict(os.environ, PATH=f"{self.bindir}:{os.environ['PATH']}")
        cp = _helpers.run_script("pr.py", "ships", "--json", cwd=self.root, env=env)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return _helpers.json_out(cp)

    def settings(self, title, message, squash="true", rebase="false", merge="false"):
        return (
            f"echo '{{\"allow_squash_merge\":{squash},\"allow_rebase_merge\":{rebase},"
            f"\"allow_merge_commit\":{merge},\"squash_merge_commit_title\":\"{title}\","
            f"\"squash_merge_commit_message\":\"{message}\"}}'"
        )

    def test_pr_body(self):
        out = self.ships(self.settings("PR_TITLE", "PR_BODY"))
        self.assertEqual(out["ships"], "pr-body")
        self.assertTrue(out["bodyShips"])

    def test_body_with_rebase_or_merge_allowed_is_unknown(self):
        self.assertEqual(self.ships(self.settings("PR_TITLE", "PR_BODY", rebase="true"))["ships"], "unknown")
        self.assertEqual(self.ships(self.settings("PR_TITLE", "PR_BODY", merge="true"))["ships"], "unknown")

    def test_commit_messages(self):
        out = self.ships(self.settings("COMMIT_OR_PR_TITLE", "COMMIT_MESSAGES"))
        self.assertEqual(out["ships"], "commit-list")
        self.assertFalse(out["bodyShips"])

    def test_blank_message_is_unknown(self):
        self.assertEqual(self.ships(self.settings("PR_TITLE", "BLANK"))["ships"], "unknown")

    def test_body_with_another_title_setting_is_unknown(self):
        self.assertEqual(self.ships(self.settings("COMMIT_OR_PR_TITLE", "PR_BODY"))["ships"], "unknown")

    def test_a_repo_without_squash_is_unknown(self):
        out = self.ships(self.settings("PR_TITLE", "PR_BODY", squash="false"))
        self.assertEqual(out["ships"], "unknown")
        self.assertFalse(out["bodyShips"])

    def test_unreadable_is_unknown(self):
        self.assertEqual(self.ships("echo boom >&2; exit 1")["ships"], "unknown")
        self.assertEqual(self.ships("echo 'not json'")["ships"], "unknown")

    def test_missing_gh_is_unknown(self):
        (self.bindir / "git").symlink_to(shutil.which("git"))
        env = dict(os.environ, PATH=str(self.bindir))
        cp = _helpers.run_script("pr.py", "ships", "--json", cwd=self.root, env=env)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(_helpers.json_out(cp)["ships"], "unknown")

    def test_only_reads(self):
        log = self.bindir / "argv"
        self.ships(f"echo \"$@\" >> {log}; " + self.settings("PR_TITLE", "PR_BODY"))
        self.assertEqual(log.read_text().split(), ["api", "repos/{owner}/{repo}"])


class TestLintMergeCommits(unittest.TestCase):
    def test_a_real_merge_commit_has_no_mismatch(self):
        root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)

        def git(*argv):
            subprocess.run(["git", *argv], cwd=root, check=True, capture_output=True)

        git("switch", "-c", "feature")
        git("commit", "--allow-empty", "-m", "chore: mine")
        git("switch", "main")
        git("commit", "--allow-empty", "-m", "chore: theirs")
        git("switch", "feature")
        git("merge", "--no-ff", "--no-edit", "main")
        cp = _helpers.run_script("pr.py", "lint-commits", "main..HEAD", "--json", cwd=root)
        out = _helpers.json_out(cp)
        merged = [c for c in out["commits"] if c["merge"]]
        self.assertEqual(len(merged), 1, out)
        self.assertEqual((merged[0]["mismatch"], merged[0]["ok"]), ([], True))
        self.assertTrue(out["rebaseValid"])


class TestMergeMethods(unittest.TestCase):
    def setUp(self):
        self.root = _addon_repo(commits=[{"message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.bindir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.bindir, ignore_errors=True)
        self.log = self.bindir / "argv"

    def methods(self, settings, rules, *extra):
        body = (
            f"echo \"$@\" >> {self.log}\n"
            f"case \"$2\" in\n"
            f"  repos/{{owner}}/{{repo}}) {settings};;\n"
            f"  */rules/branches/*|--paginate) {rules};;\n"
            f"esac"
        )
        _helpers.shim(self.bindir, "gh", body)
        env = dict(os.environ, PATH=f"{self.bindir}:{os.environ['PATH']}")
        cp = _helpers.run_script("pr.py", "merge-methods", "--json", *extra, cwd=self.root, env=env)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return _helpers.json_out(cp)

    @staticmethod
    def settings(squash="true", rebase="true", merge="false"):
        return (
            f"echo '{{\"allow_squash_merge\":{squash},\"allow_rebase_merge\":{rebase},"
            f"\"allow_merge_commit\":{merge}}}'"
        )

    @staticmethod
    def rules(*methods):
        quoted = ",".join(f'\\"{m}\\"' for m in methods)
        return (
            "echo '[{\"type\":\"deletion\"},{\"type\":\"pull_request\",\"parameters\":"
            f"{{\"allowed_merge_methods\":[{quoted}]}}}}]'".replace('\\"', '"')
        )

    NO_RULES = "echo '[]'"

    def test_settings_only(self):
        out = self.methods(self.settings(), self.NO_RULES)
        self.assertEqual((out["known"], out["methods"], out["ruleset"]), (True, ["squash", "rebase"], None))

    def test_ruleset_restricts_the_settings(self):
        out = self.methods(self.settings(merge="true"), self.rules("squash", "merge"))
        self.assertEqual((out["known"], out["methods"]), (True, ["squash", "merge"]))

    def test_merge_queue_style_ruleset_limits_to_squash(self):
        out = self.methods(self.settings(merge="true"), self.rules("squash"))
        self.assertEqual((out["known"], out["methods"], out["settings"]), (True, ["squash"], ["squash", "rebase", "merge"]))

    def test_a_ruleset_cannot_add_what_settings_forbid(self):
        out = self.methods(self.settings(rebase="false"), self.rules("squash", "rebase"))
        self.assertEqual(out["methods"], ["squash"])

    def test_pull_request_rule_without_a_method_list_restricts_nothing(self):
        out = self.methods(self.settings(), "echo '[{\"type\":\"pull_request\",\"parameters\":{}}]'")
        self.assertEqual(out["methods"], ["squash", "rebase"])

    @staticmethod
    def rule_list(*rules):
        return f"echo '{json.dumps(list(rules))}'"

    @staticmethod
    def queue(method):
        return {"type": "merge_queue", "parameters": {"merge_method": method}}

    def test_merge_queue_method_is_intersected(self):
        out = self.methods(self.settings(merge="true"), self.rule_list(self.queue("SQUASH")))
        self.assertEqual((out["known"], out["methods"]), (True, ["squash"]))

    def test_linear_history_removes_merge(self):
        out = self.methods(self.settings(merge="true"), self.rule_list({"type": "required_linear_history"}))
        self.assertEqual(out["methods"], ["squash", "rebase"])

    def test_every_page_is_read(self):
        pages = self.rule_list({"type": "deletion"}) + "; " + self.rule_list(self.queue("REBASE"))
        self.assertEqual(self.methods(self.settings(), pages)["methods"], ["rebase"])

    def test_unreadable_is_unknown(self):
        for settings, rules in (
            ("echo boom >&2; exit 1", self.NO_RULES),
            (self.settings(), "echo boom >&2; exit 1"),
        ):
            out = self.methods(settings, rules)
            self.assertEqual((out["known"], out["methods"]), (False, []))

    def test_malformed_is_unknown(self):
        for settings, rules in (
            ("echo 'not json'", self.NO_RULES),
            ("echo '{}'", self.NO_RULES),
            (self.settings(), "echo 'not json'"),
            (self.settings(), "echo '[] junk'"),
            (self.settings(), "true"),
            (self.settings(), self.rule_list(self.queue("FASTFORWARD"))),
            (self.settings(), self.rule_list(self.queue(None))),
            (self.settings(), self.rule_list({"type": "merge_queue"})),
            (self.settings(), self.rule_list({"type": "pull_request", "parameters": {"allowed_merge_methods": [["squash"]]}})),
            (self.settings(), self.rule_list({"type": "pull_request", "parameters": {"allowed_merge_methods": [{}]}})),
            (self.settings(), "echo '{\"type\":\"pull_request\"}'"),
            (self.settings(), "echo '[{\"type\":\"pull_request\",\"parameters\":{\"allowed_merge_methods\":\"squash\"}}]'"),
            (self.settings(), "echo '[{\"type\":\"pull_request\",\"parameters\":{\"allowed_merge_methods\":[\"fast-forward\"]}}]'"),
        ):
            self.assertFalse(self.methods(settings, rules)["known"], (settings, rules))

    def test_an_empty_intersection_is_unknown(self):
        out = self.methods(self.settings(rebase="false"), self.rules("rebase"))
        self.assertEqual((out["known"], out["methods"]), (False, []))

    def test_only_reads_and_uses_the_base_branch(self):
        self.methods(self.settings(), self.NO_RULES, "--base", "release")
        calls = [line.split() for line in self.log.read_text().splitlines()]
        self.assertEqual(calls, [["api", "repos/{owner}/{repo}"], ["api", "--paginate", "repos/{owner}/{repo}/rules/branches/release"]])

    def test_severity_table(self):
        import pr

        def sev(methods):
            return pr.commit_type_severity({"known": bool(methods), "methods": methods})

        self.assertEqual(sev(["squash"]), "none")
        self.assertEqual(sev(["squash", "rebase"]), "info")
        self.assertEqual(sev(["merge", "squash"]), "info")
        self.assertEqual(sev(["rebase"]), "full")
        self.assertEqual(sev(["merge", "rebase"]), "full")
        self.assertEqual(sev([]), "info")


class TestLintBody(unittest.TestCase):
    def lint(self, body):
        import pr

        return pr.lint_body(body)

    def test_clean_body(self):
        self.assertTrue(self.lint("## Summary\n\nOne change.\n\nCloses #1\n")["ok"])

    def test_placeholder_sentence(self):
        out = self.lint("## Summary\n\nReplace this with a short description.\n")
        self.assertFalse(out["ok"])
        self.assertIn("Replace this with", out["errors"][0])

    def test_html_comment(self):
        self.assertFalse(self.lint("## Summary\n<!-- fill in -->\nText\n")["ok"])

    def test_code_is_not_scanned(self):
        body = "Use `<!--` in notes.\n\n```\n<!-- keep -->\nReplace this with x\n```\n"
        self.assertTrue(self.lint(body)["ok"])

    def test_inline_fence_does_not_hide_later_leftovers(self):
        self.assertFalse(self.lint("Run ```x``` here.\n\n<!-- fill in -->\n")["ok"])

    def test_line_starting_with_inline_code_is_not_a_fence(self):
        body = "```x``` here\n\n<!-- fill in -->\n\n```\ncode\n```\n"
        self.assertFalse(self.lint(body)["ok"])

    def test_crlf_fence_is_stripped(self):
        self.assertTrue(self.lint("```\r\n<!-- keep -->\r\n```\r\n")["ok"])

    def test_four_backtick_fence_hides_inner_fence(self):
        self.assertTrue(self.lint("````\n```\n<!-- keep -->\n```\n````\n")["ok"])

    def test_unclosed_fence_runs_to_end(self):
        self.assertTrue(self.lint("```\n<!-- keep -->\n")["ok"])

    def test_prose_with_the_phrase_is_not_the_placeholder(self):
        self.assertTrue(self.lint("We replace this with a cached value.\n")["ok"])
        self.assertFalse(self.lint("> Replace this with a summary\n")["ok"])

    def test_placeholder_after_markdown_prefixes(self):
        for prefix in ("", "+ ", "1. ", "2) ", "## ", "- [ ] ", "- [x] ", "> - **", "  * "):
            with self.subTest(prefix=prefix):
                self.assertFalse(self.lint(f"{prefix}Replace this with a summary\n")["ok"])
        for prose in ("In 1. we replace this with x", "Release 2.0 replace this with x"):
            with self.subTest(prose=prose):
                self.assertTrue(self.lint(prose)["ok"])

    def test_placeholder_match_stays_on_one_line_and_fast(self):
        self.assertTrue(self.lint("replace\nthis with x\n")["ok"])
        bodies = ["\n" * 65536, " \n" * 32768]
        bodies += [run * 65536 for run in (" ", ">", "#", "*", "_", "+", "-", "1", "1.", "- [ ] ")]
        start = time.monotonic()
        for body in bodies:
            self.assertTrue(self.lint(body)["ok"])
        self.assertLess(time.monotonic() - start, 2)

    def test_a_long_tilde_run_is_fast(self):
        start = time.monotonic()
        self.assertTrue(self.lint("~" * 65536)["ok"])
        self.assertTrue(self.lint("~~~\n<!-- code -->\n~~~\n")["ok"])
        self.assertFalse(self.lint("~~~\nx\n~~~\n<!-- real -->\n")["ok"])
        self.assertLess(time.monotonic() - start, 2)

    def test_a_mixed_fence_line_does_not_close_a_fence(self):
        # "```~~" is not a closing fence, so the comment is still inside code.
        self.assertTrue(self.lint("```\nx\n```~~\n<!-- code -->\n```\n")["ok"])
        self.assertFalse(self.lint("```\nx\n```\n<!-- real -->\n")["ok"])

    def test_empty_body(self):
        self.assertTrue(self.lint("")["ok"])

    def test_command_exit_codes(self):
        root = _unknown_repo()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        f = root / "body.md"
        f.write_text("Replace this with text\n", encoding="utf-8")
        cp = _helpers.run_script("pr.py", "lint-body", "--body-file", str(f), "--json", cwd=root)
        self.assertEqual(cp.returncode, C.FAIL)
        f.write_text("fine\n", encoding="utf-8")
        cp = _helpers.run_script("pr.py", "lint-body", "--body-file", str(f), "--json", cwd=root)
        self.assertEqual(cp.returncode, 0)


if __name__ == "__main__":
    unittest.main()
