"""Agent registration agreement: agent files, ROSTER.md, AGENT_ROSTER_NAMES, workflows.

Every check takes a plugin dir and returns a list of problem strings, so the
same code runs against the real plugin and against planted-failure fixtures.

Run: uv run --no-project python -m unittest \
    plugins/wow-dev/scripts/tests/test_roster.py -v
"""

from __future__ import annotations

import ast
import re
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
PLUGIN_DIR = SCRIPTS_DIR.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "roster"

sys.path.insert(0, str(SCRIPTS_DIR))

import doclint  # noqa: E402
import review  # noqa: E402

MENTION_RE = re.compile(r"`wow-dev:([A-Za-z0-9_-]+)`")
# A registration row: the name opens a bullet, a numbered item or a table row.
# Other mentions (a boundary-reviewer cell, prose) are references, not rows.
ROW_RE = re.compile(r"^(?:-|\d+\.|\|)\s*`wow-dev:([A-Za-z0-9_-]+)`", re.MULTILINE)
# Keys may be bare or quoted; values may use any of the three JS string quotes. A
# template literal with a placeholder resolves to no agent file, so it fails too.
AGENT_TYPE_RE = re.compile(r"""\bagentType['"]?\s*:\s*(['"`])wow-dev:(.*?)\1""")
MODEL_RE = re.compile(r"""\bmodel['"]?\s*:\s*(['"`])(.*?)\1""")


def agent_stems(plugin_dir: Path) -> set[str]:
    return {p.stem for p in (plugin_dir / "agents").glob("*.md")}


