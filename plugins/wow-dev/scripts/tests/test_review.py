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
        "mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY",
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


if __name__ == "__main__":
    unittest.main()
