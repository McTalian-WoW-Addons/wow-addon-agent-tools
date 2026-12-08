"""uv takes settings, an interpreter among them, from the directory it starts in."""

from __future__ import annotations

import re
import unittest

from _helpers import SCRIPTS_DIR

PLUGIN = SCRIPTS_DIR.parent


class UvFlagTests(unittest.TestCase):
    def test_every_uv_run_of_the_plugin_ignores_configuration_files(self):
        bare = []
        for path in sorted(PLUGIN.rglob("*")):
            if not path.is_file() or "tests" in path.parts or path.suffix not in (".md", ".json", ".js", ".py"):
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"\buv run\b(?! --no-config\b)(?= +[-\\\"$])", line):
                    bare.append(f"{path.relative_to(PLUGIN)}:{number}")
        self.assertEqual(bare, [])


if __name__ == "__main__":
    unittest.main()
