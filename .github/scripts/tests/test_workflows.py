"""Text checks on .github/workflows/release-guard.yml (stdlib only, no YAML parser)."""
import re
import unittest
from pathlib import Path

GUARD = (Path(__file__).resolve().parents[2] / "workflows/release-guard.yml").read_text()


class GuardWorkflow(unittest.TestCase):
    def test_reruns_on_label_changes(self):
        m = re.search(r"types: \[([^\]]*)\]", GUARD)
        types = {t.strip() for t in m.group(1).split(",")}
        self.assertLessEqual({"labeled", "unlabeled"}, types)

    def test_required_check_name_unchanged(self):
        self.assertRegex(GUARD, r"(?m)^  guard:$")
        self.assertNotRegex(GUARD, r"(?m)^    name:")

    def test_label_read_through_env(self):
        self.assertIn("github.event.pull_request.labels.*.name", GUARD)
        run = GUARD.split("Check the hold label", 1)[1]
        self.assertNotIn("${{", run.split("run:", 1)[1])

    def test_latest_event_wins(self):
        self.assertIn("cancel-in-progress: true", GUARD)

    def test_label_step_always_runs(self):
        step = GUARD.split("Check the hold label", 1)[1].split("env:", 1)[0]
        self.assertIn("if: always()", step)

    def test_concurrency_group_is_per_pr(self):
        group = re.search(r"(?m)^  group: (.*)$", GUARD).group(1)
        self.assertIn("github.event.pull_request.number", group)

    def test_no_pull_request_target(self):
        self.assertNotIn("pull_request_target", GUARD)


if __name__ == "__main__":
    unittest.main()
