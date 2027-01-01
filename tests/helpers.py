import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures"
AC = REPO / "skills" / "agentcontext" / "scripts"
sys.path.insert(0, str(AC))


class Sandbox(unittest.TestCase):
    """A temporary git repository, optionally filled from a fixture."""
    fixture = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="skilltest-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "repo"
        if self.fixture:
            shutil.copytree(FIXTURES / self.fixture, self.root)
        else:
            self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.git("config", "core.autocrlf", "false")
        self.git("config", "commit.gpgsign", "false")
        if self.fixture:
            self.commit("start")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, encoding="utf-8").stdout

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-qm", msg, "--allow-empty")

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
        return p

    def read(self, rel):
        return (self.root / rel).read_text(encoding="utf-8")

    def run_script(self, script, *args, code=0, cwd=None, env=None):
        r = subprocess.run([sys.executable, "-B", str(script), *map(str, args)], cwd=cwd or self.root,
                           capture_output=True, encoding="utf-8", env={**os.environ, **(env or {})})
        out = r.stdout + r.stderr
        if code is not None:
            self.assertEqual(r.returncode, code, out)
        self.assertNotIn("Traceback", out)
        return out
