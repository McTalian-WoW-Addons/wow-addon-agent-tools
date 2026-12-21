import json
import shutil
import subprocess
import unittest
from pathlib import Path

import _helpers
import _common as C

ADDON_FILES = {
    "Addon/Addon.toc": "## Interface: 110100\n## Title: Addon\n",
    "Makefile": "help:\n\t@echo help\n",
}

GUARD_PATHS = ["Addon/"]


def _payload(tool_name: str, command: str | None, cwd: str) -> str:
    obj = {"tool_name": tool_name, "cwd": cwd}
    if command is not None:
        obj["tool_input"] = {"command": command}
    return json.dumps(obj)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True)


class GuardCommitTestCase(unittest.TestCase):
    def _addon_repo(self) -> Path:
        root = _helpers.make_temp_repo(
            dict(ADDON_FILES),
            commits=[{"add": ["Addon/Addon.toc", "Makefile"], "message": "chore: init"}],
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return root

    def _feature_branch(self, root: Path, name: str = "feature/test") -> None:
        _git(root, "switch", "-c", name)

    def _run(self, root: Path, command: str, tool_name: str = "Bash") -> subprocess.CompletedProcess:
        stdin = _payload(tool_name, command, str(root))
        return _helpers.run_script("guard_commit.py", cwd=root, stdin=stdin)


class TestFastPath(GuardCommitTestCase):
    def test_non_bash_tool_allows(self):
        root = self._addon_repo()
        cp = self._run(root, "git commit -m 'docs: x'", tool_name="Read")
        self.assertEqual(cp.returncode, 0, cp.stderr)

    def test_non_commit_command_allows(self):
        root = self._addon_repo()
        # On main -- would block on R1 if the regex fast-path failed to
        # short-circuit before any rule logic runs.
        cp = self._run(root, "git status")
        self.assertEqual(cp.returncode, 0, cp.stderr)

    def test_malformed_stdin_allows(self):
        root = self._addon_repo()
        cp = _helpers.run_script("guard_commit.py", cwd=root, stdin="{not valid json")
        self.assertEqual(cp.returncode, 0, cp.stderr)


class TestR1Branch(GuardCommitTestCase):
    def test_blocks_on_main(self):
        root = self._addon_repo()
        cp = self._run(root, 'git commit -m "docs: x"')
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R1", cp.stderr)
        lines = [l for l in cp.stderr.splitlines() if l]
        self.assertLessEqual(len(lines), 6)


class TestR2NoVerify(GuardCommitTestCase):
    def test_blocks_on_no_verify(self):
        root = self._addon_repo()
        self._feature_branch(root)
        cp = self._run(root, 'git commit --no-verify -m "docs: x"')
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R2", cp.stderr)

    def test_no_verify_inside_message_text_is_not_a_flag(self):
        root = self._addon_repo()
        self._feature_branch(root)
        cp = self._run(root, 'git commit -m "docs: mention --no-verify in prose"')
        self.assertEqual(cp.returncode, 0, cp.stderr)


class TestR3Untracked(GuardCommitTestCase):
    def test_blocks_on_untracked_packaged_file(self):
        root = self._addon_repo()
        self._feature_branch(root)
        (root / "Addon" / "New.lua").write_text("-- new\n", encoding="utf-8")
        cp = self._run(root, 'git commit -m "docs: add file"')
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R3", cp.stderr)
        lines = [l for l in cp.stderr.splitlines() if l]
        self.assertLessEqual(len(lines), 6)


class TestR4ChecksRecord(GuardCommitTestCase):
    def _stage_addon_change(self, root: Path) -> None:
        toc = root / "Addon" / "Addon.toc"
        toc.write_text(toc.read_text(encoding="utf-8") + "## Notes: bump\n", encoding="utf-8")
        _git(root, "add", "Addon/Addon.toc")

    def test_blocks_without_record(self):
        root = self._addon_repo()
        self._feature_branch(root)
        self._stage_addon_change(root)
        cp = self._run(root, 'git commit -m "chore: bump"')
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R4", cp.stderr)

    def test_allows_with_fresh_valid_record(self):
        root = self._addon_repo()
        self._feature_branch(root)
        self._stage_addon_change(root)
        record = {
            "ts": "2024-01-01T00:00:00Z",
            "ok": True,
            "indexHash": C.index_hash(root, GUARD_PATHS),
            "checks": ["test"],
        }
        C.write_json(root / C.RECORD_REL, record)
        cp = self._run(root, 'git commit -m "chore: bump"')
        self.assertEqual(cp.returncode, 0, cp.stderr)

    def test_blocks_with_stale_hash(self):
        root = self._addon_repo()
        self._feature_branch(root)
        self._stage_addon_change(root)
        record = {
            "ts": "2024-01-01T00:00:00Z",
            "ok": True,
            "indexHash": "f" * 64,
            "checks": ["test"],
        }
        C.write_json(root / C.RECORD_REL, record)
        cp = self._run(root, 'git commit -m "chore: bump"')
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R4", cp.stderr)

    def test_blocks_when_record_ok_false(self):
        root = self._addon_repo()
        self._feature_branch(root)
        self._stage_addon_change(root)
        record = {
            "ts": "2024-01-01T00:00:00Z",
            "ok": False,
            "indexHash": C.index_hash(root, GUARD_PATHS),
            "checks": ["test"],
        }
        C.write_json(root / C.RECORD_REL, record)
        cp = self._run(root, 'git commit -m "chore: bump"')
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R4", cp.stderr)


class TestR5PublishingType(GuardCommitTestCase):
    def _stage_docs_only(self, root: Path) -> None:
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "readme.md").write_text("hello\n", encoding="utf-8")
        _git(root, "add", "docs/readme.md")

    def test_fix_with_only_docs_staged_blocks(self):
        root = self._addon_repo()
        self._feature_branch(root)
        self._stage_docs_only(root)
        cp = self._run(root, 'git commit -m "fix: bug"')
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R5", cp.stderr)

    def test_docs_type_with_only_docs_staged_allows(self):
        root = self._addon_repo()
        self._feature_branch(root)
        self._stage_docs_only(root)
        cp = self._run(root, 'git commit -m "docs: update"')
        self.assertEqual(cp.returncode, 0, cp.stderr)

    def test_fix_with_packaged_staged_and_valid_record_allows(self):
        root = self._addon_repo()
        self._feature_branch(root)
        toc = root / "Addon" / "Addon.toc"
        toc.write_text(toc.read_text(encoding="utf-8") + "## Notes: bump\n", encoding="utf-8")
        _git(root, "add", "Addon/Addon.toc")
        record = {
            "ts": "2024-01-01T00:00:00Z",
            "ok": True,
            "indexHash": C.index_hash(root, GUARD_PATHS),
            "checks": ["test"],
        }
        C.write_json(root / C.RECORD_REL, record)
        cp = self._run(root, 'git commit -m "fix: bug"')
        self.assertEqual(cp.returncode, 0, cp.stderr)


