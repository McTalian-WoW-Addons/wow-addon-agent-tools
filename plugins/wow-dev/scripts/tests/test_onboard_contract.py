"""The onboard-repo skill and docs/contract.md agree on the conventions file."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SKILL = ROOT / "plugins/wow-dev/skills/onboard-repo"
CONTRACT = (ROOT / "docs/contract.md").read_text()
SKILL_MD = (SKILL / "SKILL.md").read_text()
TEMPLATE = (SKILL / "templates/conventions.md.tmpl").read_text()


class OnboardConventions(unittest.TestCase):
    def test_universal_headings_in_template_and_contract(self):
        for h in ("Structure", "Testing", "Packaging"):
            self.assertIn(f"## {h}\n", TEMPLATE)
            self.assertIn(f"`{h}`", SKILL_MD)
            self.assertIn(f"`{h}`", CONTRACT)

    def test_lua_headings_in_template_and_contract(self):
        for h in ("WoW API", "Strings"):
            self.assertIn(f"## {h}\n", TEMPLATE)
            self.assertIn(f"`{h}`", CONTRACT)

    def test_file_is_not_skipped_for_non_lua(self):
        self.assertNotIn("Skip this step", SKILL_MD)
        self.assertNotIn("when repo has Lua source |", CONTRACT)

    def test_claude_template_points_to_conventions(self):
        tmpl = (SKILL / "templates/CLAUDE.md.tmpl").read_text()
        self.assertIn("docs/agent/conventions.md", tmpl)


if __name__ == "__main__":
    unittest.main()
