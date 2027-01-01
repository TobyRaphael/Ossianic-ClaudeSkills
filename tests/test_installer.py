import json
import os
import shutil
import unittest

from helpers import REPO, Sandbox

REL = ".claude/skills/install-skills"


class Installer(Sandbox):
    """Runs against a copy of this repository, so sources can be edited."""

    def setUp(self):
        super().setUp()
        skip = shutil.ignore_patterns("__pycache__", ".git", "tests")
        shutil.copytree(REPO / "skills", self.root / "skills", ignore=skip)
        shutil.copytree(REPO / REL, self.root / REL, ignore=skip)
        self.commit("start")
        self.home = self.tmp / "config home"
        self.dest = self.home / "skills"

    def run_i(self, *args, code=0):
        return self.run_script(self.root / REL / "scripts/install.py", *args, code=code,
                               env={"CLAUDE_CONFIG_DIR": str(self.home)}, cwd=self.tmp)

    def test_repository_is_valid(self):
        self.run_i("validate")

    def test_install_update_uninstall(self):
        self.assertIn("not installed", self.run_i("list"))
        self.run_i("install", "--all", "--dry-run")
        self.assertFalse(self.home.exists())
        self.run_i("install", "--all")
        self.assertTrue((self.dest / "workitem/scripts/workitem.py").exists())
        self.assertIn("already up to date", self.run_i("install", "workitem"))
        self.assertIn("up to date", self.run_i("update"))
        src = self.root / "skills/workitem"
        (src / "extra.md").write_text("new")
        (src / "assets/visual.html").unlink()
        self.assertIn("update available", self.run_i("list"))
        self.assertIn("workitem: updated", self.run_i("update"))
        self.assertTrue((self.dest / "workitem/extra.md").exists())
        self.assertFalse((self.dest / "workitem/assets/visual.html").exists())
        self.run_i("uninstall", "workitem")
        others = sorted(p.name for p in (self.root / "skills").iterdir() if p.name != "workitem")
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()), others)

    def test_running_an_installed_skill_does_not_mark_it_edited(self):
        self.run_i("install", "agentcontext")
        (self.dest / "agentcontext/scripts/acx/__pycache__").mkdir()
        (self.dest / "agentcontext/scripts/acx/__pycache__/x.pyc").write_bytes(b"x")
        self.assertIn("agentcontext     installed, up to date", self.run_i("list"))

    def test_edits_and_strangers_are_protected(self):
        self.run_i("install", "workitem")
        f = self.dest / "workitem/SKILL.md"
        f.write_text("mine")
        mine = self.dest / "agentcontext"
        mine.mkdir()
        (mine / "SKILL.md").write_text("someone else's")
        for cmd in (["install", "--all"], ["uninstall", "workitem", "agentcontext"]):
            self.assertEqual(self.run_i(*cmd, code=1).count("left alone"), 2)
        self.assertEqual(f.read_text(), "mine")
        self.run_i("install", "--all", "--force")
        kept = {p.name.rsplit("-", 3)[0]: (p / "SKILL.md").read_text() for p in (self.home / "skill-backups").iterdir()}
        self.assertEqual(kept, {"workitem": "mine", "agentcontext": "someone else's"})
        self.assertIn("name: workitem", f.read_text(encoding="utf-8"))

    def test_link(self):
        self.run_i("install", "workitem")
        self.run_i("install", "workitem", "--link")
        (self.root / "skills/workitem/live.md").write_text("x")
        self.assertTrue((self.dest / "workitem/live.md").exists())
        self.assertIn("linked to this repository", self.run_i("list"))
        self.run_i("uninstall", "workitem")
        self.assertFalse(os.path.lexists(self.dest / "workitem"))
        self.assertTrue((self.root / "skills/workitem/SKILL.md").exists())  # never follows the link
        self.run_i("install", "workitem", "--link")
        self.run_i("install", "workitem")  # and back to a copy
        self.assertTrue((self.root / "skills/workitem/SKILL.md").exists())
        self.assertIn("installed, up to date", self.run_i("list"))

    def test_other_destinations(self):
        proj = self.tmp / "app"
        self.run_i("install", "workitem", "--project", proj, code=1)
        proj.mkdir()
        self.run_i("install", "workitem", "--project", proj)
        self.assertTrue((proj / ".claude/skills/workitem/SKILL.md").exists())
        self.run_i("install", "workitem", "--target", self.tmp / "x/y")
        self.assertEqual(json.loads((self.tmp / "x/y/workitem/.skill-install.json").read_text())["from"], str(self.root))

    def test_invalid_skill_is_not_installed(self):
        (self.root / "skills/workitem/SKILL.md").write_text("---\nname: other\n---\nSee `scripts/none.py`\n")
        out = self.run_i("install", "workitem", code=1)
        for want in ("'other'", "no description", "scripts/none.py"):
            self.assertIn(want, out)
        self.run_i("validate", code=1)
        self.run_i("install", "nope", code=1)
        self.run_i("install", code=1)


if __name__ == "__main__":
    unittest.main()