class TestCommandSplitting(GuardCommitTestCase):
    def _branch_repo(self) -> Path:
        root = self._addon_repo()
        self._feature_branch(root)
        return root

    def test_flags_of_later_commands_are_ignored(self):
        root = self._branch_repo()
        for command in (
            "git commit -F msg; find . -iname x",
            "git commit -F msg\nfind . -iname x",
            "git commit -F msg && find . -iname x",
            "git commit -F msg | head -n 3",
            "git commit -m x&&ls -n",
            "git commit -F msg 2>&1 | grep -n x",
            "git commit -F msg # not -n",
            "echo $(git commit -F msg) -n",
        ):
            with self.subTest(command=command):
                cp = self._run(root, command)
                self.assertEqual(cp.returncode, 0, cp.stderr)

    def test_real_no_verify_blocks_around_separators(self):
        root = self._branch_repo()
        for command in (
            "git commit -n -F msg; ls",
            "ls; git commit -F msg -n",
            "ls\ngit commit -n -F msg",
            "git commit -m a; git commit -n -m b",
            "git commit -F msg 2>&1 -n",
            "git commit \\\n  -n -F msg",
            "git -c a=b commit -n",
            "git --no-pager commit -n",
            "GIT_EDITOR=true git commit -n",
            "if true; then git commit -n; fi",
            'echo "$(git commit -n)"',
            "(( x = 1 << 2 ))\ngit commit -n",
            "cat <<EOF\nit's\nEOF\ngit commit -n",
            "cat <<-EOF\n\ttext\n\tEOF\ngit commit -n",
        ):
            with self.subTest(command=command):
                cp = self._run(root, command)
                self.assertEqual(cp.returncode, 2, cp.stderr)
                self.assertIn("R2", cp.stderr)

    def test_commit_text_that_never_runs_is_ignored(self):
        # On main, so any detected commit would block on R1.
        root = self._addon_repo()
        for command in (
            "cat > notes.md <<'EOF'\ngit commit -n\nEOF",
            "echo 'git commit -n'",
            'echo "a; git commit -n"',
            "ls # ; git commit",
            "git log --grep commit",
        ):
            with self.subTest(command=command):
                cp = self._run(root, command)
                self.assertEqual(cp.returncode, 0, cp.stderr)

    def test_commit_detected_after_newline_and_global_options(self):
        root = self._addon_repo()
        for command in ("ls\ngit commit -m 'docs: x'", "git -c a=b commit -m 'docs: x'"):
            with self.subTest(command=command):
                cp = self._run(root, command)
                self.assertEqual(cp.returncode, 2)
                self.assertIn("R1", cp.stderr)

    def test_unterminated_quote_still_applies_r1(self):
        root = self._addon_repo()
        cp = self._run(root, "git commit -m 'docs: x")
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R1", cp.stderr)

    def test_heredoc_message_with_quotes_is_not_a_flag(self):
        root = self._branch_repo()
        command = "git commit -m \"$(cat <<'EOF'\ndocs: it's a \" -n thing\nEOF\n)\""
        cp = self._run(root, command)
        self.assertEqual(cp.returncode, 0, cp.stderr)

    def test_powershell_keeps_backslashes_in_paths(self):
        root = self._branch_repo()
        cp = self._run(root, 'git commit -F "C:\\tmp\\" -n', tool_name="PowerShell")
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R2", cp.stderr)