def roster_names(plugin_dir: Path) -> tuple[str, ...]:
    """Read AGENT_ROSTER_NAMES from the plugin dir's doclint.py without importing it."""
    tree = ast.parse((plugin_dir / "scripts" / "doclint.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        elif isinstance(node, ast.Assign):
            targets = node.targets
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "AGENT_ROSTER_NAMES" for t in targets):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError(f"AGENT_ROSTER_NAMES not found under {plugin_dir}")


def workflow_files(plugin_dir: Path) -> list[Path]:
    """Every workflow under *plugin_dir*, skipping the planted ones in test fixtures."""
    return sorted(
        p
        for p in plugin_dir.glob("**/*.workflow.js")
        if "fixtures" not in p.relative_to(plugin_dir).parts
    )


def check_roster_rows(plugin_dir: Path) -> list[str]:
    text = (plugin_dir / "ROSTER.md").read_text(encoding="utf-8")
    stems = agent_stems(plugin_dir)
    rows = Counter(ROW_RE.findall(text))
    problems = [
        f"agents/{stem}.md has {rows[stem]} ROSTER.md rows, need exactly 1"
        for stem in sorted(stems)
        if rows[stem] != 1
    ]
    problems += [
        f"ROSTER.md names wow-dev:{name} but agents/{name}.md does not exist"
        for name in sorted(set(MENTION_RE.findall(text)) - stems)
    ]
    return problems


def check_roster_names(plugin_dir: Path) -> list[str]:
    stems = agent_stems(plugin_dir)
    names = set(roster_names(plugin_dir))
    problems = [f"AGENT_ROSTER_NAMES is missing {n}" for n in sorted(stems - names)]
    problems += [
        f"AGENT_ROSTER_NAMES lists {n} but agents/{n}.md does not exist"
        for n in sorted(names - stems)
    ]
    return problems


def check_workflow_agent_types(plugin_dir: Path) -> list[str]:
    stems = agent_stems(plugin_dir)
    return [
        f"{path.name}: agentType wow-dev:{name} has no agent file"
        for path in workflow_files(plugin_dir)
        for _, name in AGENT_TYPE_RE.findall(path.read_text(encoding="utf-8"))
        if name not in stems
    ]


def check_workflow_models(plugin_dir: Path) -> list[str]:
    return [
        f"{path.name}: model {model!r} is not one of {sorted(doclint.VALID_MODELS)}"
        for path in workflow_files(plugin_dir)
        for _, model in MODEL_RE.findall(path.read_text(encoding="utf-8"))
        if model not in doclint.VALID_MODELS
    ]


PRIVATE_LIMIT = "- Open or print anything private."


def check_private_limit(plugin_dir: Path) -> list[str]:
    """Everyone whose text reaches a review report states what it may not read."""
    rows = review.parse_reviewers((plugin_dir / "ROSTER.md").read_text(encoding="utf-8"))
    names = {r["name"] for r in rows} | {"claim-evidence-reviewer", "verify-scenario-proposer"}
    return [
        f"agents/{name}.md does not state the private-file limit"
        for name in sorted(names)
        if PRIVATE_LIMIT not in (plugin_dir / "agents" / f"{name}.md").read_text(encoding="utf-8")
    ]


def check_tree_script_roots(plugin_dir: Path) -> list[str]:
    """A doc that works on TREE never points a script at the session checkout."""
    problems = []
    docs = [*plugin_dir.glob("agents/*.md"), *plugin_dir.glob("skills/**/*.md")]
    for path in sorted(docs):
        text = path.read_text(encoding="utf-8")
        if not re.search(r"\bTREE\b", text):
            continue
        problems += [
            f"{path.relative_to(plugin_dir).as_posix()}: script given CLAUDE_PROJECT_DIR, use TREE"
            for line in text.replace("\\\n", " ").splitlines()
            if "CLAUDE_PROJECT_DIR" in line and re.search(r"\.py\b", line)
        ]
    return problems


class RealPluginTests(unittest.TestCase):
    def test_tree_docs_point_scripts_at_tree(self) -> None:
        self.assertEqual(check_tree_script_roots(PLUGIN_DIR), [])

    def test_review_agents_state_the_private_file_limit(self) -> None:
        self.assertEqual(check_private_limit(PLUGIN_DIR), [])

    def require_workflows(self) -> None:
        if not workflow_files(PLUGIN_DIR):
            self.skipTest("no *.workflow.js files in the plugin")

    def test_roster_rows_match_agent_files(self) -> None:
        self.assertEqual(check_roster_rows(PLUGIN_DIR), [])

    def test_agent_roster_names_match_agent_files(self) -> None:
        self.assertEqual(check_roster_names(PLUGIN_DIR), [])

    def test_workflow_agent_types_resolve(self) -> None:
        self.require_workflows()
        self.assertEqual(check_workflow_agent_types(PLUGIN_DIR), [])

    def test_workflow_models_are_aliases(self) -> None:
        self.require_workflows()
        self.assertEqual(check_workflow_models(PLUGIN_DIR), [])


class SecurityPathspecTests(unittest.TestCase):
    def test_diff_pathspecs_are_the_roster_globs(self) -> None:
        text = (PLUGIN_DIR / "agents" / "security-reviewer.md").read_text(encoding="utf-8")
        specs = re.findall(r"':\(glob\)([^']+)'", text)
        rows = review.parse_reviewers((PLUGIN_DIR / "ROSTER.md").read_text(encoding="utf-8"))
        globs = next(r["globs"] for r in rows if r["name"] == "security-reviewer")
        self.assertEqual(specs, globs)


class PythonPathspecTests(unittest.TestCase):
    def test_diff_pathspecs_are_the_roster_globs(self) -> None:
        text = (PLUGIN_DIR / "agents" / "python-reviewer.md").read_text(encoding="utf-8")
        specs = re.findall(r"':\(glob\)([^']+)'", text)
        rows = review.parse_reviewers((PLUGIN_DIR / "ROSTER.md").read_text(encoding="utf-8"))
        globs = next(r["globs"] for r in rows if r["name"] == "python-reviewer")
        self.assertEqual(specs, globs)


class ReviewerLineTests(unittest.TestCase):
    def parse(self, *lines: str) -> list[dict]:
        return review.parse_reviewers("\n".join(["## Reviewers", "Intro.", *lines, "## Verifiers"]))

    def test_every_real_reviewer_line_parses(self) -> None:
        text = (PLUGIN_DIR / "ROSTER.md").read_text(encoding="utf-8")
        section = text.split("\n## Reviewers\n", 1)[1].split("\n## ", 1)[0]
        bullets = [line for line in section.splitlines() if line.startswith("- ")]
        rows = review.parse_reviewers(text)
        self.assertEqual(len(rows), len(bullets))
        self.assertLessEqual({r["name"] for r in rows}, agent_stems(PLUGIN_DIR))
        conditions = {r["name"]: r["cond"] for r in rows}
        self.assertEqual(conditions["commit-type-reviewer"], "always")

    def test_line_forms(self) -> None:
        rows = self.parse(
            "- `wow-dev:a-reviewer` — `<AddonDir>/**/*.lua`, `*.xml`",
            "- `wow-dev:b-reviewer` — `**`; if always",
        )
        self.assertEqual(
            rows,
            [
                {"name": "a-reviewer", "globs": ["<AddonDir>/**/*.lua", "*.xml"], "cond": None},
                {"name": "b-reviewer", "globs": ["**"], "cond": "always"},
            ],
        )

    def test_unparseable_lines_fail(self) -> None:
        for line in (
            "- `wow-dev:a-reviewer` — every PR (commit range).",
            "- `wow-dev:a-reviewer` — any `*.lua`.",
            "- `wow-dev:a-reviewer` — `*.lua`.",
            "- `wow-dev:a-reviewer` — *.lua",
            "- `wow-dev:a-reviewer` - `*.lua`",
            "- `wow-dev:a-reviewer` — `*.lua`; if has.tests",
            "- `wow-dev:a-reviewer` — `*.lua`; when always",
            "- `wow-dev:a-reviewer` — `<LocaleDir>/**`",
            "- `wow-dev:a-reviewer` — `src**/*.lua`",
            "* `wow-dev:a-reviewer` — `*.lua`",
            "  - `wow-dev:a-reviewer` — `*.lua`",
            "`wow-dev:a-reviewer` — `*.lua`",
            "- a-reviewer — `*.lua`",
        ):
            with self.subTest(line=line):
                with self.assertRaises(ValueError):
                    self.parse(line)

    def test_duplicate_and_empty_sections_fail(self) -> None:
        line = "- `wow-dev:a-reviewer` — `*.lua`"
        for lines in ((line, line), ()):
            with self.assertRaises(ValueError):
                self.parse(*lines)


class TreeScriptRootTests(unittest.TestCase):
    def check(self, text: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            agents = Path(tmp) / "agents"
            agents.mkdir()
            (agents / "a.md").write_text(text, encoding="utf-8")
            return check_tree_script_roots(Path(tmp))

    def test_session_checkout_root_in_a_tree_doc_fails(self) -> None:
        for command in (
            'x.py --root "${CLAUDE_PROJECT_DIR}"',
            'x.py \\\n  --root "$CLAUDE_PROJECT_DIR"',
        ):
            with self.subTest(command=command):
                self.assertEqual(len(self.check(f"- `TREE`\n{command}\n")), 1)

    def test_other_uses_pass(self) -> None:
        for text in (
            '- `TREE`\nx.py --root "$TREE"\n',
            "Set `TREE=${CLAUDE_PROJECT_DIR}`.\n",
            'x.py --root "${CLAUDE_PROJECT_DIR}"\n',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), [])


class FixtureTests(unittest.TestCase):
    def test_clean_fixture_passes_every_check(self) -> None:
        plugin = FIXTURES / "clean"
        self.assertTrue(workflow_files(plugin))
        for check in (
            check_roster_rows,
            check_roster_names,
            check_workflow_agent_types,
            check_workflow_models,
        ):
            with self.subTest(check=check.__name__):
                self.assertEqual(check(plugin), [])

    def test_agent_file_missing_from_roster_fails(self) -> None:
        problems = check_roster_rows(FIXTURES / "unregistered")
        self.assertEqual(len(problems), 1)
        self.assertIn("agents/gamma-verifier.md has 0", problems[0])

    def test_stale_roster_names_entry_fails(self) -> None:
        problems = check_roster_names(FIXTURES / "stale_names")
        self.assertEqual(len(problems), 1)
        self.assertIn("gone-reviewer", problems[0])

    def test_unresolved_workflow_agent_type_fails(self) -> None:
        problems = check_workflow_agent_types(FIXTURES / "workflow_bad")
        self.assertEqual(len(problems), 1)
        self.assertIn("missing-reviewer", problems[0])

    def test_full_model_id_in_workflow_fails(self) -> None:
        problems = check_workflow_models(FIXTURES / "workflow_bad")
        self.assertEqual(len(problems), 1)
        self.assertIn("claude-opus-4", problems[0])

    def test_backtick_literals_and_quoted_keys_are_checked(self) -> None:
        plugin = FIXTURES / "workflow_quoting"
        types = "\n".join(check_workflow_agent_types(plugin))
        models = "\n".join(check_workflow_models(plugin))
        for name in ("backtick-reviewer", "quoted-key-reviewer", "${kind}-reviewer"):
            self.assertIn(f"wow-dev:{name} ", types)
        for model in ("backtick-model", "quoted-key-model"):
            self.assertIn(repr(model), models)

    def test_workflow_checks_see_nothing_without_workflow_files(self) -> None:
        self.assertEqual(workflow_files(FIXTURES / "unregistered"), [])


if __name__ == "__main__":
    unittest.main()
