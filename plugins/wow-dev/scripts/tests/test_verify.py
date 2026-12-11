"""Tests for verify.py: plan assembly, checks, rendering and extraction on a fake gh."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import FIXTURES, fixture_repo, json_out, run_script
from test_gh import FakeRunner, raw_comment, raw_pr
import _common as C
import _gh
import _markers
import verify

PLAN_FIXTURES = FIXTURES / "plan"
SHA = "0123456789abcdef0123456789abcdef01234567"
REPO = "McTalian-WoW-Addons/Addon"


def proposal() -> dict:
    return json.loads((PLAN_FIXTURES / "scenarios.json").read_text(encoding="utf-8"))


def repo_for(test: unittest.TestCase, name: str) -> Path:
    root = fixture_repo(name, commits=[{"message": "chore: init"}])
    test.addCleanup(shutil.rmtree, root, ignore_errors=True)
    return root


class PlanTestCase(unittest.TestCase):
    def setUp(self):
        self.profile = C.load_profile(repo_for(self, "verify"))
        self.known = [f["name"] for f in self.profile["flavors"]]

    def build(self, source: object = None, profile: dict | None = None) -> dict:
        source = proposal() if source is None else source
        return verify.build_plan(profile or self.profile, REPO, 123, SHA, source)

    def errors(self, plan: dict) -> list[str]:
        return verify.check_plan(plan, self.known)

    def assert_rejected(self, plan: dict, message: str):
        errors = self.errors(plan)
        self.assertTrue(any(message in e for e in errors), f"{message!r} not in {errors}")


class BuildTests(PlanTestCase):
    def test_good_plan(self):
        plan = self.build()
        self.assertEqual(self.errors(plan), [])
        self.assertEqual(plan["schema"], 1)
        self.assertEqual((plan["repo"], plan["pr"], plan["sha"]), (REPO, 123, SHA))
        self.assertEqual(
            plan["command"],
            {"base": "/addon verify", "full": "all", "list": "list", "noReload": "noreload",
             "endsWith": "reload-click"},
        )  # fmt: skip
        self.assertEqual(plan["suite"], "Verify")
        self.assertEqual(plan["alsoRead"], ["Smoke Test", "Integration Test"])
        for scenario in plan["scenarios"]:
            self.assertEqual(list(scenario), list(verify.SCENARIO_KEYS))
        self.assertEqual(plan["scenarios"][0]["suite"], "Verify")
        self.assertEqual(plan["scenarios"][1]["tags"], [])
        self.assertNotIn("reason", plan)

    def test_words_default_to_the_union_of_the_flavor_scripted_tags(self):
        words = {f["name"]: f["words"] for f in self.build()["flavors"]}
        self.assertEqual(words, {"classic_era": "items", "retail": "items"})

    def test_default_words_hold_only_scripted_tags(self):
        scenarios = [
            {**self.scripted("S1", ["items"]), "flavors": ["retail"]},
            {"id": "S2", "title": "Look", "kind": "eyeball", "flavors": ["retail"], "tags": ["icons"],
             "steps": ["Look"], "reason": "appearance"},
            {"id": "S3", "title": "Step", "kind": "proposed", "flavors": ["retail"], "tags": ["quest"],
             "suggestedStep": {"name": "n", "assertions": ["Quest: a"]}},
        ]  # fmt: skip
        self.assertEqual(self.retail_words(scenarios, None), "items")
        self.assertEqual(self.retail_words(scenarios, ""), "items")

    def test_given_words_are_kept(self):
        source = proposal()
        source["flavors"][0]["words"] = "all"
        self.assertEqual(self.build(source)["flavors"][0]["words"], "all")

    def test_an_untagged_scripted_scenario_defaults_words_to_full(self):
        source = proposal()
        source["scenarios"].append(
            {"id": "S4", "title": "Money row", "kind": "scripted", "flavors": ["retail"],
             "cases": ["Money: row shown"]}
        )  # fmt: skip
        words = {f["name"]: f["words"] for f in self.build(source)["flavors"]}
        self.assertEqual(words, {"classic_era": "items", "retail": "all"})
        source["flavors"][1]["words"] = "money"
        self.assertEqual(self.build(source)["flavors"][1]["words"], "money")

    def test_without_a_full_word_an_untagged_scripted_scenario_defaults_to_all(self):
        source = proposal()
        source["scenarios"][0]["tags"] = []
        profile = copy.deepcopy(self.profile)
        profile["verify"]["full"] = None
        self.assertEqual(self.build(source, profile)["flavors"][1]["words"], "all")

    def test_untagged_unscripted_scenarios_do_not_ask_for_full(self):
        source = proposal()
        source["scenarios"] = [source["scenarios"][1]]
        self.assertEqual(self.build(source)["flavors"][0]["words"], "")

    def retail_words(self, scenarios: list, words: object = None, full: str | None = "all") -> str:
        flavor = {"name": "retail", "required": True}
        if words is not None:
            flavor["words"] = words
        profile = copy.deepcopy(self.profile)
        profile["verify"]["full"] = full
        plan = self.build({"scenarios": scenarios, "flavors": [flavor]}, profile)
        self.assertEqual(self.errors(plan), [])
        return plan["flavors"][0]["words"]

    def test_null_empty_and_given_words(self):
        untagged = [self.scripted("S1", [])]
        tagged = [self.scripted("S1", ["items"])]
        for name, scenarios, expected in (("untagged", untagged, "all"), ("tagged", tagged, "items")):
            for words in (None, "", "  "):
                with self.subTest(case=name, words=words):
                    self.assertEqual(self.retail_words(scenarios, words), expected)
        self.assertEqual(self.retail_words(untagged, "all"), "all")
        self.assertEqual(self.retail_words(tagged, "items icons"), "items icons")

    def test_core_only_scenarios_default_to_core(self):
        scenarios = [self.scripted("S1", ["core"]), self.scripted("S2", ["core"])]
        for words in (None, ""):
            with self.subTest(words=words):
                self.assertEqual(self.retail_words(scenarios, words), "core")

    def test_mixed_tagged_and_untagged_scenarios_default_to_the_full_word(self):
        scenarios = [self.scripted("S1", ["items"]), self.scripted("S2", [])]
        self.assertEqual(self.retail_words(scenarios, ""), "all")
        self.assertEqual(self.retail_words(scenarios, None, full="everything"), "everything")

    def test_no_full_word_in_the_profile_falls_back_to_all(self):
        self.assertEqual(self.retail_words([self.scripted("S1", [])], "", full=None), "all")
        self.assertEqual(self.retail_words([self.scripted("S1", ["items"])], "", full=None), "items")

    def test_a_given_word_that_cannot_run_the_scenario_fails_the_plan(self):
        source = {"scenarios": [self.scripted("S1", [])], "flavors": [{"name": "retail", "required": True, "words": "items"}]}
        self.assertTrue(any("S1" in e for e in self.errors(self.build(source))))

    def scripted(self, ident: str, tags: list) -> dict:
        return {"id": ident, "title": ident, "kind": "scripted", "flavors": ["retail"], "tags": tags,
                "cases": [f"Area: {ident}"]}  # fmt: skip

    def test_a_bare_array_lists_its_flavors_as_optional(self):
        plan = self.build(proposal()["scenarios"])
        self.assertEqual(self.errors(plan), [])
        self.assertEqual([f["required"] for f in plan["flavors"]], [False, False])
        self.assertEqual(plan["flavors"][1]["why"], "listed by S1, S3")

    def test_command_null_downgrades_scripted_to_manual(self):
        plan = self.build(profile={**self.profile, "verify": None})
        self.assertEqual(self.errors(plan), [])
        self.assertIsNone(plan["command"])
        self.assertIsNone(plan["suite"])
        self.assertEqual(plan["alsoRead"], [])
        first = plan["scenarios"][0]
        self.assertEqual(first["kind"], "manual")
        self.assertIsNone(first["cases"])
        self.assertIsNone(first["suite"])
        self.assertEqual(first["steps"][0], "Check by hand: Items: upgrade arrow shown")
        self.assertEqual(first["reason"], verify.NO_COMMAND_REASON)
        self.assertEqual([s["kind"] for s in plan["scenarios"]], ["manual", "proposed", "eyeball"])
        self.assertEqual({f["words"] for f in plan["flavors"]}, {""})

    def test_steps_the_proposer_numbered_are_numbered_once(self):
        scenario = {"id": "S1", "title": "Look", "kind": "eyeball", "flavors": ["retail"], "tags": [],
                    "steps": ["1. Exit the game", "2) Open it", "Look at 3 icons"], "reason": "appearance"}  # fmt: skip
        text = verify.render_plan(self.build({"scenarios": [scenario]}))
        self.assertIn("1. Exit the game<br>2. Open it<br>3. Look at 3 icons", text)
        self.assertNotIn("1. 1.", text)

    def test_empty_scenarios(self):
        plan = self.build({"scenarios": [], "flavors": [], "reason": "docs only"})
        self.assertEqual(self.errors(plan), [])
        self.assertEqual((plan["scenarios"], plan["flavors"], plan["reason"]), ([], [], "docs only"))
        self.assertEqual(self.build([])["reason"], verify.NO_SCENARIO_REASON)

    def test_unusable_proposal_is_a_usage_error(self):
        for source in ({}, "x", {"scenarios": [], "flavors": "retail"}):
            with self.subTest(source=source), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    self.build(source)
                self.assertEqual(raised.exception.code, C.USAGE)

    def test_wrong_shapes_are_reported_not_raised(self):
        plan = self.build({"scenarios": ["x", {"id": "S1", "flavors": "retail", "tags": 3}], "flavors": [1]})
        self.assertTrue(self.errors(plan))
        for bad in (None, [], {"scenarios": 1, "flavors": 2, "command": 3, "pr": True}):
            with self.subTest(bad=bad):
                self.assertTrue(verify.check_plan(bad, self.known))


class CheckTests(PlanTestCase):
    def setUp(self):
        super().setUp()
        self.plan = self.build()

    def test_arrow_in_any_string(self):
        for mutate in (
            lambda p: p["scenarios"][0].update(title="a --> b"),
            lambda p: p["scenarios"][0]["cases"].append("Items: x -->"),
            lambda p: p["scenarios"][1]["suggestedStep"].update({"-->": 1}),
        ):
            plan = copy.deepcopy(self.plan)
            mutate(plan)
            self.assert_rejected(plan, "contains '-->'")

    def test_flavor_not_in_the_profile(self):
        for mutate in (
            lambda p: p["flavors"][0].update(name="mop_classic"),
            lambda p: p["scenarios"][0]["flavors"].append("mop_classic"),
            lambda p: p["scenarios"][1]["suggestedStep"].update(flavors=["mop_classic"]),
        ):
            plan = copy.deepcopy(self.plan)
            mutate(plan)
            self.assert_rejected(plan, "flavor not in the profile: mop_classic")

    def test_cases_on_a_non_scripted_scenario(self):
        self.plan["scenarios"][2]["cases"] = ["Icons: aligned"]
        self.assert_rejected(self.plan, "S3: only a scripted scenario may have cases")

    def test_proposed_without_suggested_step(self):
        self.plan["scenarios"][1]["suggestedStep"] = None
        self.assert_rejected(self.plan, "S2: proposed needs suggestedStep")

    def test_eyeball_without_reason(self):
        self.plan["scenarios"][2]["reason"] = None
        self.assert_rejected(self.plan, "S3: eyeball needs a reason")

    def test_duplicate_ids(self):
        self.plan["scenarios"][1]["id"] = "S1"
        self.assert_rejected(self.plan, "duplicate scenario id: S1")

    def test_scripted_without_cases_cannot_pass_vacuously(self):
        self.plan["scenarios"][0]["cases"] = []
        self.assert_rejected(self.plan, "S1: scripted needs a non-empty cases list")

    def test_scripted_without_a_suite(self):
        self.plan["scenarios"][0]["suite"] = None
        self.assert_rejected(self.plan, "S1: scripted needs a suite")

    def test_eyeball_and_manual_need_steps_and_a_reason(self):
        for kind in ("eyeball", "manual"):
            for key, message in (("steps", "needs steps"), ("reason", "needs a reason")):
                with self.subTest(kind=kind, key=key):
                    plan = copy.deepcopy(self.plan)
                    plan["scenarios"][2].update({"kind": kind, key: None})
                    self.assert_rejected(plan, f"S3: {kind} {message}")

    def test_suggested_step_needs_a_name_and_assertions(self):
        for key in ("name", "assertions"):
            with self.subTest(key=key):
                plan = copy.deepcopy(self.plan)
                del plan["scenarios"][1]["suggestedStep"][key]
                self.assert_rejected(plan, "S2: suggestedStep needs a name and assertions")

    def test_duplicate_flavor_row(self):
        self.plan["flavors"].append(dict(self.plan["flavors"][0]))
        self.assert_rejected(self.plan, "duplicate flavor: classic_era")

    def test_scripted_without_a_command(self):
        self.plan["command"] = None
        self.assert_rejected(self.plan, "S1: scripted needs a verify command")

    def test_scenario_flavor_without_a_flavors_entry(self):
        del self.plan["flavors"][1]
        self.assert_rejected(self.plan, "S1.flavors: no flavors entry for retail")

    def test_required_flavor_without_scenarios(self):
        self.plan["scenarios"] = []
        self.assert_rejected(self.plan, "a plan without scenarios cannot require a flavor")

    def covered(self, words: str, tags: list, required: bool = True, full: str | None = "all") -> list[str]:
        plan = {
            **self.plan,
            "command": {**self.plan["command"], "full": full},
            "flavors": [{"name": "retail", "required": required, "why": "", "words": words}],
            "scenarios": [
                {"id": "S1", "title": "t", "kind": "scripted", "flavors": ["retail"], "tags": tags,
                 "suite": "Verify", "cases": ["Area: a"], "suggestedStep": None, "steps": None,
                 "reason": None, "source": None},
            ],
        }  # fmt: skip
        return self.errors(plan)

    def test_words_must_select_every_scripted_scenario_of_a_required_flavor(self):
        for words, tags in (("", []), ("items", []), ("items", ["icons"]), ("", ["items"]), ("noreload", ["items"])):
            with self.subTest(words=words, tags=tags):
                errors = self.covered(words, tags)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("S1", errors[0])
                self.assertIn("retail", errors[0])

    def test_words_that_select_the_scenario(self):
        for words, tags, full in (
            ("all", [], "all"), ("ALL noreload", [], None), ("everything", [], "everything"),
            ("items", ["Items"], "all"), ("icons items", ["items"], "all"),
            ("", ["core"], "all"), ("noreload", ["recent"], "all"), ("core", ["core"], None),
        ):  # fmt: skip
            with self.subTest(words=words, tags=tags):
                self.assertEqual(self.covered(words, tags, full=full), [])

    def test_words_are_not_checked_when_nothing_is_typed(self):
        self.assertEqual(self.covered("", [], required=False), [])
        self.plan["command"] = None
        self.plan["scenarios"] = []
        self.plan["flavors"] = [{"name": "retail", "required": False, "why": "", "words": ""}]
        self.assertEqual(self.errors(self.plan), [])

    def test_multi_line_words(self):
        self.plan["flavors"][0]["words"] = "items\n/quit"
        self.assert_rejected(self.plan, "flavors[0].words must be a one-line string")


class RenderTests(PlanTestCase):
    def test_snapshot(self):
        expected = (PLAN_FIXTURES / "section.md").read_text(encoding="utf-8")
        self.assertEqual(verify.render_plan(self.build()), expected)

    def test_embedded_plan_round_trips(self):
        plan = self.build()
        self.assertEqual(_markers.parse_json(verify.render_plan(plan), "verify-plan"), plan)

    def test_empty_scenarios(self):
        plan = self.build({"scenarios": [], "reason": "docs only"})
        text = verify.render_plan(plan)
        self.assertIn("No in-game check needed: docs only", text)
        self.assertNotIn("| Flavor |", text)
        self.assertEqual(_markers.parse_json(text, "verify-plan"), plan)

    def test_no_command_leaves_the_command_columns_blank(self):
        text = verify.render_plan(self.build(profile={**self.profile, "verify": None}))
        self.assertIn("| classic_era | yes | no C_Texture.GetAtlasInfo \\| atlas fallback changed | — | — | — |", text)

    def test_typed_reload(self):
        profile = copy.deepcopy(self.profile)
        profile["verify"]["endsWith"] = "reload-typed"
        self.assertIn("| type `/reload` |", verify.render_plan(self.build(profile=profile)))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = repo_for(self, "verify")
        self.tmp = Path(tempfile.mkdtemp(prefix="wow-dev-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write(self, obj: object) -> str:
        path = self.tmp / "in.json"
        path.write_text(json.dumps(obj), encoding="utf-8")
        return str(path)

    def main(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = verify.main([*argv, "--root", str(self.root)])
        return code, out.getvalue()

    def test_plan_then_check_then_render(self):
        url = f"https://github.com/{REPO}/pull/123"
        runner = FakeRunner({**raw_pr([]), "url": url})
        with mock.patch.object(_gh, "RUNNER", runner):
            code, out = self.main("plan", "--pr", "123", "--sha", SHA, "--scenarios", self.write(proposal()))
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertEqual(plan["repo"], REPO)
        path = self.write(plan)
        cp = run_script("verify.py", "plan-check", path, "--json", cwd=self.root)
        self.assertEqual((cp.returncode, json_out(cp)), (0, {"ok": True, "errors": []}))
        cp = run_script("verify.py", "render-plan", path, cwd=self.root)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertTrue(cp.stdout.startswith("### In-game verification — plan for 0123456\n"))

    def test_invalid_proposal_fails_plan(self):
        source = proposal()
        source["scenarios"][2]["reason"] = None
        runner = FakeRunner({**raw_pr([]), "url": f"https://github.com/{REPO}/pull/123"})
        with mock.patch.object(_gh, "RUNNER", runner):
            code, out = self.main("plan", "--pr", "123", "--sha", SHA, "--scenarios", self.write(source))
        self.assertEqual((code, out), (C.FAIL, ""))

    def test_plan_check_reports_errors(self):
        cp = run_script("verify.py", "plan-check", self.write({"schema": 2}), "--json", cwd=self.root)
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertFalse(json_out(cp)["ok"])
        self.assertIn("schema must be 1", json_out(cp)["errors"])

    def test_render_refuses_an_invalid_plan(self):
        cp = run_script("verify.py", "render-plan", self.write({"schema": 1}), cwd=self.root)
        self.assertEqual((cp.returncode, cp.stdout), (1, ""))

    def test_unreadable_file_and_bad_sha_are_usage_errors(self):
        for args in (
            ("plan-check", str(self.tmp / "missing.json")),
            ("plan", "--pr", "1", "--sha", "abc", "--scenarios", "x"),
        ):
            with self.subTest(args=args):
                self.assertEqual(run_script("verify.py", *args, cwd=self.root).returncode, 2)


class ExtractTests(PlanTestCase):
    def setUp(self):
        super().setUp()
        self.plan = self.build()

    def report(self, section: str | None = None, preamble: str = "") -> str:
        section = verify.render_plan(self.plan) if section is None else section
        return (
            "<!-- wow-dev:review-pr -->\n"
            "> **Clean — needs in-game check** · 0 ⛔ · 0 ⚠️\n"
            f"<!-- wow-dev:reviewed sha={SHA} mode=full since=- -->\n\n"
            f"### Findings\n{preamble}\n{section}\n### Notes\nnone\n"
        )

    def run_extract(self, *comments: dict, number: int = 123) -> tuple[dict | None, str]:
        with mock.patch.object(_gh, "RUNNER", FakeRunner("me\n", list(comments))):
            return verify.extract(number)

    def test_found(self):
        plan, why = self.run_extract(raw_comment(1, body=self.report().replace("\n", "\r\n")))
        self.assertEqual((plan, why), (self.plan, ""))

    def test_unicode_line_breaks_round_trip(self):
        for char in ("\u2028", "\u2029", "\x85"):
            with self.subTest(char=ascii(char)):
                source = proposal()
                source["scenarios"][0]["cases"] = [f"Items: a{char}b"]
                source["scenarios"][2]["title"] = f"Arrow{char}aligned"
                self.plan = self.build(source)
                self.assertEqual(self.errors(self.plan), [])
                plan, why = self.run_extract(raw_comment(1, body=self.report()))
                self.assertEqual((plan, why), (self.plan, ""))

    def test_absent(self):
        for comments in ([], [raw_comment(1, body="hello")], [raw_comment(1, body=self.report(""))]):
            with self.subTest(comments=comments):
                self.assertIsNone(self.run_extract(*comments)[0])

    def test_only_superseded_reports(self):
        body = self.report().replace("wow-dev:review-pr -->", "wow-dev:review-pr:superseded -->", 1)
        self.assertIsNone(self.run_extract(raw_comment(1, body=body))[0])

    def test_someone_elses_report_is_ignored(self):
        self.assertIsNone(self.run_extract(raw_comment(1, login="mallory", body=self.report()))[0])

    def test_newest_report_wins_and_never_falls_back(self):
        comments = (raw_comment(1, body=self.report()), raw_comment(2, body=self.report("")))
        self.assertIsNone(self.run_extract(*comments)[0])

    def test_a_marker_quoted_outside_the_section_is_ignored(self):
        fake = _markers.render_json("verify-plan", {**self.plan, "sha": "f" * 40})
        for preamble in (fake, f"```\n### In-game verification\n{fake}\n```"):
            with self.subTest(preamble=preamble):
                plan, why = self.run_extract(raw_comment(1, body=self.report(preamble=preamble)))
                self.assertEqual((plan, why), (self.plan, ""))

    def test_plan_for_another_pr_or_invalid(self):
        self.assertIn("for PR #123", self.run_extract(raw_comment(1, body=self.report()), number=9)[1])
        broken = "### In-game verification\n" + _markers.render_json("verify-plan", {"schema": 1})
        self.assertIn("invalid verification plan", self.run_extract(raw_comment(1, body=self.report(broken)))[1])

    def test_cli_exit_codes(self):
        root = str(repo_for(self, "verify"))
        for comments, expected in (([raw_comment(1, body=self.report())], 0), ([], 1)):
            out = io.StringIO()
            with mock.patch.object(_gh, "RUNNER", FakeRunner("me\n", comments)):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    code = verify.main(["extract", "--pr", "123", "--root", root, "--json"])
            self.assertEqual(code, expected)
            if expected == 0:
                self.assertEqual(json.loads(out.getvalue()), self.plan)


if __name__ == "__main__":
    unittest.main()