class TestR6StageAndCommit(GuardCommitTestCase):
    def _modified_repo(self) -> Path:
        root = self._addon_repo()
        self._feature_branch(root)
        toc = root / "Addon" / "Addon.toc"
        toc.write_text(toc.read_text(encoding="utf-8") + "## Notes: bump\n", encoding="utf-8")
        return root

    def test_blocks_staging_before_commit(self):
        root = self._modified_repo()
        for command in (
            'git add Addon && git commit -m "chore: x"',
            'git add Addon && git commit -m "feat: x"',
            'git add -A\ngit commit -m "chore: x"',
            'git rm Addon/Addon.toc; git commit -m "chore: x"',
            'git mv a b && git commit -m "chore: x"',
            'git -C . add Addon && git commit -m "chore: x"',
            'git commit -m "docs: a" && git add Addon && git commit -m "chore: b"',
        ):
            with self.subTest(command=command):
                cp = self._run(root, command)
                self.assertEqual(cp.returncode, 2)
                self.assertIn("R6", cp.stderr)

    def test_blocks_before_r3_for_a_new_file(self):
        root = self._modified_repo()
        (root / "Addon" / "New.lua").write_text("-- new\n", encoding="utf-8")
        cp = self._run(root, 'git add Addon && git commit -m "feat: x"')
        self.assertEqual(cp.returncode, 2)
        self.assertIn("R6", cp.stderr)

    def test_allows_staging_after_commit_or_elsewhere(self):
        root = self._modified_repo()
        for command in (
            'git commit -m "docs: x" && git add Addon',
            'git -C ../other add x && git commit -m "docs: x"',
        ):
            with self.subTest(command=command):
                cp = self._run(root, command)
                self.assertEqual(cp.returncode, 0, cp.stderr)


