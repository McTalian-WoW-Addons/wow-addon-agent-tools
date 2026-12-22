"""Tests for review.py: ranges, hunks and env on temp git repos; PR commands on a fake gh."""

from __future__ import annotations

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

from _helpers import json_out, make_temp_repo, run_script
import _gh
import review
import verify

SHA_A = "a" * 40
SHA_B = "b" * 40


def git(root: Path, *args: str) -> str:
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    proc = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, env=env
    )
    return proc.stdout.strip()


def commit(root: Path, name: str, content: str) -> str:
    (root / name).write_text(content, encoding="utf-8")
    git(root, "add", name)
    git(root, "commit", "-m", f"chore: {name}")
    return git(root, "rev-parse", "HEAD")


class RepoTestCase(unittest.TestCase):
    def setUp(self):
        self.root = make_temp_repo({"base.txt": "base\n"}, commits=[{"files": {"base.txt": "1\n"}}])
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "switch", "-c", "feature")
        self.reviewed = commit(self.root, "one.txt", "one\n")

    def advance_main(self):
        git(self.root, "switch", "main")
        commit(self.root, "main.txt", "main\n")
        git(self.root, "switch", "feature")

    def ranges(self, since: str | None) -> dict:
        args = ["ranges", "--base", "main", "--json"]
        if since:
            args += ["--since", since]
        cp = run_script("review.py", *args, cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return json_out(cp)

    def assert_skipped(self, result: dict, reason: str):
        self.assertEqual(result["incrementalSkipped"], reason)
        self.assertIsNone(result["incrementalRange"])
        self.assertEqual(result["incrementalFiles"], [])


class RangesTests(RepoTestCase):
    def test_without_since(self):
        result = self.ranges(None)
        merge_base = git(self.root, "rev-parse", "main")
        self.assertEqual(result["mergeBaseSha"], merge_base)
        self.assertEqual(result["mergeBaseRange"], f"{merge_base}..HEAD")
        self.assertIsNone(result["incrementalRange"])
        self.assertIsNone(result["incrementalSkipped"])
        self.assertEqual(result["files"], ["one.txt"])

    def test_normal_incremental(self):
        commit(self.root, "two.txt", "two\n")
        result = self.ranges(self.reviewed)
        self.assertEqual(result["incrementalRange"], f"{self.reviewed}..HEAD")
        self.assertIsNone(result["incrementalSkipped"])
        self.assertEqual(result["files"], ["one.txt", "two.txt"])
        self.assertEqual(result["incrementalFiles"], ["two.txt"])

    def test_rebase(self):
        self.advance_main()
        git(self.root, "rebase", "main")
        self.assert_skipped(self.ranges(self.reviewed), "not-an-ancestor")

    def test_unknown_commit(self):
        self.assert_skipped(self.ranges(SHA_A), "not-an-ancestor")

    def test_merge_of_base(self):
        self.advance_main()
        git(self.root, "merge", "--no-ff", "--no-edit", "main")
        commit(self.root, "two.txt", "two\n")
        result = self.ranges(self.reviewed)
        self.assert_skipped(result, "merged-base")
        self.assertEqual(result["files"], ["one.txt", "two.txt"])

    def test_merge_of_a_side_branch_stays_incremental(self):
        git(self.root, "switch", "-c", "side")
        commit(self.root, "side.txt", "side\n")
        git(self.root, "switch", "feature")
        git(self.root, "merge", "--no-ff", "--no-edit", "side")
        result = self.ranges(self.reviewed)
        self.assertEqual(result["incrementalFiles"], ["side.txt"])

    def test_merge_of_base_before_the_reviewed_commit_stays_incremental(self):
        self.advance_main()
        git(self.root, "merge", "--no-ff", "--no-edit", "main")
        since = git(self.root, "rev-parse", "HEAD")
        commit(self.root, "two.txt", "two\n")
        self.assertEqual(self.ranges(since)["incrementalFiles"], ["two.txt"])

    def test_no_change(self):
        self.assert_skipped(self.ranges(self.reviewed), "no-change")
        git(self.root, "commit", "--allow-empty", "-m", "chore: rerun")
        self.assert_skipped(self.ranges(self.reviewed), "no-change")

    def test_unknown_base_fails(self):
        cp = run_script("review.py", "ranges", "--base", "nope", cwd=self.root)
        self.assertEqual(cp.returncode, 1)

    def test_short_since_is_usage(self):
        cp = run_script("review.py", "ranges", "--base", "main", "--since", "abc", cwd=self.root)
        self.assertEqual(cp.returncode, 2)


class HunksTests(RepoTestCase):
    def test_known_diff(self):
        commit(self.root, "a b.txt", "1\n2\n3\n4\n5\n6\n")
        commit(self.root, "gone.txt", "x\n")
        start = git(self.root, "rev-parse", "HEAD")
        # line 2 changed, line 4 removed, two lines appended; "++ x" mimics a header
        (self.root / "a b.txt").write_text("1\nTWO\n3\n5\n6\n++ x\n8\n", encoding="utf-8")
        (self.root / "new.txt").write_text("n\n", encoding="utf-8")
        git(self.root, "rm", "-q", "gone.txt")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "chore: edit")
        cp = run_script("review.py", "hunks", "--range", f"{start}..HEAD", "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(json_out(cp), {"a b.txt": [[2, 2], [6, 7]], "new.txt": [[1, 1]]})

    def test_paths_git_quotes(self):
        names = ['say "hi".txt', "back\\slash.txt", "tab\there.txt", "caf\u00e9 \x01.txt"]
        for name in names:
            (self.root / name).write_text("1\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "chore: odd names")
        cp = run_script("review.py", "hunks", "--range", "HEAD~1..HEAD", "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(json_out(cp), {name: [[1, 1]] for name in names})

    def test_configured_inter_hunk_context_is_ignored(self):
        commit(self.root, "gap.txt", "1\n2\n3\n4\n5\n")
        commit(self.root, "gap.txt", "ONE\n2\n3\n4\nFIVE\n")
        git(self.root, "config", "diff.interHunkContext", "10")
        cp = run_script("review.py", "hunks", "--range", "HEAD~1..HEAD", "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(json_out(cp), {"gap.txt": [[1, 1], [5, 5]]})

    def test_bare_cr_in_content_is_not_a_line_break(self):
        forged = "x\rdiff --git a/f b/f\r+++ b/fake.py\r@@ -0,0 +7,3 @@\n"
        commit(self.root, "cr.txt", "a\n")
        commit(self.root, "cr.txt", forged)
        cp = run_script("review.py", "hunks", "--range", "HEAD~1..HEAD", "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(json_out(cp), {"cr.txt": [[1, 1]]})

    def test_not_a_range_is_usage(self):
        cp = run_script("review.py", "hunks", "--range", "HEAD", cwd=self.root)
        self.assertEqual(cp.returncode, 2)


class FanoutVerifyTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.shipped = self.dir / "shipped.js"
        self.shipped.write_text("const a = 1\nreturn a\n", encoding="utf-8")

    def verify(self, path: Path | None) -> dict:
        return review.fanout_verify(path, self.shipped)

    def test_identical_copy_matches(self) -> None:
        copy = self.dir / "copy.js"
        copy.write_text("const a = 1\nreturn a\n", encoding="utf-8")
        out = self.verify(copy)
        self.assertEqual(out["status"], "match")
        self.assertEqual(out["actual"], out["expected"])

    def test_line_endings_and_trailing_blank_space_do_not_count(self) -> None:
        copy = self.dir / "copy.js"
        copy.write_bytes(b"const a = 1\r\nreturn a")
        self.assertEqual(self.verify(copy)["status"], "match")

    def test_changed_line_is_a_mismatch(self) -> None:
        copy = self.dir / "copy.js"
        copy.write_text("const a = 2\nreturn a\n", encoding="utf-8")
        out = self.verify(copy)
        self.assertEqual(out["status"], "mismatch")
        self.assertNotEqual(out["actual"], out["expected"])

    def test_dropped_line_is_a_mismatch(self) -> None:
        copy = self.dir / "copy.js"
        copy.write_text("const a = 1\n", encoding="utf-8")
        self.assertEqual(self.verify(copy)["status"], "mismatch")

    def test_missing_path_warns(self) -> None:
        out = self.verify(None)
        self.assertEqual(out["status"], "unverified")
        self.assertIn("not checked", out["warning"])

    def test_unreadable_path_warns(self) -> None:
        for path in (self.dir / "absent.js", self.dir):
            with self.subTest(path=path.name):
                out = self.verify(path)
                self.assertEqual(out["status"], "unverified")
                self.assertIn("not checked", out["warning"])

    def test_not_text_warns(self) -> None:
        copy = self.dir / "copy.js"
        copy.write_bytes(b"\xff\xfe\x00")
        self.assertEqual(self.verify(copy)["status"], "unverified")

    def test_the_shipped_file_matches_itself(self) -> None:
        self.assertEqual(review.fanout_verify(review.FANOUT_PATH)["status"], "match")

    def test_command_exit_codes(self) -> None:
        copy = self.dir / "copy.js"
        for text, status, code in (
            (FANOUT_TEXT_SENTINEL, "mismatch", 1),
        ):
            copy.write_text(text, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                got = review.main(["fanout-verify", "--json", "--script-file", str(copy)])
            self.assertEqual(got, code)
            self.assertEqual(json.loads(out.getvalue())["status"], status)
        shipped = review.FANOUT_PATH.read_text(encoding="utf-8")
        copy.write_text(shipped, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(review.main(["fanout-verify", "--json", "--script-file", str(copy)]), 0)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(review.main(["fanout-verify", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "unverified")


FANOUT_TEXT_SENTINEL = "not the fan-out\n"


class EnvTests(RepoTestCase):
    def add_worktree(self, branch: str) -> Path:
        parent = Path(tempfile.mkdtemp(prefix="wow-dev-test-"))
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        path = parent / "tree"
        git(self.root, "worktree", "add", "-b", branch, str(path))
        return path

    def env(self, cwd: Path, **extra: str) -> dict:
        home = Path(tempfile.mkdtemp(prefix="wow-dev-test-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        cp = run_script("review.py", "env", "--json", cwd=cwd, env={"HOME": str(home), **extra})
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return json_out(cp)

    def test_plain_checkout(self):
        git(self.root, "switch", "-c", "worktree-bridge-cse_x")
        self.assertEqual(
            self.env(self.root)["checkout"],
            {"linkedWorktree": False, "branch": "worktree-bridge-cse_x", "mode": "enter-worktree"},
        )

    def test_spawned_session_worktree(self):
        self.assertEqual(
            self.env(self.add_worktree("worktree-bridge-cse_x"))["checkout"],
            {"linkedWorktree": True, "branch": "worktree-bridge-cse_x", "mode": "in-place"},
        )

    def test_other_linked_worktree(self):
        self.assertEqual(
            self.env(self.add_worktree("other"))["checkout"],
            {"linkedWorktree": True, "branch": "other", "mode": "enter-worktree"},
        )

    def test_toolchain_absent(self):
        result = self.env(self.root, WOW_UI_SOURCE=str(self.root / "missing"))
        self.assertFalse(result["wowUiSource"]["present"])
        self.assertEqual(set(result["wowUiSource"]["refs"].values()), {False})
        self.assertFalse(result["deckConfigured"])

    def test_wow_ui_source_refs(self):
        git(self.root, "branch", "live")
        refs = self.env(self.root, WOW_UI_SOURCE=str(self.root))["wowUiSource"]["refs"]
        self.assertTrue(refs["retail"])
        self.assertFalse(refs["classic_era"])

    def test_deck_configured_from_the_main_checkout_env_file(self):
        tree = self.add_worktree("other")
        (self.root / ".env").write_text("DECK_HOST=deck@example.test\n", encoding="utf-8")
        self.assertTrue(self.env(tree)["deckConfigured"])

    def test_deck_configured_from_the_environment(self):
        self.assertTrue(self.env(self.root, DECK_HOST="deck@example.test")["deckConfigured"])


def report(sha: str, verdict: str = "Clean", findings: str = "") -> str:
    return (
        "<!-- wow-dev:review-pr -->\n"
        f"> **{verdict}** · 0 ⛔ · 0 ⚠️ · reviewed {sha} · full\n"
        f"<!-- wow-dev:reviewed sha={sha} mode=full since=- -->\n"
        "### Mechanical\nok\n"
        f"### Findings\n{findings}\n"
        "### Notes\n> **Changes needed** quoted\n"
    )


def comment(cid: int, login: str, body: str) -> dict:
    stamp = f"2026-01-01T00:00:{cid:02d}Z"
    return {
        "id": cid,
        "login": login,
        "body": body,
        "url": f"u{cid}",
        "createdAt": stamp,
        "updatedAt": stamp,
    }


class PriorTests(unittest.TestCase):
    def prior(self, *comments: dict) -> dict:
        with mock.patch.object(_gh, "whoami", return_value="me"):
            with mock.patch.object(_gh, "issue_comments", return_value=list(comments)):
                return review.prior(1)

    def test_no_comments(self):
        self.assertEqual(
            self.prior(),
            {"me": "me", "ownLastReport": None, "priorContext": None, "mode": "full"},
        )

    def test_picks_only_own_sentinel_comments_with_a_digest(self):
        result = self.prior(
            comment(1, "me", report(SHA_A, "Changes needed")),
            comment(2, "me", report(SHA_A, "Clean — needs in-game check")),
            comment(3, "other", report(SHA_B)),
            comment(4, "me", "<!-- wow-dev:review-pr -->\nno digest"),
            comment(5, "me", "quoting\n" + report(SHA_B)),
            comment(6, "me", report(SHA_B).replace("review-pr -->", "review-pr:superseded -->", 1)),
            comment(7, "me", report("abc")),
        )
        self.assertEqual(
            result["ownLastReport"],
            {
                "id": 2,
                "url": "u2",
                "reviewedSha": SHA_A,
                "verdict": "clean-needs-ingame",
                "complete": True,
                "lastId": 0,
            },
        )
        self.assertEqual(result["mode"], "incremental-eligible")

    def test_quoted_digest_is_not_state(self):
        digest = f"<!-- wow-dev:reviewed sha={SHA_B} mode=full since=- -->"
        for body in (
            f"<!-- wow-dev:review-pr -->\nsee `{digest}`",
            f"<!-- wow-dev:review-pr -->\n> {digest}",
            f"<!-- wow-dev:review-pr -->\n### Notes\n{digest}",
        ):
            self.assertIsNone(self.prior(comment(1, "me", body))["ownLastReport"], body)

    def test_digest_in_a_code_block_is_not_state(self):
        digest = f"<!-- wow-dev:reviewed sha={SHA_B} mode=full since=- -->"
        for block in (
            f"```\n{digest}\n```",
            f"```markdown\n{digest}\n```",
            f"~~~~\n~~~\n{digest}\n~~~~",
            f"````\n```\n{digest}\n````",
            f"  ```\n{digest}\n  ```",
            f"```\n{digest}",
            f"text\n\n    {digest}",
            f"text\n\n\t{digest}",
        ):
            body = f"<!-- wow-dev:review-pr -->\n{block}"
            self.assertIsNone(self.prior(comment(1, "me", body))["ownLastReport"], block)

    def test_digest_after_a_closed_fence_counts(self):
        quoted = f"```\n<!-- wow-dev:reviewed sha={SHA_B} mode=full since=- -->\n```\n"
        body = report(SHA_A).replace("review-pr -->\n", "review-pr -->\n" + quoted, 1)
        result = self.prior(comment(1, "me", body))
        self.assertEqual(result["ownLastReport"]["reviewedSha"], SHA_A)

    def test_real_digest_wins_over_an_earlier_quoted_one(self):
        quoted = f"> <!-- wow-dev:reviewed sha={SHA_B} mode=full since=- -->\n"
        body = report(SHA_A).replace("review-pr -->\n", "review-pr -->\n" + quoted, 1)
        result = self.prior(comment(1, "me", body.replace("\n", "\r\n")))
        self.assertEqual(result["ownLastReport"]["reviewedSha"], SHA_A)

    def test_foreign_report_is_ignored(self):
        foreign = report(SHA_B, findings="| ID |\n|---|\n| X1 |\n")
        result = self.prior(comment(1, "other", foreign))
        self.assertEqual(
            result,
            {"me": "me", "ownLastReport": None, "priorContext": None, "mode": "full"},
        )
        result = self.prior(comment(1, "me", report(SHA_A)), comment(2, "other", foreign))
        self.assertEqual(result["priorContext"], {"login": "me", "findings": [], "dismissed": [], "merges": {}, "postedAt": "2026-01-01T00:00:01Z", "unchecked": [], "unreviewedFiles": None})

    def test_own_report_findings_are_the_context(self):
        table = (
            "| ID | sev | where | problem | fix | reviewer |\n"
            "|---|---|---|---|---|---|\n"
            "| F1 | must | `a.lua:3` | uses a \\| b | guard it | lua |\n"
        )
        result = self.prior(comment(1, "me", report(SHA_A, findings=table)))
        self.assertEqual(
            result["priorContext"],
            {
                "login": "me",
                "findings": [
                    {
                        "id": "F1",
                        "sev": "must",
                        "where": "`a.lua:3`",
                        "problem": "uses a | b",
                        "fix": "guard it",
                        "reviewer": "lua",
                    }
                ],
                "dismissed": [],
                "merges": {},
                "postedAt": "2026-01-01T00:00:01Z",
                "unchecked": [],
                "unreviewedFiles": None,
            },
        )

    def test_an_incomplete_report_is_no_base_for_an_incremental_round(self):
        incomplete = report(SHA_A, "Incomplete")
        marked = report(SHA_A, "Changes needed").replace("since=- -->", "since=- complete=no -->")
        for body in (incomplete, marked):
            result = self.prior(comment(1, "me", body))
            self.assertFalse(result["ownLastReport"]["complete"], body)
            self.assertEqual(result["mode"], "full", body)

    def test_unchecked_items_are_context(self):
        body = report(SHA_A).replace("### Notes", "### Unchecked\n\n- flavor — Unchecked: forever\n### Notes")
        result = self.prior(comment(1, "me", body))
        self.assertEqual(result["priorContext"]["unchecked"], ["flavor — Unchecked: forever"])

    def test_report_without_findings(self):
        result = self.prior(comment(1, "me", report(SHA_A, findings="None.")))
        self.assertEqual(result["priorContext"], {"login": "me", "findings": [], "dismissed": [], "merges": {}, "postedAt": "2026-01-01T00:00:01Z", "unchecked": [], "unreviewedFiles": None})
        self.assertEqual(result["ownLastReport"]["verdict"], "clean")


class PrCommandTests(unittest.TestCase):
    PR = {
        "number": 7, "title": "t", "body": "b", "author": "me", "isDraft": True,
        "headSha": SHA_A, "headRef": "f", "baseRef": "main", "url": "u",
        "labels": ["x"], "files": [{"path": "a", "status": "added"}],
        "mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY", "isFork": False,
    }  # fmt: skip

    def main(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(_gh, "pr", return_value=dict(self.PR)):
            with mock.patch.object(_gh, "whoami", return_value="me"):
                with contextlib.redirect_stdout(out):
                    code = review.main([*argv, "--json"])
        return code, out.getvalue()

    def test_intake(self):
        code, out = self.main("intake", "--pr", "7")
        result = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(
            list(result),
            ["number", "title", "body", "author", "me", "ownPr", "isDraft", "isFork", "headRef",
             "headSha", "baseRef", "url", "files", "labels", "mergeable", "mergeStateStatus"],
        )  # fmt: skip
        self.assertTrue(result["ownPr"])
        self.assertEqual(
            (result["mergeable"], result["mergeStateStatus"]), ("CONFLICTING", "DIRTY")
        )

    def test_head_unmoved(self):
        code, out = self.main("head", "--pr", "7", "--expect", SHA_A)
        self.assertEqual((code, json.loads(out)), (0, {"moved": False, "head": SHA_A}))

    def test_head_moved_exits_1(self):
        code, out = self.main("head", "--pr", "7", "--expect", SHA_B)
        self.assertEqual((code, json.loads(out)), (1, {"moved": True, "head": SHA_A}))

    def test_gh_error_exits_1(self):
        error = _gh.GhError(["gh"], 1, "boom")
        err = io.StringIO()
        with mock.patch.object(_gh, "whoami", side_effect=error):
            with contextlib.redirect_stderr(err):
                self.assertEqual(review.main(["prior", "--pr", "7"]), 1)
        self.assertIn("boom", err.getvalue())


class GlobTests(unittest.TestCase):
    def test_double_star_crosses_directories_and_star_does_not(self):
        for pattern, path, expected in (
            ("A/**/*.lua", "A/Core.lua", True),
            ("A/**/*.lua", "A/x/y/Core.lua", True),
            ("A/**/*.lua", "B/A/Core.lua", False),
            ("A/*.lua", "A/x/Core.lua", False),
            ("**/*.toc", "A.toc", True),
            ("**/CLAUDE.md", "sub/CLAUDE.md", True),
            ("**/CLAUDE.md", "NOTCLAUDE.md", False),
            (".claude/**", ".claude/a/b.md", True),
            (".claude/**", ".claude", False),
            ("**", "a", True),
            ("A/*.lua", "a/Core.lua", False),
        ):
            with self.subTest(pattern=pattern, path=path):
                self.assertEqual(review.glob_match(pattern, path), expected)


class SelectTests(unittest.TestCase):
    """File lists against the real ROSTER.md and profiles of temp repos."""

    LUA = "lua-convention-reviewer"
    FLAVOR = "flavor-compat-reviewer"
    LOCALE = "localization-reviewer"
    COMMIT = "commit-type-reviewer"
    PROSE = "skill-prose-reviewer"
    LOGIC = "code-correctness-reviewer"
    SECURITY = "security-reviewer"
    PYTHON = "python-reviewer"

    def repo(self, interfaces: str = "120001, 11507") -> Path:
        root = make_temp_repo(
            {
                "Addon/Addon.toc": f"## Interface: {interfaces}\n",
                "Addon/locale/enUS.lua": "\n",
                "Addon_spec/Core_spec.lua": "\n",
                "Addon_Mod/Addon_Mod.toc": f"## Interface: {interfaces}\n",
            }
        )
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return root

    def select(self, root: Path, files: list[str], *args: str) -> dict:
        stdin = "".join(f"{f}\n" for f in files)
        cp = run_script("review.py", "select", "--files-from", "-", "--json", *args,
                        cwd=root, stdin=stdin)  # fmt: skip
        self.assertEqual(cp.returncode, 0, cp.stderr)
        result = json_out(cp)
        names = [r["name"] for r in result["reviewers"] + result["skipped"]]
        self.assertEqual(
            sorted(names), sorted([self.LUA, self.FLAVOR, self.LOCALE, self.COMMIT, self.PROSE, self.LOGIC, self.SECURITY, self.PYTHON])
        )
        return result

    def selected(self, result: dict) -> set[str]:
        return {r["name"] for r in result["reviewers"]}

    def why(self, result: dict, name: str) -> str:
        return next(r["why"] for r in result["reviewers"] + result["skipped"] if r["name"] == name)

    def test_lua_only_change(self):
        result = self.select(self.repo(), ["Addon/Features/Thing.lua"])
        self.assertEqual(self.selected(result), {self.LUA, self.FLAVOR, self.LOCALE, self.COMMIT, self.LOGIC})
        self.assertEqual(self.why(result, self.LUA), "Addon/**/*.lua")
        self.assertEqual(self.why(result, self.COMMIT), "always")
        self.assertEqual({r["surface"] for r in result["reviewers"]}, {"merge-base"})

    def test_every_addon_entry_expands(self):
        result = self.select(self.repo(), ["Addon_Mod/Mod.lua"])
        self.assertEqual(self.why(result, self.FLAVOR), "Addon_Mod/**/*.lua")

    def test_spec_only_change(self):
        result = self.select(self.repo(), ["Addon_spec/Core_spec.lua"])
        self.assertEqual(self.selected(result), {self.LUA, self.COMMIT, self.LOGIC})
        self.assertEqual(self.why(result, self.LUA), "Addon_spec/**")

    def test_locale_only_change(self):
        result = self.select(self.repo(), ["Addon/locale/deDE.lua"])
        self.assertEqual(self.selected(result), {self.LUA, self.FLAVOR, self.LOCALE, self.COMMIT, self.LOGIC})
        result = self.select(self.repo(), ["Addon/locale/locales.xml"])
        self.assertEqual(self.selected(result), {self.LUA, self.LOCALE, self.COMMIT})
        self.assertEqual(self.why(result, self.LOCALE), "Addon/locale/**")

    def test_docs_only_change(self):
        result = self.select(self.repo(), ["README.md", "docs/usage.md"])
        self.assertEqual(self.selected(result), {self.COMMIT})
        self.assertIn("<AddonDir>/**/*.lua", self.why(result, self.LUA))
        for path in ("CLAUDE.md", "docs/agent/conventions.md", ".claude/skills/x/SKILL.md",
                     "plugins/p/agents/a.md", "plugins/p/ROSTER.md"):  # fmt: skip
            result = self.select(self.repo(), [path])
            self.assertEqual(self.selected(result), {self.COMMIT, self.PROSE}, path)

    def test_workflow_change(self):
        for path in (".github/workflows/ci.yml", ".github/actions/setup/action.yml", "scripts/deploy.sh", "Makefile",
                     "sub/.github/workflows/ci.yml", "sub/.github/actions/x/action.yml", "run.bash", "makefile",
                     "GNUmakefile", "Makefile.inc", "sub/Makefile"):  # fmt: skip
            result = self.select(self.repo(), [path])
            self.assertEqual(self.selected(result), {self.COMMIT, self.SECURITY}, path)
        self.assertEqual(self.why(self.select(self.repo(), [".github/workflows/ci.yml"]), self.SECURITY), "**/.github/workflows/**")

    def test_python_change_selects_the_python_reviewer(self):
        for path in ("scripts/x.py", "x.py", "sub/dir/x.py", "scripts/X.PY", "scripts/x.Py"):
            result = self.select(self.repo(), [path])
            self.assertIn(self.PYTHON, self.selected(result), path)
        for path in ("scripts/x.py", "sub/dir/x.py"):
            self.assertLessEqual({self.PYTHON, self.LOGIC}, self.selected(self.select(self.repo(), [path])), path)
        self.assertEqual(self.why(self.select(self.repo(), ["sub/dir/x.py"]), self.PYTHON), "**/*.[pP][yY]")

    def test_other_changes_skip_the_python_reviewer(self):
        for path in (".github/workflows/ci.yml", "Addon/Features/Thing.lua", "README.md", "x.pyc", "x.pyi", "py", "x.py/readme.md"):
            result = self.select(self.repo(), [path])
            self.assertNotIn(self.PYTHON, self.selected(result), path)

    def test_ordinary_changes_skip_the_security_reviewer(self):
        for path in ("Addon/Features/Thing.lua", "scripts/x.py", "README.md", ".github/CODEOWNERS",
                     ".github/workflows-extra/ci.yml", "workflows/ci.yml", "A.SH"):  # fmt: skip
            result = self.select(self.repo(), [path])
            self.assertNotIn(self.SECURITY, self.selected(result), path)

    def test_single_flavor_repo(self):
        # Two interface numbers of one flavor are still one flavor.
        result = self.select(self.repo("110207, 120001"), ["Addon/Core.lua"])
        self.assertEqual(self.selected(result), {self.LUA, self.LOCALE, self.COMMIT, self.LOGIC})
        self.assertEqual(
            self.why(result, self.FLAVOR), "condition flavors>=2 failed: the profile lists 1"
        )

    def test_repo_without_addon_or_locale(self):
        root = make_temp_repo({"README.md": "\n"})
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        result = self.select(root, ["scripts/x.py"])
        self.assertEqual(self.selected(result), {self.COMMIT, self.LOGIC, self.PYTHON})
        self.assertEqual(self.why(result, self.LOCALE), "condition has.i18n failed")

    def test_go_change(self):
        root = make_temp_repo({"go.mod": "module example.com/m\n"})
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for path in ("main.go", "internal/build/build_test.go"):
            result = self.select(root, [path])
            self.assertEqual(self.selected(result), {self.COMMIT, self.LOGIC}, path)
            self.assertEqual(self.why(result, self.LOGIC), "**/*.go")

    def test_always_runs_on_an_empty_list(self):
        self.assertEqual(self.selected(self.select(self.repo(), [])), {self.COMMIT})

    def test_incremental_range(self):
        root = self.repo()
        listing = Path(tempfile.mkdtemp(prefix="wow-dev-test-"))
        self.addCleanup(shutil.rmtree, listing, ignore_errors=True)
        (listing / "inc.txt").write_text("README.md\n", encoding="utf-8")
        result = self.select(
            root, ["Addon/Core.lua", "README.md"], "--incremental-from", str(listing / "inc.txt")
        )
        self.assertEqual(
            {r["name"]: r["surface"] for r in result["reviewers"]},
            {self.FLAVOR: "merge-base", self.COMMIT: "incremental"},
        )
        self.assertIn("incremental range", self.why(result, self.LUA))

    def test_unreadable_list_is_a_usage_error(self):
        cp = run_script("review.py", "select", "--files-from", "absent.txt", cwd=self.repo())
        self.assertEqual(cp.returncode, 2, cp.stderr)


class FakeGitHub:
    """A stateful ``_gh.RUNNER``: one PR's comments and labels, in memory."""

    def __init__(self, *comments: dict):
        self.comments = {c["id"]: dict(c) for c in comments}
        self.repo_labels: set[str] = set()
        self.pr_labels: list[str] = []
        self.writes: list[tuple[str, int]] = []
        self.fail: set[tuple[str, int]] = set()
        # Ids the listing still shows although they are already deleted.
        self.stale: list[dict] = []
        self.next_id = 100

    def raw(self, c: dict) -> dict:
        return {
            "id": c["id"],
            "user": {"login": c["login"]},
            "body": c["body"],
            "html_url": c["url"],
            "created_at": c["createdAt"],
            "updated_at": c["updatedAt"],
        }

    def __call__(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
        code, out, err = 0, "{}", ""
        if argv[:3] == ["gh", "api", "user"]:
            out = "me\n"
        elif argv[:3] == ["gh", "api", "--paginate"]:
            listed = [*self.comments.values(), *self.stale]
            out = json.dumps([self.raw(c) for c in listed])
        elif argv[:3] == ["gh", "api", "-X"]:
            method, tail = argv[3], argv[4].rsplit("/", 1)[1]
            cid = self.next_id if method == "POST" else int(tail)
            body = ""
            if method != "DELETE":
                body = Path(argv[6].removeprefix("body=@")).read_text(encoding="utf-8")
            if (method, cid) in self.fail:
                code, err = 1, "gh: Server Error (HTTP 500)"
            elif method != "POST" and cid not in self.comments:
                code, err = 1, "gh: Not Found (HTTP 404)"
            else:
                self.writes.append((method, cid))
                if method == "DELETE":
                    del self.comments[cid]
                    out = ""
                else:
                    if method == "POST":
                        self.comments[cid] = comment(0, "me", "") | {
                            "id": cid,
                            "url": f"u{cid}",
                            "createdAt": f"2026-02-01T00:00:00.{cid}Z",
                        }
                        self.next_id += 1
                    self.comments[cid]["body"] = body
                    out = json.dumps(self.raw(self.comments[cid]))
        elif argv[:2] == ["gh", "api"] and "/labels/" in argv[2]:
            if not self.repo_labels:
                code, err = 1, "gh: Not Found (HTTP 404)"
        elif argv[:3] == ["gh", "label", "create"]:
            self.repo_labels.add(argv[3])
        elif argv[:3] == ["gh", "pr", "edit"]:
            if argv[4] == "--add-label":
                self.pr_labels = sorted({*self.pr_labels, argv[5]})
            else:
                self.pr_labels.remove(argv[5])
        elif argv[:3] == ["gh", "pr", "view"]:
            out = json.dumps(
                {
                    "number": 7,
                    "title": "t",
                    "isDraft": True,
                    "headRefOid": SHA_A,
                    "headRefName": "f",
                    "baseRefName": "main",
                    "url": "u",
                    "labels": [{"name": n} for n in self.pr_labels],
                }
            )
        else:
            raise AssertionError(f"unexpected gh call: {argv}")
        return subprocess.CompletedProcess(argv, code, out, err)


class PostingTestCase(unittest.TestCase):
    def github(self, *comments: dict) -> FakeGitHub:
        fake = FakeGitHub(*comments)
        patcher = mock.patch.object(_gh, "RUNNER", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory(prefix="wow-dev-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        return fake

    def main(self, *argv: str) -> tuple[int, dict | None, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = review.main([*argv, "--json"])
            except SystemExit as exc:
                code = exc.code
        text = out.getvalue()
        return code, json.loads(text) if text else None, err.getvalue()

    def start(self, sha: str = SHA_A) -> dict:
        code, result, err = self.main("start", "--pr", "7", "--sha", sha)
        self.assertEqual(code, 0, err)
        return result

    def finish(self, body: str, expect: int = 0) -> dict | None:
        path = self.tmp / "report.md"
        path.write_text(body, encoding="utf-8")
        code, result, err = self.main("finish", "--pr", "7", "--body", str(path))
        self.assertEqual(code, expect, err)
        return result

    def live_ids(self, fake: FakeGitHub) -> list[int]:
        return [
            c["id"] for c in fake.comments.values() if c["login"] == "me" and review.live_report(c)
        ]


class StartTests(PostingTestCase):
    def test_posts_a_placeholder_and_the_label(self):
        fake = self.github()
        self.assertEqual(
            self.start(),
            {
                "commentId": 100,
                "commentUrl": "u100",
                "label": "wow-dev:reviewing",
                "labelCreated": True,
                "resumed": False,
            },
        )
        self.assertEqual(
            fake.comments[100]["body"],
            f"<!-- wow-dev:review-pr:in-progress sha={SHA_A} -->\n"
            "wow-dev review in progress for aaaaaaa…\n",
        )
        self.assertEqual(fake.pr_labels, ["wow-dev:reviewing"])

    def test_twice_resumes_the_same_placeholder(self):
        fake = self.github()
        self.start()
        again = self.start(SHA_B)
        self.assertEqual(
            (again["commentId"], again["resumed"], again["labelCreated"]), (100, True, False)
        )
        self.assertEqual(list(fake.comments), [100])
        self.assertIn(f"sha={SHA_B}", fake.comments[100]["body"])

    def test_placeholder_deleted_after_listing_is_posted_anew(self):
        fake = self.github()
        fake.stale = [comment(5, "me", f"<!-- wow-dev:review-pr:in-progress sha={SHA_A} -->")]
        result = self.start()
        self.assertEqual((result["commentId"], result["resumed"]), (100, False))

    def test_foreign_placeholder_is_not_resumed(self):
        foreign = comment(1, "other", f"<!-- wow-dev:review-pr:in-progress sha={SHA_A} -->")
        fake = self.github(foreign)
        self.assertFalse(self.start()["resumed"])
        self.assertEqual(fake.comments[1], foreign)


class FinishTests(PostingTestCase):
    def test_placeholder_becomes_the_report_and_supersedes_the_last(self):
        old = report(SHA_A, "Changes needed")
        fake = self.github(comment(1, "me", old))
        self.start(SHA_B)
        new = report(SHA_B)
        self.assertEqual(
            self.finish(new),
            {
                "reportUrl": "u100",
                "commentId": 100,
                "reposted": False,
                "superseded": [{"id": 1, "url": "u1"}],
                "orphanedPlaceholders": [],
                "labelRemoved": True,
                "verify": {"ownLiveReports": [100], "exactlyOne": True},
            },
        )
        self.assertEqual(fake.comments[100]["body"], new)
        self.assertEqual(fake.pr_labels, [])
        self.assertEqual(
            fake.comments[1]["body"],
            "<!-- wow-dev:review-pr:superseded -->\n"
            "*Earlier verdict: Changes needed*\n\n"
            "<details><summary>Superseded by u100 (reviewed aaaaaaa)</summary>\n\n"
            f"{old.strip()}\n\n</details>\n",
        )

    def test_three_runs_leave_one_live_report_without_nesting(self):
        for bodies in ([report(SHA_A)] * 3, [report(SHA_A), report(SHA_B), report("c" * 40)]):
            fake = self.github()
            self.start()
            results = [self.finish(body) for body in bodies]
            self.assertEqual(self.live_ids(fake), [results[-1]["commentId"]])
            for c in fake.comments.values():
                self.assertLessEqual(c["body"].count("<details>"), 1)
            self.assertEqual(len(fake.comments), len(set(bodies)))

    def test_new_round_with_the_same_words_uses_its_placeholder(self):
        fake = self.github(comment(1, "me", report(SHA_A)))
        self.start()
        self.assertEqual(self.finish(report(SHA_A))["commentId"], 100)
        self.assertEqual(self.live_ids(fake), [100])

    def test_rerun_after_a_failed_supersede_completes_it(self):
        fake = self.github(comment(1, "me", report(SHA_A)))
        self.start(SHA_B)
        fake.fail = {("PATCH", 1)}
        self.finish(report(SHA_B), expect=1)
        fake.fail = set()
        result = self.finish(report(SHA_B))
        self.assertEqual((result["commentId"], result["reposted"]), (100, False))
        self.assertEqual(self.live_ids(fake), [100])
        self.assertEqual(fake.pr_labels, [])

    def test_rerun_after_a_failed_orphan_delete_keeps_the_report(self):
        marker = f"<!-- wow-dev:review-pr:in-progress sha={SHA_A} -->"
        fake = self.github(comment(1, "me", marker), comment(2, "me", marker))
        fake.fail = {("DELETE", 1)}
        self.finish(report(SHA_A), expect=1)
        fake.fail = set()
        fake.writes.clear()
        result = self.finish(report(SHA_A))
        self.assertEqual((result["commentId"], result["reposted"]), (2, False))
        self.assertEqual((result["superseded"], result["orphanedPlaceholders"]), ([], [1]))
        self.assertEqual(fake.writes, [("DELETE", 1)])
        self.assertEqual(self.live_ids(fake), [2])

    def test_restored_stub_is_not_wrapped_twice(self):
        stub = review.superseded_body(
            report(SHA_A), {"verdict": "clean", "reviewedSha": SHA_A}, "uOld"
        )
        restored = stub.replace("review-pr:superseded -->", "review-pr -->", 1)
        fake = self.github(comment(1, "me", restored.replace("\n", "\r\n")))
        self.finish(report(SHA_B))
        body = fake.comments[1]["body"]
        self.assertEqual((body.count("<details>"), body.count("</details>")), (1, 1))
        self.assertIn("Superseded by u100", body)
        self.assertNotIn("uOld", body)
        self.assertIn("### Mechanical", body)

    def test_a_reports_own_collapsed_section_is_kept(self):
        section = "<details><summary>Refuted</summary>\n\nx\n\n</details>"
        fake = self.github(comment(1, "me", report(SHA_A) + section + "\n"))
        self.finish(report(SHA_B))
        self.assertIn(section, fake.comments[1]["body"])

    def test_long_report_is_truncated_to_fit_when_superseded(self):
        long = report(SHA_A) + "x" * (65536 - len(report(SHA_A)))
        fake = self.github(comment(1, "me", long))
        self.finish(report(SHA_B))
        self.assertEqual(len(fake.comments[1]["body"]), 65536)
        self.assertTrue(fake.comments[1]["body"].endswith("_(truncated)_\n\n</details>\n"))

    def test_deleted_placeholder_makes_finish_repost(self):
        fake = self.github()
        self.start()
        del fake.comments[100]
        result = self.finish(report(SHA_A))
        self.assertEqual((result["commentId"], result["reposted"]), (101, True))
        self.assertEqual(self.live_ids(fake), [101])

    def test_placeholder_deleted_after_listing_makes_finish_repost(self):
        fake = self.github()
        fake.stale = [comment(5, "me", f"<!-- wow-dev:review-pr:in-progress sha={SHA_A} -->")]
        path = self.tmp / "report.md"
        path.write_text(report(SHA_A), encoding="utf-8")
        _, result, _ = self.main("finish", "--pr", "7", "--body", str(path))
        self.assertEqual((result["commentId"], result["reposted"]), (100, True))

    def test_other_own_placeholders_are_deleted(self):
        marker = f"<!-- wow-dev:review-pr:in-progress sha={SHA_A} -->"
        fake = self.github(comment(1, "me", marker), comment(2, "me", marker))
        result = self.finish(report(SHA_A))
        self.assertEqual((result["commentId"], result["orphanedPlaceholders"]), (2, [1]))
        self.assertEqual(list(fake.comments), [2])
        self.assertFalse(result["labelRemoved"])

    def test_foreign_comments_are_never_touched(self):
        foreign = [
            comment(1, "other", report(SHA_A)),
            comment(2, "other", f"<!-- wow-dev:review-pr:in-progress sha={SHA_A} -->"),
        ]
        fake = self.github(*foreign)
        self.start()
        result = self.finish(report(SHA_B))
        self.finish(report(SHA_A))
        self.main("abort", "--pr", "7")
        self.assertEqual([fake.comments[1], fake.comments[2]], foreign)
        self.assertEqual({cid for _, cid in fake.writes} & {1, 2}, set())
        self.assertEqual(result["superseded"], [])

    def test_a_second_live_report_exits_1(self):
        fake = self.github()
        fake.stale = [comment(5, "me", report(SHA_A))]

        def update(cid, body, repo=None):
            return comment(cid, "me", body)

        with mock.patch.object(_gh, "update_comment", side_effect=update):
            result = self.finish(report(SHA_B), expect=1)
        self.assertEqual(result["verify"], {"ownLiveReports": [5, 100], "exactlyOne": False})

    def test_refuses_a_body_without_sentinel_or_digest(self):
        fake = self.github()
        good = report(SHA_A)
        for body in (
            "",
            "intro\n" + good,
            good.replace("review-pr -->", "review-pr:superseded -->", 1),
            good.replace("wow-dev:reviewed", "wow-dev:other"),
            good.replace(f"sha={SHA_A} mode", "sha=abc mode"),
            good + "x" * 65536,
        ):
            self.finish(body, expect=2)
        code, _, err = self.main("finish", "--pr", "7", "--body", str(self.tmp / "missing"))
        self.assertEqual(code, 2, err)
        self.assertEqual(fake.writes, [])

    def test_relative_body_path_is_read_from_the_callers_directory(self):
        self.github()
        (self.tmp / "report.md").write_text(report(SHA_A), encoding="utf-8")
        root = make_temp_repo({"a": "a\n"})
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        with contextlib.chdir(self.tmp):
            code, _, err = self.main(
                "finish", "--pr", "7", "--body", "report.md", "--root", str(root)
            )
        self.assertEqual(code, 0, err)


class AbortTests(PostingTestCase):
    def test_leaves_no_placeholder_and_no_label(self):
        fake = self.github(comment(1, "me", report(SHA_A)))
        self.start(SHA_B)
        code, result, err = self.main("abort", "--pr", "7")
        self.assertEqual(code, 0, err)
        self.assertEqual(result, {"deleted": [100], "labelRemoved": True})
        self.assertEqual(list(fake.comments), [1])
        self.assertEqual(fake.pr_labels, [])

    def test_with_nothing_to_abort(self):
        fake = self.github()
        _, result, _ = self.main("abort", "--pr", "7")
        self.assertEqual(result, {"deleted": [], "labelRemoved": False})
        self.assertEqual(fake.writes, [])


class WorkCleanupTests(unittest.TestCase):
    """Every directory these tests delete is made inside their own temp directory."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="review-test-")).resolve()
        self.addCleanup(self._remove_tmp)
        patch = mock.patch.object(tempfile, "tempdir", str(self.tmp))
        patch.start()
        self.addCleanup(patch.stop)

    def _remove_tmp(self):
        for dirpath, dirnames, _ in os.walk(self.tmp):
            for name in dirnames:
                sub = Path(dirpath, name)
                if not sub.is_symlink():
                    sub.chmod(0o700)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def work(self) -> Path:
        return Path(review.make_work()["work"])

    def refused(self, path):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            review.cleanup(Path(path))

    def test_removes_its_directory_with_read_only_files(self):
        work = self.work()
        mod = Path(review.make_home(work)["home"]) / "go" / "pkg" / "mod" / "x@v1"
        mod.mkdir(parents=True)
        (mod / "f.go").write_text("package x")
        (mod / "f.go").chmod(0o444)
        mod.chmod(0o555)
        mod.parent.chmod(0o555)
        review.cleanup(work)
        self.assertFalse(work.exists())

    def test_removes_a_directory_with_no_permissions(self):
        work = self.work()
        locked = work / "locked"
        (locked / "inner").mkdir(parents=True)
        (locked / "inner" / "f").write_text("x")
        locked.chmod(0)
        review.cleanup(work)
        self.assertFalse(work.exists())

    def test_symlinks_inside_are_removed_and_never_followed(self):
        outside = self.tmp / "outside"
        (outside / "sub").mkdir(parents=True)
        (outside / "sub" / "keep").write_text("x")
        outside.chmod(0o500)
        (outside / "sub").chmod(0o500)
        work = self.work()
        (work / "dir-link").symlink_to(outside)
        (work / "file-link").symlink_to(outside / "sub" / "keep")
        (work / "dangling").symlink_to(self.tmp / "nowhere")
        review.cleanup(work)
        self.assertFalse(work.exists())
        self.assertEqual((outside.stat().st_mode & 0o777, (outside / "sub").stat().st_mode & 0o777), (0o500, 0o500))
        self.assertTrue((outside / "sub" / "keep").exists())

    def test_an_unreadable_work_leaves_its_parent_alone(self):
        work = self.work()
        self.tmp.chmod(0o500)
        self.addCleanup(self.tmp.chmod, 0o700)
        work.chmod(0)
        # Either it is removed or it fails, but the parent keeps its mode.
        try:
            review.cleanup(work)
        except (OSError, SystemExit):
            pass
        self.assertEqual(self.tmp.stat().st_mode & 0o777, 0o500)

    def test_a_round_interrupted_midway_can_be_cleaned_again(self):
        work = self.work()
        home = Path(review.make_home(work)["home"])
        (home / "a").mkdir()
        (home / "a" / "f").write_text("x")
        real = os.unlink
        with mock.patch.object(os, "unlink", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            review.cleanup(work)
        self.assertTrue(work.exists())
        review.cleanup(work)
        self.assertFalse(work.exists())
        self.assertIs(os.unlink, real)

    def test_a_temp_directory_reached_through_a_symlink(self):
        real = self.tmp / "real"
        real.mkdir()
        (self.tmp / "via-link").symlink_to(real)
        with mock.patch.object(tempfile, "tempdir", str(self.tmp / "via-link")):
            work = self.work()
            home = Path(review.make_home(work)["home"])
            self.assertTrue(home.is_dir())
            review.cleanup(work)
            self.assertFalse(work.exists())
            link = self.tmp / "via-link" / "wow-dev-review-link"
            link.symlink_to(real)
            self.refused(link)

    def test_refuses_what_it_did_not_create(self):
        plain = self.tmp / "wow-dev-review-plain"
        plain.mkdir()
        (plain / "keep").write_text("x")
        unmarked = self.tmp / "other"
        unmarked.mkdir()
        (unmarked / review.WORK_MARKER).touch()
        nested = self.work() / "wow-dev-review-nested"
        nested.mkdir()
        (nested / review.WORK_MARKER).touch()
        for path in (plain, unmarked, nested, self.tmp, Path.home(), self.tmp / "missing"):
            with self.subTest(path=str(path)):
                self.refused(path)
        self.assertTrue((plain / "keep").exists() and unmarked.exists() and nested.exists())

    def test_refuses_links_to_its_directory_and_marker(self):
        work = self.work()
        link = self.tmp / "wow-dev-review-link"
        link.symlink_to(work)
        self.refused(link)
        forged = self.tmp / "wow-dev-review-forged"
        forged.mkdir()
        (forged / review.WORK_MARKER).symlink_to(work / review.WORK_MARKER)
        self.refused(forged)
        self.assertTrue((work / review.WORK_MARKER).exists())

    def test_refuses_the_working_directory_and_the_repository(self):
        work = self.work()
        with contextlib.chdir(work):
            self.refused(work)
        self.assertTrue(work.exists())

    def test_an_alias_through_a_symlinked_temp_directory_meets_the_same_guards(self):
        real = self.tmp / "real"
        real.mkdir()
        alias = self.tmp / "alias"
        alias.symlink_to(real)
        with mock.patch.object(tempfile, "tempdir", str(real)):
            work = self.work()
        via = alias / work.name
        for label, env_home, cwd in (("home", work, None), ("cwd", None, work), ("inside", None, work / "sub")):
            with self.subTest(guard=label):
                (work / "sub").mkdir(exist_ok=True)
                with mock.patch.dict(os.environ, {"HOME": str(env_home or self.tmp)}), contextlib.chdir(cwd or self.tmp):
                    for path in (work, via):
                        self.refused(path)
        self.assertTrue(work.exists())
        with mock.patch.object(tempfile, "tempdir", str(real)):
            review.cleanup(via)
        self.assertFalse(work.exists())

    def test_home_is_made_only_inside_its_own_directory(self):
        work = self.work()
        home = Path(review.make_home(work)["home"])
        self.assertEqual(home.parent, work)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            review.make_home(self.tmp)


class InPlaceBranchTests(RepoTestCase):
    """``checkout`` in place records the branch; ``cleanup`` returns to it."""

    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="review-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patch = mock.patch.object(tempfile, "tempdir", str(self.tmp))
        patch.start()
        self.addCleanup(patch.stop)

    def checked_out(self) -> Path:
        work = Path(review.make_work()["work"])
        detach = lambda n: git(self.root, "checkout", "--quiet", "--detach", "main")  # noqa: E731
        with contextlib.chdir(self.root), mock.patch.object(review, "intake", return_value={"isFork": False}), \
                mock.patch.object(review._gh, "checkout_pr", side_effect=detach):  # fmt: skip
            review.checkout(self.root, 7, work)
        self.assertEqual(git(self.root, "branch", "--show-current").strip(), "")
        return work

    def clean_up(self, work: Path) -> dict:
        with contextlib.chdir(self.root):
            return review.cleanup(work)

    def test_a_clean_tree_returns_to_its_starting_branch(self):
        work = self.checked_out()
        result = self.clean_up(work)
        self.assertEqual(git(self.root, "branch", "--show-current").strip(), "feature")
        self.assertEqual(result["branchRestored"], "feature")
        self.assertFalse(work.exists())

    def test_a_second_checkout_keeps_the_first_starting_branch(self):
        work = self.checked_out()
        git(self.root, "switch", "--quiet", "-c", "pr-head")
        with contextlib.chdir(self.root), mock.patch.object(review, "intake", return_value={"isFork": False}), \
                mock.patch.object(review._gh, "checkout_pr"):  # fmt: skip
            review.checkout(self.root, 7, work)
        self.assertEqual(self.clean_up(work)["branchRestored"], "feature")

    def test_a_dirty_tree_is_left_alone_and_reported(self):
        work = self.checked_out()
        (self.root / "base.txt").write_text("edited\n")
        result = self.clean_up(work)
        self.assertEqual(git(self.root, "branch", "--show-current").strip(), "")
        self.assertEqual(result["branchNotRestored"], "feature")
        self.assertEqual((self.root / "base.txt").read_text(), "edited\n")
        self.assertFalse(work.exists())

    def test_a_work_dir_with_no_checkout_changes_no_branch(self):
        work = Path(review.make_work()["work"])
        self.assertEqual(self.clean_up(work), {"removed": str(work)})
        self.assertEqual(git(self.root, "branch", "--show-current").strip(), "feature")


class NoBareMktempTests(unittest.TestCase):
    def test_probe_homes_always_come_from_review_py(self):
        plugin = Path(__file__).resolve().parents[2]
        for rel in (
            "skills/review-pr/fanout.workflow.js",
            "agents/code-correctness-reviewer.md",
            "agents/claim-evidence-reviewer.md",
            "skills/flavor-verify/SKILL.md",
            "skills/review-pr/SKILL.md",
        ):
            with self.subTest(rel=rel):
                self.assertNotIn("mktemp -d", (plugin / rel).read_text(encoding="utf-8"))


def check(name: str, conclusion: str | None = "success", run_id: int = 1, app: str = "ci") -> dict:
    status = "completed" if conclusion else "in_progress"
    row = {"name": name, "status": status, "conclusion": conclusion}
    return row | {"id": run_id, "app": {"slug": app}}


class VerdictGitHub(FakeGitHub):
    """Adds commit statuses, check runs, draft state and a movable head."""

    def __init__(self, *comments: dict):
        super().__init__(*comments)
        self.draft = True
        self.state = "OPEN"
        self.mergeable = "MERGEABLE"
        # Labels that appear after the first `gh pr view`.
        self.late_labels: list[str] = []
        # One entry per `gh pr view`; the last repeats.
        self.heads = [SHA_A]
        self.status_rows: dict[str, dict] = {}
        self.check_rows = [check("test")]
        self.targets: set[str] = set()
        self.ready: list[list[str]] = []
        self.labels_made: dict[str, str] = {}
        self.label_edits = 0

    def status(self, context: str, state: str, description: str = ""):
        self.status_rows[context] = {
            "context": context,
            "state": state,
            "description": description,
        }

    def __call__(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
        out = ""
        path = argv[3] if len(argv) > 3 else ""
        if argv[:3] == ["gh", "api", "--paginate"] and path.endswith(f"{SHA_A}/status"):
            out = json.dumps({"statuses": list(self.status_rows.values())})
        elif argv[:3] == ["gh", "api", "--paginate"] and path.endswith(f"{SHA_A}/check-runs"):
            out = json.dumps({"check_runs": self.check_rows})
        elif argv[:3] == ["gh", "api", "--paginate"] and "/actions/runs?" in path:
            out = json.dumps({"workflow_runs": []})
        elif argv[:4] == ["gh", "api", "-X", "POST"] and f"/statuses/{SHA_A}" in argv[4]:
            fields = dict(a.split("=", 1) for a in argv[6::2])
            self.targets.add(fields.pop("target_url"))
            self.status(**fields)
        elif argv[:3] == ["gh", "pr", "ready"]:
            self.ready.append(argv)
        elif argv[:3] == ["gh", "pr", "edit"]:
            self.label_edits += 1
            names = set(argv[5].split(","))
            if argv[4] == "--add-label":
                self.pr_labels = sorted({*self.pr_labels, *names})
            else:
                self.pr_labels = sorted(set(self.pr_labels) - names)
        elif argv[:3] == ["gh", "pr", "view"]:
            head = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
            labels = list(self.pr_labels)
            self.pr_labels += self.late_labels
            self.late_labels = []
            out = json.dumps(
                {
                    "number": 7,
                    "title": "t",
                    "state": self.state,
                    "mergeable": self.mergeable,
                    "isDraft": self.draft,
                    "headRefOid": head,
                    "headRefName": "f",
                    "baseRefName": "main",
                    "url": "u",
                    "labels": [{"name": n} for n in labels],
                }
            )
        else:
            if argv[:3] == ["gh", "label", "create"]:
                self.labels_made[argv[3]] = argv[5]
            return super().__call__(argv, cwd)
        return subprocess.CompletedProcess(argv, 0, out, "")


def plan(*required: str) -> dict:
    scenarios = [
        {
            "id": "S1",
            "title": "t",
            "kind": "eyeball",
            "flavors": list(required),
            "question": "does it look right?",
            "reason": "visual",
            "steps": ["open the window"],
        }
    ]
    proposal = {
        "scenarios": scenarios if required else [],
        "flavors": [{"name": n, "required": True} for n in required],
    }
    return verify.build_plan({"verify": None}, "o/r", 7, SHA_A, proposal)


def finding(severity: str) -> dict:
    return {"file": "a.lua", "line": 1, "severity": severity}


class VerdictTestCase(PostingTestCase):
    def github(self, *comments: dict) -> VerdictGitHub:
        super().github()
        fake = VerdictGitHub(*comments)
        patcher = mock.patch.object(_gh, "RUNNER", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def write(self, name: str, obj: object) -> str:
        path = self.tmp / name
        path.write_text(json.dumps(obj), encoding="utf-8")
        return str(path)

    def verdict(self, findings: object, plan_: object, expect: int = 0) -> dict | None:
        code, result, err = self.main(
            "verdict",
            "--findings", self.write("f.json", findings),
            "--plan", self.write("p.json", plan_),
        )  # fmt: skip
        self.assertEqual(code, expect, err)
        return result


class VerdictTests(VerdictTestCase):
    def setUp(self):
        self.fake = self.github()

    def states(self, result: dict) -> dict:
        return {s["context"]: (s["state"], s["description"]) for s in result["statuses"]}

    def test_must_means_changes(self):
        result = self.verdict({"findings": [finding("must")]}, plan())
        self.assertEqual(result["verdict"], "changes")
        self.assertEqual(result["labels"]["add"], ["review:changes"])
        self.assertIn("review:clean", result["labels"]["remove"])
        self.assertEqual(
            self.states(result)["wow-dev/review"], ("failure", "1 must, 0 should findings")
        )

    def test_should_means_changes_and_keeps_verify_needed(self):
        result = self.verdict([finding("should")], plan("retail"))
        self.assertEqual(result["verdict"], "changes")
        self.assertEqual(result["labels"]["add"], ["review:changes", "verify:needed"])

    def test_info_only_is_clean(self):
        result = self.verdict([finding("info")], plan())
        self.assertEqual(result["verdict"], "clean")
        self.assertEqual(
            result["labels"],
            {
                "add": ["review:clean"],
                "remove": ["review:changes", "verify:passed", "verify:failed", "verify:needed"],
            },
        )
        self.assertEqual(
            self.states(result),
            {
                "wow-dev/review": ("success", "no must or should findings"),
                "wow-dev/in-game": ("success", "no in-game check needed"),
            },
        )

    def test_required_flavor_needs_in_game(self):
        result = self.verdict([], plan("retail", "classic_era"))
        self.assertEqual(result["verdict"], "clean-needs-ingame")
        self.assertEqual(result["labels"]["add"], ["review:clean", "verify:needed"])
        self.assertEqual(
            self.states(result)["wow-dev/in-game"],
            ("pending", "in-game check needed: retail, classic_era"),
        )

    def test_carries_the_plans_commit_and_pr(self):
        result = self.verdict([], plan())
        self.assertEqual((result["sha"], result["pr"]), (SHA_A, 7))

    def test_a_reviewer_that_did_not_run_is_never_clean(self):
        for why in ("agent returned nothing", "not registered in fanout.workflow.js"):
            skipped = [{"name": "lua-convention-reviewer", "why": why}]
            result = self.verdict({"findings": [], "reviewersSkipped": skipped}, plan())
            self.assertEqual(result["verdict"], "incomplete")
            self.assertEqual(result["labels"]["add"], [])
            self.assertIn("review:clean", result["labels"]["remove"])
            self.assertEqual(result["statuses"][0]["state"], "error")
            result = self.verdict(
                {"findings": [finding("must")], "reviewersSkipped": skipped}, plan()
            )
            self.assertEqual(result["verdict"], "changes")

    def test_a_false_claim_is_never_clean(self):
        result = self.verdict({"findings": [], "claims": [{"verdict": "false"}]}, plan())
        self.assertEqual(result["verdict"], "changes")
        result = self.verdict({"findings": [], "claims": [{"verdict": "unproven"}]}, plan())
        self.assertEqual(result["verdict"], "clean")

    def test_only_a_claim_the_body_alone_makes_does_not_block(self):
        body_only = {"verdict": "false", "statedIn": ["body"], "behaviour": False}
        result = self.verdict({"findings": [], "claims": [body_only]}, plan())
        self.assertEqual(result["verdict"], "clean")
        for change in (
            {"statedIn": ["commit"]},
            {"statedIn": ["title"]},
            {"statedIn": ["body", "repo"]},
            {"statedIn": []},
            {"statedIn": None},
            {"behaviour": True},
            {"behaviour": None},
        ):
            with self.subTest(change):
                result = self.verdict({"findings": [], "claims": [body_only | change]}, plan())
                self.assertEqual(result["verdict"], "changes")

    def test_a_commit_message_a_later_commit_superseded_does_not_block(self):
        stale = {"verdict": "false", "statedIn": ["commit"], "behaviour": False, "superseded": True}
        for stated in (["commit"], ["body", "commit"]):
            with self.subTest(stated):
                result = self.verdict({"findings": [], "claims": [stale | {"statedIn": stated}]}, plan())
                self.assertEqual(result["verdict"], "clean")
        for change in (
            {"superseded": False},
            {"superseded": None},
            {"statedIn": ["commit", "title"]},
            {"statedIn": ["commit", "repo"]},
            {"statedIn": ["title"]},
            {"statedIn": None},
            {"behaviour": True},
            {"behaviour": None},
        ):
            with self.subTest(change):
                result = self.verdict({"findings": [], "claims": [stale | change]}, plan())
                self.assertEqual(result["verdict"], "changes")

    def test_commit_messages_are_ignored_when_the_body_ships(self):
        claim = {"verdict": "false", "behaviour": False, "superseded": False}
        for stated, ships, severity in (
            (["body", "commit"], "pr-body", "info"),
            (["commit"], "pr-body", "info"),
            (["body", "commit"], None, "should"),
            (["body", "commit"], "commit-list", "should"),
            (["title", "commit"], "pr-body", "should"),
        ):
            with self.subTest(stated=stated, ships=ships):
                self.assertEqual(review.claim_severity(claim | {"statedIn": stated}, ships), severity)

    def test_a_reviewer_with_nothing_to_review_did_run(self):
        skipped = [{"name": "localization-reviewer", "why": "no strings changed"}]
        result = self.verdict({"findings": [], "reviewersSkipped": skipped}, plan())
        self.assertEqual(result["verdict"], "clean")

    def test_unreadable_input_is_a_usage_error(self):
        for findings, plan_ in (
            ({"findings": [], "reviewersSkipped": ["x"]}, plan()),
            ({}, plan()),
            ([{"severity": "blocker"}], plan()),
            ([], {"flavors": []}),
        ):
            with self.subTest(findings=findings, plan=plan_):
                self.verdict(findings, plan_, expect=2)

    def test_runs_as_a_script(self):
        root = make_temp_repo({"a": "a\n"})
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cp = run_script(
            "review.py", "verdict", "--json",
            "--findings", self.write("f.json", []),
            "--plan", self.write("p.json", plan()),
            cwd=root,
        )  # fmt: skip
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(json_out(cp)["verdict"], "clean")


class ActTests(VerdictTestCase):
    def act(self, result: dict, expect: int = 0) -> dict | None:
        code, out, err = self.main(
            "act", "--pr", "7", "--sha", SHA_A, "--verdict", self.write("v.json", result)
        )
        self.assertEqual(code, expect, err)
        return out

    def test_applies_statuses_and_labels_and_can_run_again(self):
        fake = self.github(comment(1, "me", report(SHA_A, "Clean — needs in-game check")))
        fake.pr_labels = ["review:changes", "verify:passed", "x"]
        out = self.act(review.verdict([], plan("retail")))
        self.assertEqual(fake.pr_labels, ["review:clean", "verify:needed", "x"])
        self.assertEqual(fake.labels_made, {"review:clean": "0e8a16", "verify:needed": "fbca04"})
        self.assertEqual(fake.targets, {"u1"})
        self.assertEqual(
            {c: s["state"] for c, s in fake.status_rows.items()},
            {"wow-dev/review": "success", "wow-dev/in-game": "pending"},
        )
        self.assertFalse(out["inGameKept"])
        edits = fake.label_edits
        again = self.act(review.verdict([], plan("retail")))
        self.assertEqual(again["labels"], {"added": [], "removed": []})
        self.assertEqual(fake.label_edits, edits)

    def test_an_incomplete_verdict_clears_the_review_labels(self):
        fake = self.github(comment(1, "me", report(SHA_A, "Incomplete")))
        fake.pr_labels = ["review:clean"]
        self.act(review.verdict([], plan(), ["lua-convention-reviewer"]))
        self.assertEqual(fake.pr_labels, [])
        self.assertEqual(fake.status_rows["wow-dev/review"]["state"], "error")
        code, out, _ = self.main("ready-check", "--pr", "7")
        self.assertIn("review-not-clean", out["blockers"])

    def test_a_recorded_in_game_result_is_kept(self):
        for state in ("success", "failure"):
            with self.subTest(state=state):
                fake = self.github(comment(1, "me", report(SHA_A, "Clean — needs in-game check")))
                fake.status("wow-dev/in-game", state, "retail checked")
                fake.pr_labels = ["verify:passed"]
                out = self.act(review.verdict([], plan("retail")))
                self.assertTrue(out["inGameKept"])
                self.assertEqual(fake.status_rows["wow-dev/in-game"]["state"], state)
                label = "verify:passed" if state == "success" else "verify:failed"
                self.assertEqual(fake.pr_labels, ["review:clean", label])

    def test_an_earlier_reviews_no_check_status_is_replaced(self):
        fake = self.github(comment(1, "me", report(SHA_A, "Clean — needs in-game check")))
        fake.status("wow-dev/in-game", "success", "no in-game check needed")
        self.act(review.verdict([], plan("retail")))
        self.assertEqual(fake.status_rows["wow-dev/in-game"]["state"], "pending")

    def needs(self) -> VerdictGitHub:
        return self.github(comment(1, "me", report(SHA_A, "Clean — needs in-game check")))

    def test_a_kept_result_sets_the_matching_label(self):
        for state, label in (("failure", "verify:failed"), ("success", "verify:passed")):
            with self.subTest(state=state):
                fake = self.needs()
                fake.status("wow-dev/in-game", state, "retail checked")
                fake.pr_labels = ["verify:needed", "verify:passed" if state == "failure" else "verify:failed"]
                self.act(review.verdict([], plan("retail")))
                self.assertEqual(fake.pr_labels, ["review:clean", label])

    def test_a_pending_status_a_review_did_not_write_is_kept(self):
        fake = self.github(comment(1, "me", report(SHA_A)))
        fake.status("wow-dev/in-game", "pending", "retail 1 of 2 checked")
        self.assertTrue(self.act(review.verdict([], plan()))["inGameKept"])
        self.assertEqual(fake.status_rows["wow-dev/in-game"]["state"], "pending")
        self.assertEqual(fake.pr_labels, ["review:clean", "verify:needed"])

    def test_refuses_a_verdict_for_another_commit_or_pr(self):
        for change in ({"sha": SHA_B}, {"pr": 8}):
            fake = self.github(comment(1, "me", report(SHA_A)))
            self.act(review.verdict([], plan()) | change, expect=2)
            self.assertEqual((fake.status_rows, fake.pr_labels), ({}, []))

    def test_refuses_a_verdict_the_report_does_not_state(self):
        for stated, findings in (("Changes needed", []), ("Clean", [finding("must")])):
            fake = self.github(comment(1, "me", report(SHA_A, stated)))
            self.act(review.verdict(findings, plan()), expect=1)
            self.assertEqual((fake.status_rows, fake.pr_labels), ({}, []))

    def test_refuses_labels_that_contradict_the_statuses(self):
        fake = self.github(comment(1, "me", report(SHA_A)))
        good = review.verdict([], plan())
        for labels in (
            {"add": ["review:changes", "review:clean", "verify:passed"], "remove": []},
            {"add": ["review:changes"], "remove": good["labels"]["remove"]},
        ):
            self.act(good | {"labels": labels}, expect=2)
        self.act(good | {"verdict": "changes"}, expect=2)
        self.assertEqual((fake.status_rows, fake.pr_labels), ({}, []))

    def test_a_moved_head_keeps_the_prs_labels(self):
        fake = self.github(comment(1, "me", report(SHA_A)))
        fake.heads = [SHA_B]
        fake.pr_labels = ["verify:passed"]
        out = self.act(review.verdict([], plan()))
        self.assertTrue(out["headMoved"])
        self.assertEqual(fake.pr_labels, ["verify:passed"])
        self.assertEqual(fake.status_rows["wow-dev/review"]["state"], "success")

    def test_needs_an_own_report_at_the_sha(self):
        for comments in ([], [comment(1, "me", report(SHA_B))], [comment(1, "other", report(SHA_A))]):
            fake = self.github(*comments)
            self.act(review.verdict([], plan()), expect=1)
            self.assertEqual((fake.status_rows, fake.pr_labels), ({}, []))

    def test_refuses_a_file_verdict_did_not_write(self):
        fake = self.github(comment(1, "me", report(SHA_A)))
        good = review.verdict([], plan())
        for bad in (
            {},
            [],
            good | {"labels": {"add": ["release:major"], "remove": []}},
            good | {"statuses": good["statuses"][:1]},
            good | {"statuses": [good["statuses"][0] | {"context": "test"}, good["statuses"][1]]},
        ):
            self.act(bad, expect=2)
        self.assertEqual((fake.status_rows, fake.pr_labels), ({}, []))


class ReadyCheckTests(VerdictTestCase):
    def ready(self, fake: VerdictGitHub, *args: str, expect: int = 0) -> dict:
        code, out, err = self.main("ready-check", "--pr", "7", *args)
        self.assertEqual(code, expect, err)
        return out

    def clean(self, verdict: str = "Clean") -> VerdictGitHub:
        fake = self.github(comment(1, "me", report(SHA_A, verdict)))
        fake.status("wow-dev/review", "success")
        return fake

    def assert_blocked(self, fake: VerdictGitHub, *blockers: str):
        result = self.ready(fake)
        self.assertEqual((result["ready"], result["blockers"]), (False, list(blockers)))

    def test_ready_without_apply_writes_nothing(self):
        fake = self.clean("Clean — needs in-game check")
        fake.status("wow-dev/in-game", "pending")
        self.assertEqual(self.ready(fake), {"ready": True, "blockers": [], "headSha": SHA_A})
        self.assertEqual((fake.ready, fake.writes), ([], []))

    def test_not_draft(self):
        fake = self.clean()
        fake.draft = False
        self.assert_blocked(fake, "not-draft")

    def test_head_moved(self):
        result = self.ready(self.clean(), "--expect", SHA_B)
        self.assertEqual(result["blockers"], ["head-moved"])

    def test_no_report_at_head(self):
        for comments in ([], [comment(1, "me", report(SHA_B))], [comment(1, "other", report(SHA_A))]):
            self.assert_blocked(self.github(*comments), "no-report-at-head")

    def test_review_not_clean(self):
        self.assert_blocked(self.clean("Changes needed"), "review-not-clean")
        fake = self.clean()
        fake.status("wow-dev/review", "failure")
        self.assert_blocked(fake, "review-not-clean")
        fake = self.clean()
        fake.pr_labels = ["review:changes"]
        self.assert_blocked(fake, "review-not-clean")

    def test_checks_red(self):
        fake = self.clean()
        fake.check_rows = [check("t", "failure")]
        self.assert_blocked(fake, "checks-red")
        fake = self.clean()
        fake.status("ci/other", "error")
        self.assert_blocked(fake, "checks-red")

    def test_checks_pending(self):
        fake = self.clean()
        fake.check_rows = [check("t", None)]
        self.assert_blocked(fake, "checks-pending")
        fake = self.clean()
        fake.status("ci/other", "pending")
        self.assert_blocked(fake, "checks-pending")

    def test_no_checks_yet_is_pending(self):
        fake = self.clean()
        fake.check_rows = []
        fake.status("wow-dev/review", "success")
        self.assert_blocked(fake, "checks-pending")

    def test_merge_label_mismatch(self):
        for labels in (["release:minor"], ["release:minor", "release:patch", "squash-valid"]):
            fake = self.clean()
            fake.pr_labels = labels
            self.assert_blocked(fake, "merge-label-mismatch")
        for labels in (["release:minor", "squash-valid"], ["release:none", "rebase-valid"]):
            fake = self.clean()
            fake.pr_labels = labels
            self.assertTrue(self.ready(fake)["ready"], labels)

    def test_apply_marks_ready_through_gh_pr_ready(self):
        fake = self.clean()
        result = self.ready(fake, "--apply", "--expect", SHA_A)
        self.assertTrue(result["marked"])
        self.assertEqual(fake.ready, [["gh", "pr", "ready", "7"]])

    def test_apply_refuses_a_moved_head(self):
        fake = self.clean()
        result = self.ready(fake, "--apply", "--expect", SHA_B, expect=1)
        self.assertEqual((result["marked"], result["blockers"]), (False, ["head-moved"]))
        self.assertEqual(fake.ready, [])

    def test_apply_refuses_a_head_that_moves_during_the_check(self):
        fake = self.clean()
        fake.heads = [SHA_A, SHA_B]
        result = self.ready(fake, "--apply", "--expect", SHA_A, expect=1)
        self.assertEqual(
            (result["ready"], result["marked"], result["blockers"]),
            (False, False, ["head-moved"]),
        )
        self.assertEqual(result["headSha"], SHA_B)
        self.assertEqual(fake.ready, [])

    def test_a_review_in_progress_blocks(self):
        fake = self.clean()
        fake.pr_labels = ["wow-dev:reviewing"]
        self.assert_blocked(fake, "review-in-progress")
        marker = f"<!-- wow-dev:review-pr:in-progress sha={SHA_A} -->"
        fake = self.clean()
        fake.comments[2] = comment(2, "me", marker)
        self.assert_blocked(fake, "review-in-progress")
        fake = self.clean()
        fake.comments[2] = comment(2, "other", marker)
        self.assertTrue(self.ready(fake)["ready"])

    def test_a_review_that_starts_during_the_check_blocks_apply(self):
        fake = self.clean()
        fake.late_labels = ["wow-dev:reviewing"]
        result = self.ready(fake, "--apply", "--expect", SHA_A, expect=1)
        self.assertEqual(result["blockers"], ["review-in-progress"])
        self.assertEqual(fake.ready, [])

    def test_a_missing_review_status_is_not_clean(self):
        fake = self.clean()
        del fake.status_rows["wow-dev/review"]
        self.assert_blocked(fake, "review-not-clean")

    def test_release_checks_that_applied_no_labels_block(self):
        name = "release-checks / Validate Commits & Label Release Impact"
        fake = self.clean()
        fake.check_rows = [check(name)]
        self.assert_blocked(fake, "merge-label-mismatch")
        fake = self.clean()
        fake.check_rows = [check(name)]
        fake.pr_labels = ["squash-valid"]
        self.assertTrue(self.ready(fake)["ready"])

    def test_closed_pr(self):
        for state in ("CLOSED", "MERGED"):
            fake = self.clean()
            fake.state = state
            self.assert_blocked(fake, "not-open")

    def test_not_mergeable(self):
        for mergeable in ("CONFLICTING", "UNKNOWN"):
            fake = self.clean()
            fake.mergeable = mergeable
            self.assert_blocked(fake, "not-mergeable")

    def test_only_the_newest_run_per_app_and_name_counts(self):
        fake = self.clean()
        fake.check_rows = [check("guard", run_id=2), check("guard", "failure", run_id=1)]
        self.assertTrue(self.ready(fake)["ready"])
        fake.check_rows = [check("guard", run_id=1), check("guard", "failure", run_id=2)]
        self.assert_blocked(fake, "checks-red")
        fake.check_rows = [check("guard", "failure", 1, "other"), check("guard", run_id=2)]
        self.assert_blocked(fake, "checks-red")

    def test_only_skipped_checks_are_not_green(self):
        fake = self.clean()
        fake.check_rows = [check("a", "skipped"), check("b", "skipped")]
        self.assert_blocked(fake, "checks-pending")

    def test_apply_refuses_any_blocker(self):
        fake = self.clean("Changes needed")
        self.assertFalse(self.ready(fake, "--apply", "--expect", SHA_A, expect=1)["marked"])
        self.assertEqual(fake.ready, [])

    def test_apply_needs_expect(self):
        fake = self.clean()
        code, _, err = self.main("ready-check", "--pr", "7", "--apply")
        self.assertEqual(code, 2, err)
        self.assertEqual(fake.ready, [])


if __name__ == "__main__":
    unittest.main()
