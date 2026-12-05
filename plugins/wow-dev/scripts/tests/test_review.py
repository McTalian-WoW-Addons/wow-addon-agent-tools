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
        self.assertFalse(result["trunk"])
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
            {"id": 2, "url": "u2", "reviewedSha": SHA_A, "verdict": "clean-needs-ingame"},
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
        self.assertEqual(result["priorContext"], {"login": "me", "findings": []})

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
                ]
            },
        )

    def test_report_without_findings(self):
        result = self.prior(comment(1, "me", report(SHA_A, findings="None.")))
        self.assertEqual(result["priorContext"], {"login": "me", "findings": []})
        self.assertEqual(result["ownLastReport"]["verdict"], "clean")


class PrCommandTests(unittest.TestCase):
    PR = {
        "number": 7, "title": "t", "body": "b", "author": "me", "isDraft": True,
        "headSha": SHA_A, "headRef": "f", "baseRef": "main", "url": "u",
        "labels": ["x"], "files": [{"path": "a", "status": "added"}],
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
            ["number", "title", "body", "author", "me", "ownPr", "isDraft", "headRef",
             "headSha", "baseRef", "url", "files", "labels"],
        )  # fmt: skip
        self.assertTrue(result["ownPr"])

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
            sorted(names), sorted([self.LUA, self.FLAVOR, self.LOCALE, self.COMMIT, self.PROSE])
        )
        return result

    def selected(self, result: dict) -> set[str]:
        return {r["name"] for r in result["reviewers"]}

    def why(self, result: dict, name: str) -> str:
        return next(r["why"] for r in result["reviewers"] + result["skipped"] if r["name"] == name)

    def test_lua_only_change(self):
        result = self.select(self.repo(), ["Addon/Features/Thing.lua"])
        self.assertEqual(self.selected(result), {self.LUA, self.FLAVOR, self.LOCALE, self.COMMIT})
        self.assertEqual(self.why(result, self.LUA), "Addon/**/*.lua")
        self.assertEqual(self.why(result, self.COMMIT), "always")
        self.assertEqual({r["surface"] for r in result["reviewers"]}, {"merge-base"})

    def test_every_addon_entry_expands(self):
        result = self.select(self.repo(), ["Addon_Mod/Mod.lua"])
        self.assertEqual(self.why(result, self.FLAVOR), "Addon_Mod/**/*.lua")

    def test_spec_only_change(self):
        result = self.select(self.repo(), ["Addon_spec/Core_spec.lua"])
        self.assertEqual(self.selected(result), {self.LUA, self.COMMIT})
        self.assertEqual(self.why(result, self.LUA), "Addon_spec/**")

    def test_locale_only_change(self):
        result = self.select(self.repo(), ["Addon/locale/deDE.lua"])
        self.assertEqual(self.selected(result), {self.LUA, self.FLAVOR, self.LOCALE, self.COMMIT})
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
        result = self.select(self.repo(), [".github/workflows/ci.yml"])
        self.assertEqual(self.selected(result), {self.COMMIT})

    def test_single_flavor_repo(self):
        # Two interface numbers of one flavor are still one flavor.
        result = self.select(self.repo("110207, 120001"), ["Addon/Core.lua"])
        self.assertEqual(self.selected(result), {self.LUA, self.LOCALE, self.COMMIT})
        self.assertEqual(
            self.why(result, self.FLAVOR), "condition flavors>=2 failed: the profile lists 1"
        )

    def test_repo_without_addon_or_locale(self):
        root = make_temp_repo({"README.md": "\n"})
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        result = self.select(root, ["scripts/x.py"])
        self.assertEqual(self.selected(result), {self.COMMIT})
        self.assertEqual(self.why(result, self.LOCALE), "condition has.i18n failed")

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


if __name__ == "__main__":
    unittest.main()