class PublishedRepoTestCase(GuardCommitTestCase):
    def _published_repo(self) -> Path:
        """A repo on feature/test, level with origin/main."""
        root = self._addon_repo()
        _git(root, "remote", "add", "origin", str(root / "no-such-remote"))
        _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self._feature_branch(root)
        return root

    def _local_commit(self, root: Path) -> None:
        _git(root, "commit", "--allow-empty", "-m", "chore: local")

    def _track(self, root: Path, branch: str, at: str = "HEAD") -> None:
        """Give *branch* an upstream on origin whose tip is *at*."""
        _git(root, "update-ref", f"refs/remotes/origin/{branch}", at)
        _git(root, "branch", f"--set-upstream-to=origin/{branch}", branch)

    def _ahead_repo(self) -> Path:
        """Published main, and feature/test one commit ahead and not yet pushed."""
        root = self._published_repo()
        self._local_commit(root)
        return root

    def _other_worktree(self, root: Path, name: str, *, ahead: bool) -> Path:
        path = root / ".worktrees" / name
        _git(root, "worktree", "add", "-b", name, str(path), "refs/remotes/origin/main")
        if ahead:
            self._local_commit(path)
        return path

    def assertBlocks(self, root: Path, rule: str, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                cp = self._run(root, command)
                self.assertEqual(cp.returncode, 2, cp.stderr)
                self.assertIn(f"{rule} blocked", cp.stderr)

    def assertAllows(self, root: Path, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                cp = self._run(root, command)
                self.assertEqual(cp.returncode, 0, cp.stderr)


class TestR7DraftPr(PublishedRepoTestCase):
    def test_blocks_ready_pr(self):
        root = self._addon_repo()
        self.assertBlocks(
            root,
            "R7",
            'gh pr create --title "fix: x" --body-file b.md',
            "gh pr new --fill",
            "gh pr create --draft=false --fill",
            'gh pr create --body "--draft"',
            "gh -R o/r pr create --fill",
            'git add x && gh pr create --title "x"',
            'cd sub; URL="$(gh pr create --fill)"',
            "gh pr create --fill && ls -d",
        )
        self.assertIn("add --draft", self._run(root, "gh pr create --fill").stderr)

    def test_allows_draft_pr_and_other_calls(self):
        root = self._addon_repo()
        self.assertAllows(
            root,
            'gh pr create --draft --title "fix: x"',
            "gh pr create -d --fill",
            "gh pr create -fd",
            "gh pr create --help",
            "gh pr view 3",
            "echo 'gh pr create'",
        )

    def test_unparseable_command_allows(self):
        root = self._addon_repo()
        self.assertAllows(root, "gh pr create --title 'x")


class TestR8PrTitle(PublishedRepoTestCase):
    def test_blocks_bad_literal_title(self):
        root = self._addon_repo()
        self.assertBlocks(
            root,
            "R8",
            'gh pr create --draft --title "Add a thing"',
            "gh pr create -d -t 'nope: x'",
            "gh pr create -dt'Fix: x'",
            'gh pr edit 3 --title="feat: Capitalised"',
            'git push && gh pr edit -t "x"',
        )
        stderr = self._run(root, 'gh pr edit 3 -t "x"').stderr
        self.assertIn("required format", stderr)
        self.assertIn("/wow-dev:git-workflow", stderr)

    def test_allows_good_title(self):
        root = self._addon_repo()
        self.assertAllows(
            root,
            'gh pr create --draft --title "fix: x"',
            "gh pr edit 3 -t 'feat(toc)!: bump interface'",
            'gh pr edit 3 --body "-t x"',
            "gh pr edit 3 --add-label x",
        )

    def test_dynamic_title_allows(self):
        root = self._addon_repo()
        self.assertAllows(
            root,
            'gh pr edit 3 --title "$TITLE"',
            'gh pr create --draft -t "$(cat title.txt)"',
            "gh pr edit 3 -t `cat title.txt`",
        )


class TestR9AmendPublished(PublishedRepoTestCase):
    def test_blocks_amend_of_published_head(self):
        root = self._published_repo()
        self.assertBlocks(
            root,
            "R9",
            "git commit --amend --no-edit",
            'ls && git commit --amend -m "docs: x"',
            f"git -C {root} commit --amend --no-edit",
        )
        self.assertIn("make a new commit", self._run(root, "git commit --amend").stderr)

    def test_allows_amend_of_local_commit(self):
        root = self._published_repo()
        self._local_commit(root)
        self.assertAllows(root, "git commit --amend --no-edit")

    def test_allows_new_commit_and_amend_of_it(self):
        root = self._published_repo()
        self.assertAllows(
            root,
            'git commit -m "docs: x"',
            'git commit -m "docs: --amend"',
            'git commit -m "docs: x" && git commit --amend --no-edit',
        )

    def test_missing_origin_main_allows(self):
        root = self._addon_repo()
        self._feature_branch(root)
        self.assertAllows(root, "git commit --amend --no-edit")


class TestR10ForcePush(PublishedRepoTestCase):
    def test_blocks_force_push_to_main(self):
        root = self._published_repo()
        self._local_commit(root)
        self.assertBlocks(
            root,
            "R10",
            "git push -f origin main",
            "git push --force origin master",
            "git push --force-with-lease origin HEAD:main",
            "git push --force-with-lease=main:abc origin main",
            "git push --force-if-includes origin feature/test:refs/heads/main",
            "git push origin +main",
            "git push origin +HEAD:main",
            "git push -uf origin main",
            "git push -f -o ci.skip origin main",
            "git push -f --all origin",
            "git add x && git push -f origin main",
        )
        self.assertIn("never rewrite published history", self._run(root, "git push -f origin main").stderr)

    def test_blocks_force_push_to_branch_with_published_upstream(self):
        root = self._published_repo()
        self._track(root, "feature/test")
        self._local_commit(root)
        self.assertBlocks(
            root,
            "R10",
            "git push --force-with-lease",
            "git push -f origin",
            "git push -f origin feature/test",
            "git push -f origin HEAD",
            "git push origin +feature/test",
        )

    def test_blocks_bare_force_push_on_main(self):
        root = self._addon_repo()
        self.assertBlocks(root, "R10", "git push -f")

    def test_allows_ordinary_and_unpublished_pushes(self):
        root = self._published_repo()
        self._local_commit(root)
        self._track(root, "feature/test")
        self.assertAllows(
            root,
            "git push",
            "git push origin main",
            "git push -u origin feature/test",
            "git push --force-with-lease",
            "git push -f origin feature/test",
            "git push -f origin main:feature/test",
            "git push -n -f origin main",
            "git push origin main && rm -f x",
        )

    def test_unreadable_target_or_missing_ref_allows(self):
        root = self._published_repo()
        self.assertAllows(
            root,
            "git push -f",  # no upstream
            "git push -f origin feature/test",  # not on the remote yet
            'git push -f origin "$BRANCH"',
            "git push -f $ARGS",
            "git push -f origin 'main",
        )
        _git(root, "update-ref", "refs/remotes/origin/feature/test", "HEAD")
        _git(root, "update-ref", "-d", "refs/remotes/origin/main")
        self.assertAllows(root, "git push -f origin feature/test")

    def test_outside_a_repo_allows(self):
        root = self._addon_repo()
        self.assertAllows(root, "git -C /no/such/dir push -f origin feature/test")


class TestReviewBypasses(PublishedRepoTestCase):
    def test_forced_matching_refspec_blocks(self):
        root = self._ahead_repo()
        self.assertBlocks(root, "R10", "git push -f origin :", "git push origin +:", "git push --force origin :")
        self.assertAllows(root, "git push origin :")

    def test_forced_wildcard_under_heads_blocks(self):
        root = self._ahead_repo()
        self.assertBlocks(
            root,
            "R10",
            "git push origin '+refs/heads/*:refs/heads/*'",
            "git push -f origin 'refs/heads/*'",
            "git push -f origin 'refs/*:refs/*'",
        )
        self.assertAllows(
            root,
            "git push origin 'refs/heads/*:refs/heads/*'",
            "git push -f origin 'refs/tags/*:refs/tags/*'",
        )

    def test_every_false_spelling_of_draft_blocks(self):
        root = self._addon_repo()
        spellings = ("0", "f", "F", "false", "FALSE", "False")
        self.assertBlocks(root, "R7", *(f"gh pr create --draft={v} --fill" for v in spellings))
        self.assertBlocks(root, "R7", *(f"gh pr create -d={v} --fill" for v in spellings))
        self.assertAllows(root, "gh pr create --draft=true --fill", "gh pr create -d=T --fill")

    def test_amend_is_exempt_only_after_a_commit_joined_by_and(self):
        root = self._published_repo()
        self.assertBlocks(
            root,
            "R9",
            "git commit -m 'docs: x'; git commit --amend",
            "git commit -m 'docs: x'\ngit commit --amend",
            "git commit -m 'docs: x' || git commit --amend",
            "git commit -m 'docs: x' | cat && git commit --amend",
            "git commit -m 'docs: x' || true && git commit --amend",
            "git commit --dry-run && git commit --amend",
            "! git commit -m 'docs: x' && git commit --amend",
            "echo $(git commit -m 'docs: x') && git commit --amend",
        )
        self.assertAllows(
            root,
            "git commit -m 'docs: x' && ls && git commit --amend",
            "git commit -m 'docs: x' &&\ngit commit --amend",
            "git commit -m 'docs: x' && git commit --amend -m \"$(date)\"",
        )

    def test_amend_follows_a_literal_cd(self):
        root = self._published_repo()
        local = self._other_worktree(root, "local", ahead=True)
        self.assertAllows(root, f"cd {local} && git commit --amend", "cd .worktrees/local; git commit --amend")
        self.assertBlocks(local, "R9", f"cd {root} && git commit --amend", f"cd {local} && git -C {root} commit --amend")

    def test_force_push_follows_a_literal_cd(self):
        root = self._published_repo()
        local = self._other_worktree(root, "local", ahead=True)
        self._track(local, "local")
        published = self._other_worktree(root, "published", ahead=False)
        self._track(published, "published")
        _git(local, "update-ref", "refs/remotes/origin/local", "HEAD")
        self.assertAllows(published, f"cd {local} && git push -f")
        self.assertBlocks(local, "R10", f"cd {published} && git push -f")

    def test_unfollowable_cd_allows_what_needs_the_directory(self):
        root = self._published_repo()
        self.assertAllows(
            root,
            'cd "$DIR" && git commit --amend',
            "cd - && git commit --amend",
            "cd /no/such/dir; git commit --amend",
            "(cd sub && ls); git commit --amend",
            "cd Addon | cat; git commit --amend",
            'cd "$DIR" && git push -f',
        )
        self.assertBlocks(root, "R10", 'cd "$DIR" && git push -f origin main')
        self.assertBlocks(root, "R9", f'cd "$DIR" && git -C {root} commit --amend')

    def test_powershell_backtick_continuation(self):
        root = self._ahead_repo()
        cp = self._run(root, "gh pr create `\n  --draft --fill", tool_name="PowerShell")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        for command in ("git push `\n  -f origin main", "git push `\r\n  -f origin main"):
            cp = self._run(root, command, tool_name="PowerShell")
            self.assertEqual(cp.returncode, 2, cp.stderr)
            self.assertIn("R10", cp.stderr)

    def test_abbreviated_long_options(self):
        root = self._published_repo()
        self.assertBlocks(root, "R9", "git commit --amen", "git commit --am --no-edit")
        self.assertBlocks(root, "R10", "git push --force-w origin main", "git push --forc origin main")
        self.assertAllows(root, "git push --fol origin main", "git commit --al -m 'docs: x'")

    def test_mirror_is_forced(self):
        root = self._ahead_repo()
        self.assertBlocks(root, "R10", "git push --mirror", "git push --mirror origin")
        self.assertAllows(root, "git push --mirror --dry-run origin")

    def test_wrapped_and_absolute_programs(self):
        root = self._ahead_repo()
        self.assertBlocks(root, "R10", "command git push -f origin main", "/usr/bin/git push -f origin main")
        self.assertBlocks(root, "R7", "env GH_PAGER= gh pr create --fill", "/usr/bin/gh pr create --fill")
        self.assertBlocks(root, "R10", "env -u X -i git push -f origin main")
        self.assertAllows(root, "command -v git push -f origin main", "env | grep gh")

    def test_web_message_names_a_working_command(self):
        root = self._addon_repo()
        for command in ("gh pr create --web", "gh pr create -w"):
            cp = self._run(root, command)
            self.assertEqual(cp.returncode, 2, cp.stderr)
            self.assertIn("drop --web", cp.stderr)

    def test_bare_force_push_under_matching_blocks(self):
        root = self._ahead_repo()
        _git(root, "config", "push.default", "matching")
        self.assertBlocks(root, "R10", "git push -f", "git push -f origin")
        self.assertAllows(root, "git push", "git push -f origin feature/test")


class TestGuardGaps(PublishedRepoTestCase):
    """Issue 75: `cd` before a commit, wrapped commands and git aliases."""

    def _alias(self, root: Path, name: str, value: str) -> None:
        _git(root, "config", f"alias.{name}", value)

    def test_commit_rules_follow_a_literal_cd(self):
        root = self._published_repo()
        trunk = root / ".worktrees" / "trunk"
        _git(root, "worktree", "add", str(trunk), "main")
        # The hook runs in the branch worktree; the commit lands on main.
        self.assertBlocks(root, "R1", f"cd {trunk} && git commit -m 'docs: x'", f"cd {trunk}; git commit -m 'docs: x'")
        # The hook runs on main; the commit lands on a feature branch.
        self.assertAllows(trunk, f"cd {root} && git commit -m 'docs: x'")
        self.assertBlocks(trunk, "R2", f"cd {root} && git commit -n -m 'docs: x'")

    def test_commit_rules_with_an_unknown_directory_only_need_no_directory(self):
        root = self._published_repo()
        trunk = root / ".worktrees" / "trunk"
        _git(root, "worktree", "add", str(trunk), "main")
        self.assertAllows(trunk, 'cd "$DIR" && git commit -m "docs: x"', "cd /no/such/dir; git commit -m 'docs: x'")
        self.assertBlocks(trunk, "R2", 'cd "$DIR" && git commit --no-verify -m "docs: x"')

    def test_staging_is_judged_in_the_directory_of_the_commit(self):
        root = self._published_repo()
        other = self._other_worktree(root, "other", ahead=False)
        self.assertAllows(root, f"cd {other} && git add -A && cd {root} && git commit -m 'docs: x'")
        self.assertBlocks(root, "R6", f"cd {other} && git add -A && git commit -m 'docs: x'")

    def test_wrapped_git_is_judged_like_plain_git(self):
        root = self._ahead_repo()
        self.assertBlocks(
            root,
            "R10",
            "sudo git push -f origin main",
            "sudo -u root -E git push -f origin main",
            "sudo -- git push -f origin main",
            'bash -c "git push -f origin main"',
            "sh -c 'git push -f origin main'",
            "bash -lc 'git push -f origin main'",
            "sudo bash -c 'echo hi; git push -f origin main'",
            "bash -c \"bash -c 'git push -f origin main'\"",
            'env -S "git push -f origin main"',
            "env -S'git push -f' origin main",
        )
        self.assertBlocks(root, "R2", "bash -c 'git commit --no-verify -m x'", "sudo git commit -n -m x")
        self.assertBlocks(root, "R7", "sudo gh pr create --fill", "bash -c 'gh pr create --fill'")
        self.assertAllows(
            root,
            "sudo git push origin feature/test",
            "bash -c 'git push origin feature/test'",
            "bash -c 'git status'",
            "bash ./script.sh",
            "sudo ls",
            "sh -c 'git push -n -f origin main'",
        )

    def test_empty_or_comment_only_script_does_not_hide_the_next_command(self):
        root = self._ahead_repo()
        for script in ("bash -c ''", "bash -c '# nothing'", "sh -c ' '", "env -S ''", "env -S '# nothing'"):
            self.assertBlocks(root, "R10", f"{script} && git push -f origin main")
        self.assertBlocks(root, "R10", "env -S '' git push -f origin main")
        self.assertAllows(root, "bash -c '' && git push origin feature/test", "env -S ''")

    def test_env_split_string_options_do_not_hide_the_command(self):
        root = self._ahead_repo()
        self.assertBlocks(
            root,
            "R10",
            "env -S '' -- git push -f origin main",
            "env -S '' -i git push -f origin main",
            "env -S '' -u FOO git push -f origin main",
            "env -S '' FOO=1 git push -f origin main",
            "env -S '' -S '' -i git push -f origin main",
            "env -S '-i git push -f origin main'",
            "env -S '-- git push -f origin main'",
            "env -i git push -f origin main",
            "env -- git push -f origin main",
            "sudo env -S '' -- git push -f origin main",
            "bash -c \"env -S '' -i git push -f origin main\"",
        )
        self.assertAllows(
            root, "env -S '' -- git push origin feature/test", "env -S '' -i git status", "env -S ''", "env -S '' --"
        )

    def test_env_options_are_skipped_by_one_table(self):
        root = self._ahead_repo()
        push = "git push -f origin main"
        forms = (
            "-iu X", "-P DIR", "-a NAME", "-i -u X", "-uX", "-iuX", "-0", "-v", "-vi", "-ia NAME", "-iC /", "-iPDIR",
            "--ignore-environment", "--null", "--debug", "--unset=X", "--unset X", "--chdir=/", "--argv0=NAME",
            "--argv0 NAME", "--ignore-env", "--unset=X --debug", "--block-signal", "--block-signal=PIPE",
            "--default-signal=PIPE", "--ignore-signal", "--list-signal-handling", "--env0-from=FILE", "-", "-i -",
            "-i -- FOO=1", "-iu X -a NAME -v FOO=1",
        )
        for form in forms:
            self.assertBlocks(root, "R10", f"env {form} {push}", f"sudo env {form} {push}", f"bash -c 'env {form} {push}'")
        self.assertBlocks(root, "R10", f"sudo -u root env -iu X {push}", f"env -iu X env -a NAME {push}")
        self.assertBlocks(root, "R2", "env -iu X git commit --no-verify -m x", "env -a NAME git commit -n -m x")
        self.assertBlocks(root, "R7", "env -iu X gh pr create --fill", "env -P DIR gh pr create --fill")

    def test_env_with_an_unknown_option_blocks_a_guarded_command(self):
        root = self._ahead_repo()
        for option in ("-Z", "-iZ", "--bogus", "--ign", "-i-"):
            self.assertBlocks(
                root,
                "R11",
                f"env {option} git push -f origin main",
                f"sudo env {option} git push origin feature/test",
                f"env {option} git commit -m x",
                f"env {option} gh pr create --fill",
            )
        self.assertAllows(root, "env -Z ls", "env --bogus make test", "env -Z")

    def test_env_options_do_not_block_other_commands(self):
        root = self._ahead_repo()
        self.assertAllows(
            root,
            "env -iu X git push origin feature/test",
            "env -P DIR git push origin feature/test",
            "env -a NAME git push origin feature/test",
            "env --unset=X --argv0=NAME git push origin feature/test",
            "env -i",
            "env -iu X",
            "env FOO=1 ls",
            "env FOO=1 make test",
            "env -u X -a NAME ls",
            "env -iu X git status",
            "env -iu X git push -n -f origin main",
            "sudo env -iu X git push origin feature/test",
        )

    def test_every_listed_wrapper_is_looked_into(self):
        root = self._ahead_repo()
        for shell in ("zsh", "dash", "ksh", "ash"):
            self.assertBlocks(root, "R10", f"{shell} -c 'git push -f origin main'")
        self.assertBlocks(root, "R10", "doas git push -f origin main", "doas -u root git push -f origin main")

    def test_env_chdir_is_followed_like_cd(self):
        root = self._published_repo()
        local = self._other_worktree(root, "local", ahead=True)
        self.assertAllows(root, f"env -C {local} git commit --amend", f"env --chdir={local} git commit --amend")
        self.assertBlocks(local, "R9", f"env -C {root} git commit --amend", f"env -C{root} git commit --amend")
        self.assertAllows(local, 'env -C "$DIR" git commit --amend')

    def test_cd_inside_a_wrapped_script_stays_inside(self):
        root = self._published_repo()
        local = self._other_worktree(root, "local", ahead=True)
        self.assertAllows(root, f"bash -c 'cd {local} && git commit --amend'")
        self.assertBlocks(local, "R9", f"bash -c 'cd {root} && git commit --amend'")
        # The wrapper's cd must not leak to the command after it.
        self.assertBlocks(local, "R9", f"bash -c 'cd {root}'; git -C {root} commit --amend")

    def test_unreadable_wrapped_script_that_mentions_a_guarded_command_blocks(self):
        root = self._ahead_repo()
        self.assertBlocks(
            root,
            "R11",
            'CMD="git push -f origin main"; bash -c "$CMD"',
            'X="git push"; bash -c "$X -f origin main"',
            "sh -c \"$CMD\" && gh pr create --fill",
            'bash -c "git push -f \\"origin main"',
        )
        message = self._run(root, 'CMD="git push"; bash -c "$CMD"').stderr
        self.assertIn("run the plain command", message)
        self.assertAllows(root, 'bash -c "$CMD"', 'bash -c "$(cat plan.sh)"', "bash -c 'echo it's'")

    def test_git_alias_is_judged_like_its_expansion(self):
        root = self._ahead_repo()
        self._alias(root, "fp", "push -f")
        self._alias(root, "amd", "commit --amend")
        self._alias(root, "ci", "commit -n")
        self._alias(root, "shellpush", "!git push -f")
        self._alias(root, "quoted", 'push --force "origin" main')
        self.assertBlocks(root, "R10", "git fp origin main", "git shellpush origin main", "git quoted", "git -C . fp origin main")
        self.assertBlocks(root, "R2", 'git ci -m "docs: x"')
        self.assertAllows(root, "git fp origin feature/test --dry-run", "git fp -n origin main", "git nosuchalias origin main")
        published = self._published_repo()
        self._alias(published, "amd", "commit --amend")
        self.assertBlocks(published, "R9", "git amd", "git amd -m x")

    def test_git_alias_is_looked_up_in_the_target_directory(self):
        root = self._ahead_repo()
        other = self._other_worktree(root, "other", ahead=False)
        _git(root, "config", "alias.fp", "push -f")
        self.assertBlocks(root, "R10", f"cd {other} && git fp origin main", f"git -C {other} fp origin main")
        # No directory, no lookup: the guard allows what it cannot read.
        self.assertAllows(root, 'cd "$DIR" && git fp origin feature/test', 'cd "$DIR" && git fp')

    def test_alias_of_an_alias_is_not_followed(self):
        root = self._ahead_repo()
        self._alias(root, "fp", "push -f")
        self._alias(root, "fp2", "fp")
        self.assertAllows(root, "git fp2 origin main")


class TestRuleGroupsRunSeparately(PublishedRepoTestCase):
    def test_bad_repo_json_still_applies_later_rules_without_noise(self):
        root = self._addon_repo()
        (root / ".claude").mkdir()
        (root / ".claude" / "repo.json").write_text('{"nope": 1}', encoding="utf-8")
        for rule, command in (
            ("R7", "git commit -m x && gh pr create --fill"),
            ("R10", "git commit -m x && git push -f origin main"),
        ):
            cp = self._run(root, command)
            self.assertEqual(cp.returncode, 2, cp.stderr)
            self.assertTrue(cp.stderr.startswith(f"{rule} blocked"), cp.stderr)


class TestUnknownKind(GuardCommitTestCase):
    def test_unknown_kind_on_feature_branch_allows(self):
        root = _helpers.make_temp_repo(
            {"README.md": "hello\n"},
            commits=[{"add": ["README.md"], "message": "chore: init"}],
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self._feature_branch(root)
        (root / "README.md").write_text("hello again\n", encoding="utf-8")
        _git(root, "add", "README.md")
        cp = self._run(root, 'git commit -m "feat: something"')
        self.assertEqual(cp.returncode, 0, cp.stderr)


if __name__ == "__main__":
    unittest.main()
