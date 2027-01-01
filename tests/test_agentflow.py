"""The agentflow ledger and installer."""
import json, os, shutil, subprocess, sys, tempfile, unittest

SKILL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "agentflow")


class Ledger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.mkdir(self.dir + "/.agentflow")
        shutil.copy(SKILL + "/scripts/af.py", self.dir + "/.agentflow/")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def af(self, *args, text="", code=0):
        p = subprocess.run([sys.executable, ".agentflow/af.py", *args], cwd=self.dir, input=text,
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stdout

    def test_request_is_kept_verbatim(self):
        words = "Fix `total()` in \"cart\"\n  it's $broken é"
        self.af("add", text=words)
        self.assertIn(words, self.af("brief", "T1"))

    def test_normal_run_with_handover(self):
        self.af("add", text="x")
        self.assertIn("exactly: Task T1.", self.af("next"))
        self.af("brief", "T1")
        self.af("handover", "t1", text="NEXT: step two")
        self.assertIn("LAUNCH", self.af("next"))
        self.assertIn("NEXT: step two", self.af("brief", "T1"))
        self.af("done", "T1", text="all good")
        self.assertIn("FINISHED T1 (NOT VERIFIED", self.af("next"))
        self.assertTrue(self.af("next").startswith("IDLE"))

    def test_done_is_refused_while_check_fails(self):
        self.af("add", "--check", "test -f made.txt", text="x")
        self.af("next")
        self.assertIn("NOT DONE", self.af("done", "T1", text="finished!", code=1))
        open(self.dir + "/made.txt", "w").close()
        self.af("done", "T1", text="finished!")
        self.assertIn("check passed", self.af("next"))

    def test_check_must_be_a_command(self):
        self.af("add", text="x")
        self.assertIn("not a description", self.af("check", "T1", "fix the total and add tests", code=1))
        self.assertIn("passes ALREADY", self.af("check", "T1", "true"))

    def test_dead_engineer_is_replaced_and_warned(self):
        self.af("add", text="x")
        for _ in range(2):
            self.af("next"); self.af("next"); self.af("brief", "T1")   # repeating next costs no run
        self.af("next")
        brief = self.af("brief", "T1")
        self.assertEqual(brief.count("[warning]"), 1)
        self.assertIn("run 3", brief)

    def test_runaway_task_goes_to_user(self):
        self.af("add", text="x")
        for _ in range(6):
            self.assertIn("LAUNCH", self.af("next"))
            self.af("brief", "T1")
            self.af("handover", "T1", text="NEXT: again")
        self.assertIn("ASK USER about T1", self.af("next"))
        self.assertIn("STOP", self.af("next"))
        self.af("tell", "T1", text="keep going")
        self.assertIn("LAUNCH", self.af("next"))
        self.assertIn("keep going", self.af("brief", "T1"))

    def test_split_finishes_parent_through_its_check(self):
        self.af("add", "--check", "test -f b.txt", text="big")
        self.af("next")
        self.af("add", "--parent", "T1", text="part a")
        self.af("add", "--parent", "T1", text="part b")
        self.assertIn("Task T2", self.af("next"))
        self.af("done", "T2", text="a done")
        self.assertIn("Task T3", self.af("next"))
        self.assertIn("ALREADY DONE T2: a done", self.af("brief", "T3"))
        self.af("done", "T3", text="b done")              # parent check fails, so it reopens
        self.assertIn("Task T1", self.af("next"))
        self.assertIn("overall check fails", self.af("brief", "T1"))
        open(self.dir + "/b.txt", "w").close()
        self.af("done", "T1", text="fixed")
        self.assertIn("FINISHED T1", self.af("next"))

    def test_split_engineer_handover_does_not_reopen_parent(self):
        self.af("add", text="big"); self.af("next")
        self.af("add", "--parent", "T1", text="part")
        self.af("handover", "T1", text="NEXT: parts")
        self.assertIn("Task T2", self.af("next"))

    def test_blocked_task_does_not_stop_others(self):
        self.af("add", text="a"); self.af("add", text="b")
        self.af("next"); self.af("block", "T1", text="red or blue?")
        out = self.af("next")
        self.assertIn("red or blue?", out); self.assertIn("Task T2", out)

    def test_brief_stays_small(self):
        self.af("add", text="r" * 9000); self.af("next")
        self.af("handover", "T1", text="h" * 9000)
        self.assertLess(len(self.af("brief", "T1")), 7500)

    def test_bad_input(self):
        self.assertIn("no task T9", self.af("brief", "T9", code=1))
        self.assertIn("stdin", self.af("add", code=1))


class Install(unittest.TestCase):
    def test_both_targets_render(self):
        for target, folder in (("opencode", ".opencode"), ("claude", ".claude")):
            d = tempfile.mkdtemp()
            subprocess.run([sys.executable, SKILL + "/scripts/install.py", "--target", target, "--project", d],
                           check=True, capture_output=True)
            for role in ("secretary", "engineer", "grunt"):
                with open(f"{d}/{folder}/agents/af-{role}.md", encoding="utf-8") as f:
                    text = f.read()
                self.assertNotIn("{{", text)
                for line in text.split("---")[1].strip().split("\n"):
                    json.loads(line.split(": ", 1)[1])
            subprocess.run([sys.executable, ".agentflow/af.py", "status"], cwd=d, check=True, capture_output=True)
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
