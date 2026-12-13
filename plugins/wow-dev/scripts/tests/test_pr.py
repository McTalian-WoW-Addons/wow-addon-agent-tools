import os
import shutil
import subprocess
import tempfile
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


class TestCommitPush(unittest.TestCase):
    def setUp(self):
        self.root = _addon_repo(commits=[{"add": ["Makefile", "Addon/Addon.toc", "Addon/Core.lua"], "message": "chore: init"}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        remote = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, remote, ignore_errors=True)
        self.remote = remote
        subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
        self._git("remote", "add", "origin", str(remote))
        self._git("push", "origin", "main")
        (self.root / "notes.md").write_text("hi\n", encoding="utf-8")

    def _git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args], cwd=str(cwd or self.root), check=True, capture_output=True, text=True
        ).stdout.strip()

    def _run(self, *extra):
        return _helpers.run_script(
            "pr.py", "commit-push", "-m", "docs: add notes", "-m", "trailer", *extra, "notes.md", cwd=self.root
        )

    def test_stages_commits_and_pushes_a_branch(self):
        self._git("switch", "-c", "docs/notes")
        cp = self._run("--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(self._git("log", "-1", "--format=%B").split("\n")[0], "docs: add notes")
        self.assertEqual(self._git("rev-parse", "HEAD"), self._git("rev-parse", "docs/notes", cwd=self.remote))

    def test_guard_blocks_a_commit_on_main_and_nothing_is_committed_or_pushed(self):
        before = self._git("rev-parse", "HEAD")
        cp = self._run()
        self.assertEqual(cp.returncode, 1)
        self.assertIn("R1", cp.stderr)
        self.assertEqual(self._git("rev-parse", "HEAD"), before)
        self.assertEqual(self._git("rev-parse", "main", cwd=self.remote), before)

    def test_nothing_to_commit_fails(self):
        self._git("switch", "-c", "docs/none")
        cp = _helpers.run_script("pr.py", "commit-push", "-m", "docs: x", "Makefile", cwd=self.root)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("git commit failed", cp.stderr)

    def test_other_staged_files_are_refused_and_the_named_paths_unstaged(self):
        self._git("switch", "-c", "docs/other")
        (self.root / "other.md").write_text("x\n", encoding="utf-8")
        self._git("add", "other.md")
        before = self._git("rev-parse", "HEAD")
        cp = self._run()
        self.assertEqual(cp.returncode, 1)
        self.assertIn("other.md", cp.stderr)
        self.assertEqual(self._git("rev-parse", "HEAD"), before)
        self.assertEqual(self._git("diff", "--cached", "--name-only"), "other.md")

    def test_paths_are_literal_not_globs(self):
        self._git("switch", "-c", "docs/glob")
        before = self._git("rev-parse", "HEAD")
        cp = _helpers.run_script("pr.py", "commit-push", "-m", "docs: x", "*.md", cwd=self.root)
        self.assertEqual(cp.returncode, 1)
        self.assertEqual(self._git("rev-parse", "HEAD"), before)
        self.assertEqual(self._git("diff", "--cached", "--name-only"), "")

    def test_a_guard_block_unstages_the_named_paths(self):
        cp = self._run()
        self.assertEqual(cp.returncode, 1)
        self.assertEqual(self._git("diff", "--cached", "--name-only"), "")

    def test_remote_starting_with_a_dash_is_refused(self):
        self._git("switch", "-c", "docs/dash")
        cp = self._run("--remote=--force")
        self.assertEqual(cp.returncode, 2)
        self.assertEqual(self._git("log", "--oneline", "-1").split(" ", 1)[1], "chore: init")

    def _commit_push(self, *paths):
        return _helpers.run_script("pr.py", "commit-push", "-m", "docs: add notes", *paths, cwd=self.root)

    def test_every_spelling_of_a_named_path_commits(self):
        spellings = {
            "dot-slash": lambda: ["./notes.md"],
            "subdirectory": lambda: ["sub/a.md"],
            "directory": lambda: ["sub"],
            "dot": lambda: ["."],
            "absolute": lambda: [str(self.root / "notes.md")],
        }
        for name, paths in spellings.items():
            with self.subTest(name):
                self._git("switch", "-q", "-c", f"docs/{name}", "main")
                (self.root / "sub").mkdir(exist_ok=True)
                if name in ("subdirectory", "directory"):
                    (self.root / "sub" / "a.md").write_text(name, encoding="utf-8")
                cp = self._commit_push(*paths())
                self.assertEqual(cp.returncode, 0, cp.stderr)
                self.assertEqual(self._git("rev-parse", "HEAD"), self._git("rev-parse", f"docs/{name}", cwd=self.remote))
                self._git("switch", "-q", "main")
                self._git("reset", "-q", "--hard", "origin/main")
                (self.root / "notes.md").write_text("hi\n", encoding="utf-8")

    def test_a_staged_rename_is_refused_when_only_the_new_name_is_named(self):
        self._git("switch", "-c", "docs/rename")
        (self.root / "old.md").write_text("old\n", encoding="utf-8")
        self._git("add", "old.md")
        self._git("commit", "-q", "-m", "docs: old")
        self._git("mv", "old.md", "new.md")
        before = self._git("rev-parse", "HEAD")
        cp = self._commit_push("new.md")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("old.md", cp.stderr)
        self.assertEqual(self._git("rev-parse", "HEAD"), before)

    def test_entries_staged_before_the_call_stay_staged_when_it_fails(self):
        self._git("add", "notes.md")
        cp = self._commit_push("notes.md")  # on main: the guard blocks
        self.assertEqual(cp.returncode, 1)
        self.assertEqual(self._git("diff", "--cached", "--name-only"), "notes.md")


if __name__ == "__main__":
    unittest.main()
