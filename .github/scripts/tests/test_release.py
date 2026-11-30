import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import release as R


def sh(root, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=root, check=True, capture_output=True)


class Repo:
    def __init__(self):
        self.d = tempfile.TemporaryDirectory()
        self.root = Path(self.d.name)
        sh(self.root, "init", "-q", "-b", "main")
        (self.root / R.MANIFEST).parent.mkdir(parents=True)
        (self.root / ".github/workflows").mkdir(parents=True)
        (self.root / ".github/workflows/release.yml").write_text("x")
        self.commit("chore: init", R.MANIFEST, '{"version": "0.2.0"}\n')
        sh(self.root, "tag", "-a", "-m", "t", "wow-dev--v0.2.0")

    def commit(self, subject, path=None, content=None):
        path = path or f"{R.PLUGIN_DIR}/f.txt"
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if content is not None else subject)
        sh(self.root, "add", "-A")
        sh(self.root, "commit", "-q", "-m", subject)


class Levels(unittest.TestCase):
    def test_levels(self):
        for s, v, want in [
            ("feat: add x", "0.2.0", "minor"), ("fix(a): y", "0.2.0", "patch"),
            ("perf: z", "1.0.0", "patch"), ("chore: q", "1.0.0", "none"),
            ("docs: q", "1.0.0", "none"), ("feat!: q", "0.2.0", "minor"),
            ("feat!: q", "1.2.0", "major"), ("nonsense", "1.0.0", "none"),
        ]:
            self.assertEqual(R.commit_level(s, v), want, s)

    def test_bump(self):
        self.assertEqual(R.bump("0.2.9", "minor"), "0.3.0")
        self.assertEqual(R.bump("0.2.9", "patch"), "0.2.10")
        self.assertEqual(R.bump("1.2.3", "major"), "2.0.0")
        self.assertEqual(R.bump("1.2.3", "none"), "1.2.3")


class Plan(unittest.TestCase):
    def test_plan_highest_wins_and_skips_non_plugin(self):
        r = Repo()
        r.commit("fix: a")
        r.commit("feat: b")
        r.commit("feat: outside plugin", "README.md")
        p = R.plan("HEAD", r.root)
        self.assertEqual((p["releaseType"], p["nextVersion"], p["tag"]), ("minor", "0.3.0", "wow-dev--v0.3.0"))
        self.assertEqual(p["subjects"], ["fix: a", "feat: b"])
        self.assertIn("### Features\n- feat: b", p["notes"])

    def test_none_and_release_commit_ignored(self):
        r = Repo()
        r.commit("docs: a")
        r.commit("chore(release): wow-dev 0.2.1", R.MANIFEST, '{"version": "0.2.1"}\n')
        p = R.plan("HEAD", r.root)
        self.assertEqual(p["releaseType"], "none")

    def test_write_version(self):
        r = Repo()
        self.assertTrue(R.write_version("0.3.0", r.root))
        self.assertEqual(json.loads((r.root / R.MANIFEST).read_text())["version"], "0.3.0")
        self.assertFalse(R.write_version("0.3.0", r.root))


class Guard(unittest.TestCase):
    def pr(self, r, subject, version=None):
        sh(r.root, "checkout", "-q", "-b", "pr")
        if version:
            r.commit(subject, R.MANIFEST, json.dumps({"version": version}) + "\n")
        else:
            r.commit(subject)

    def test_clean_feat(self):
        r = Repo()
        self.pr(r, "feat: x")
        self.assertEqual(R.guard("main", "pr", "feat: x", r.root), ([], []))

    def test_handbump_matching_ok_wrong_fails(self):
        r = Repo()
        self.pr(r, "feat: x", "0.3.0")
        e, w = R.guard("main", "pr", "feat: x", r.root)
        self.assertEqual(e, [])
        self.assertTrue(w)
        r2 = Repo()
        self.pr(r2, "feat: x", "0.9.0")
        e, _ = R.guard("main", "pr", "feat: x", r2.root)
        self.assertTrue(any("computed bump" in x for x in e))

    def test_bump_without_release_type_fails(self):
        r = Repo()
        self.pr(r, "docs: x", "0.2.1")
        e, _ = R.guard("main", "pr", "docs: x", r.root)
        self.assertTrue(e)

    def test_bad_title_and_missing_workflow(self):
        r = Repo()
        self.pr(r, "whatever")
        e, _ = R.guard("main", "pr", "Add things", r.root)
        self.assertTrue(any("conventional" in x for x in e))
        (r.root / ".github/workflows/release.yml").unlink()
        e, _ = R.guard("main", "pr", "feat: x", r.root)
        self.assertTrue(any("release.yml" in x for x in e))

    def test_none_type_warns(self):
        r = Repo()
        self.pr(r, "chore: x")
        e, w = R.guard("main", "pr", "chore: x", r.root)
        self.assertEqual(e, [])
        self.assertTrue(w)


if __name__ == "__main__":
    unittest.main()
