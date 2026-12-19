"""The onboard-repo skill, its template and docs/contract.md state one conventions rule."""
import os
import re
import unittest
from pathlib import Path

ROOT = Path(os.environ.get("ONBOARD_TEST_ROOT") or Path(__file__).resolve().parents[4])
SKILL = ROOT / "plugins/wow-dev/skills/onboard-repo"


def names(text):
    return set(re.findall(r"`([^`]+)`", text))


def read():
    return ((ROOT / "docs/contract.md").read_text(),
            (SKILL / "SKILL.md").read_text(),
            (SKILL / "templates/conventions.md.tmpl").read_text())


def skill_rule(skill):
    always = re.search(r"^- Always: (.+)\.$", skill, re.M)
    lua = re.search(r"^- Only with Lua source: (.+?);", skill, re.M)
    return names(always.group(1)) if always else None, names(lua.group(1)) if lua else None


def contract_rule(contract):
    row = next((l for l in contract.splitlines() if l.startswith("| `docs/agent/conventions.md`")), "")
    cells = [c.strip() for c in row.split("|")]
    req = cells[2] if len(cells) > 2 else ""
    m = re.search(r"Always (.+?); only with Lua source (.+?);", row)
    return req, (names(m.group(1)) if m else None), (names(m.group(2)) if m else None)


class OnboardConventions(unittest.TestCase):
    def test_rule_agrees(self):
        contract, skill, tmpl = read()
        s_always, s_lua = skill_rule(skill)
        req, c_always, c_lua = contract_rule(contract)
        self.assertEqual(s_always, {"Structure", "Testing", "Packaging"})
        self.assertEqual(s_lua, {"WoW API", "Strings"})
        self.assertEqual((c_always, c_lua), (s_always, s_lua))
        self.assertIn("every onboarded repo", req.lower())
        heads = set(re.findall(r"^## (.+)$", tmpl, re.M))
        self.assertEqual(heads, s_always | s_lua)

    def test_no_skip_rule_or_template_comments(self):
        contract, skill, tmpl = read()
        self.assertNotRegex(skill.lower(), r"skip (this step|a heading)")
        self.assertNotIn("<!--", tmpl)
        self.assertIn("Nothing recorded yet.", skill)

    def test_claude_template_points_to_conventions(self):
        tmpl = (SKILL / "templates/CLAUDE.md.tmpl").read_text()
        self.assertIn("docs/agent/conventions.md", tmpl)


if __name__ == "__main__":
    unittest.main()
