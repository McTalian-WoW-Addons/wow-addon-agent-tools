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


def section4(skill):
    m = re.search(r"^## 4\. .*?(?=^## |\Z)", skill, re.M | re.S)
    return m.group(0) if m else ""


def flat(text):
    return re.sub(r"\s+", " ", text)


def bullets(section):
    return [re.sub(r"\s*\n\s+", " ", b).strip()
            for b in re.findall(r"^[-*] .*(?:\n[ ]+\S.*)*", section, re.M)]


def skill_rule(skill):
    sec = section4(skill)
    if not sec:
        return None
    out = {"always": None, "lua": None, "lua_drop": False, "limits": None,
           "placeholder": False, "ask": False, "optout": []}
    for b in bullets(sec):
        b = b[2:]
        if b.startswith("Always: "):
            out["always"] = names(b)
        elif b.startswith("Only with Lua source: "):
            head, _, tail = b.partition(";")
            out["lua"] = names(head)
            tl = tail.lower()
            out["lua_drop"] = bool(re.search(r"\b(delete|remove)\b", tl)) and not re.search(r"\bkeep\b", tl)
        m = re.search(r"≤(\d+) chars.*≤(\d+) B", b)
        if m:
            out["limits"] = (m.group(1), m.group(2))
        if "heading" in b and "`- Nothing recorded yet.`" in b:
            out["placeholder"] = True
        if re.search(r"\bask\b", b, re.I) and "Consumer contract" in b:
            out["ask"] = True
        if re.search(r"\b(skip|omit|drop|exclude|ignore)(s|ped|ted|d|ed)?\b|\b(leave|leaves|left) out\b", b, re.I) and re.search(r"\bempty\b", b, re.I):
            out["optout"].append(b)
    out["written"] = bool(re.search(r"Every onboarded repo gets `docs/agent/conventions\.md`", flat(sec)))
    out["skipstep"] = bool(re.search(r"skip (this step|a heading)", sec, re.I))
    return out


def contract_rule(contract):
    row = next((l for l in contract.splitlines() if l.startswith("| `docs/agent/conventions.md`")), "")
    cells = [c.strip() for c in row.split("|")]
    req = cells[2] if len(cells) > 2 else ""
    m = re.search(r"Always (.+?); only with Lua source (.+?);", row)
    lim = (re.search(r"each ≤(\d+) chars", row), re.search(r"≤(\d+) B", row))
    limits = (lim[0].group(1), lim[1].group(1)) if all(lim) else None
    return req, (names(m.group(1)) if m else None), (names(m.group(2)) if m else None), limits


def problems(contract, skill, tmpl):
    """Every way the skill, template and contract disagree on the rule."""
    out = []
    s = skill_rule(skill)
    if s is None:
        return ["step 4 (## 4. heading) not found in the skill"]
    req, c_always, c_lua, c_limits = contract_rule(contract)
    if s["always"] != {"Structure", "Testing", "Packaging"}:
        out.append("skill always-headings")
    if s["lua"] != {"WoW API", "Strings"}:
        out.append("skill Lua-only headings")
    if (c_always, c_lua) != (s["always"], s["lua"]):
        out.append("contract headings differ from skill")
    if not s["lua_drop"]:
        out.append("skill must delete Lua-only headings without Lua source")
    if s["limits"] is None or s["limits"] != c_limits:
        out.append("size limits differ between skill and contract")
    if not s["placeholder"]:
        out.append("step 4 lacks the empty-heading placeholder")
    if s["optout"] or s["skipstep"]:
        out.append("step 4 lets empty headings or the step be skipped")
    if not s["ask"]:
        out.append("step 4 lacks the ask-about-a-contract step")
    if not s["written"] or "every onboarded repo" not in req.lower():
        out.append("conventions.md not always written")
    heads = set(re.findall(r"^## (.+)$", tmpl, re.M))
    if s["always"] and s["lua"] and heads != s["always"] | s["lua"]:
        out.append("template headings differ from the rule")
    if "<!--" in tmpl:
        out.append("template comments")
    return out


class OnboardConventions(unittest.TestCase):
    def test_rule_agrees(self):
        self.assertEqual(problems(*read()), [])

    def test_drift_is_caught(self):
        contract, skill, tmpl = read()
        ph = "- A heading with no sourced bullet gets the single line `- Nothing recorded yet.`"
        cases = {
            "keep both": (contract, skill.replace("delete both headings otherwise", "keep both otherwise")),
            "skip empty": (contract, skill.replace(ph, "- Skip empty headings.\n" + ph)),
            "limit in skill only": (contract, skill.replace("≤4096 B", "≤8192 B")),
            "limit in contract only": (contract.replace("each ≤160 chars", "each ≤200 chars"), skill),
            "no ask": (contract, re.sub(r"^- Ask the owner.*\n(?:[ ]+\S.*\n?)*", "", skill, flags=re.M)),
            "omitted empty": (contract, skill.replace(ph, "- Empty headings are omitted.\n" + ph)),
            "skipped empty": (contract, skill.replace(ph, "- Empty headings may be skipped.\n" + ph)),
            "placeholder moved": (contract, skill.replace(ph, "") + "\nNothing recorded yet.\n"),
        }
        for name, (c, s) in cases.items():
            with self.subTest(name):
                self.assertTrue((c, s) != (contract, skill), "mutation did not apply")
                self.assertTrue(problems(c, s, tmpl), "drift not caught")

    def test_harmless_rewording_passes(self):
        contract, skill, tmpl = read()
        wrapped = skill.replace("Every onboarded repo gets `docs/agent/conventions.md`;",
                                "Every onboarded repo gets\n`docs/agent/conventions.md`;")
        stars = re.sub(r"^- ", "* ", section4(skill), flags=re.M)
        for name, s in {"rewrapped": wrapped, "star bullets": skill.replace(section4(skill), stars)}.items():
            with self.subTest(name):
                self.assertNotEqual(s, skill, "mutation did not apply")
                self.assertEqual(problems(contract, s, tmpl), [])

    def test_missing_step_4_fails_once(self):
        contract, skill, tmpl = read()
        for name, s in {"renumbered": skill.replace("## 4. Conventions", "## 4 Conventions"),
                        "removed": skill.replace(section4(skill), "")}.items():
            with self.subTest(name):
                self.assertNotEqual(s, skill, "mutation did not apply")
                found = problems(contract, s, tmpl)
                self.assertEqual(len(found), 1)
                self.assertIn("step 4", found[0])
                self.assertIn("not found", found[0])

    def test_claude_template_points_to_conventions(self):
        tmpl = (SKILL / "templates/CLAUDE.md.tmpl").read_text()
        self.assertIn("docs/agent/conventions.md", tmpl)


if __name__ == "__main__":
    unittest.main()
