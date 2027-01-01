import json
import re
import unittest

from helpers import REPO, Sandbox

WI = REPO / "skills" / "workitem" / "scripts" / "workitem.py"
D = ".claude/workitems/limits"

GOOD = """# Limits

## Outcome

Requests over the limit get a 429.

## Scope

In: the API. Out: the admin site.

## How it works today

`src/app.py::handle` serves everything.

## Affected files

- `src/app.py` (change): call the limiter
- `src/limit.py` (new): the limiter
- `docs/api.md` (read): documents errors

## Decisions

Per key (Q1).

## Steps

### 1. Add the limiter

Write it.

Verify: `python -m unittest` passes.

## Verification

Run the tests.

## Risks

None beyond a revert.

## Rejected directions

None.

## Linked material

None.
"""
Q = """## Questions

### Q1: Limit by what?
- Status: {status}
- Why it matters: schema.
- Suggestion: per key,
  because offices share an address.
- User said: {said}
- Decision: per key
"""


class Workitem(Sandbox):
    def setUp(self):
        super().setUp()
        self.write("src/app.py", "def handle(): pass\n")
        self.write("docs/api.md", "# API\n")
        self.commit("start")
        self.wi("new", "limits", "--title", "Rate: limits")

    def wi(self, *args, code=0):
        return self.run_script(WI, *args, code=code)

    def ask(self, status, said=""):
        text = self.read(f"{D}/STATE.md")
        self.write(f"{D}/STATE.md", re.sub(r"## Questions.*?(?=\n## Progress)",
                                           lambda _: Q.format(status=status, said=said), text, flags=re.S))

    def ready(self):
        self.write(f"{D}/PLAN.md", GOOD)
        self.ask("confirmed", '"per key please"')
        self.wi("approve", "limits", "--quote", "yes, build it")

    def test_template_is_not_a_plan(self):
        out = self.wi("check", "limits", code=1)
        self.assertIn("TODO", out)
        self.assertIn("Affected files", out)
        self.wi("approve", "limits", "--quote", "ok", code=1)
        self.wi("status", "limits", "in-progress", code=1)
        self.wi("status", "limits", "ready", code=1)

    def test_acquiescence_must_be_explicit(self):
        self.write(f"{D}/PLAN.md", GOOD)
        for status, said in (("open", ""), ("proposed", ""), ("confirmed", ""), ("confirmed", '""'), ("assumed", "x")):
            with self.subTest(status=status, said=said):
                self.ask(status, said)
                self.assertIn("Q1", self.wi("check", "limits", code=1))
                self.wi("approve", "limits", "--quote", "ok", code=1)
        self.ask("open")
        self.assertIn("1 unanswered", self.wi("list"))
        self.ask("confirmed", '"per key please"')
        self.assertIn("Ask the user to review", self.wi("check", "limits"))
        self.wi("approve", "limits", "--quote", " ", code=1)

    def test_check_finds_defects(self):
        self.ask("confirmed", '"yes"')
        for old, new, want in [
            ("`src/app.py` (change)", "`src/gone.py` (change)", "does not exist"),
            ("`src/limit.py` (new)", "`docs/api.md` (new)", "already exists"),
            ("(change): call", ": call", "want '- `path`"),
            ("Verify: ", "Then ", "how to verify"),
            ("## Risks", "## Rizks", "no '## Risks'"),
            ("None beyond a revert.", "", "'Risks' is empty"),
            ("Per key (Q1).", "TBD", "TBD"),
            ("Write it.", "See [notes](notes.md).", "notes.md"),
        ]:
            with self.subTest(want):
                self.write(f"{D}/PLAN.md", GOOD.replace(old, new, 1))
                self.assertIn(want, self.wi("check", "limits", code=1))
        self.write(f"{D}/PLAN.md", GOOD.replace("Write it.", "Handle errors as appropriate."))
        self.assertIn("consider:", self.wi("check", "limits"))

    def test_whole_life(self):
        self.ready()
        self.assertIn("Go ahead", self.wi("drift", "limits"))
        self.write("docs/api.md", "# API v2\n")
        self.commit("docs moved")
        out = self.wi("drift", "limits", code=1)
        self.assertIn("`docs/api.md` has changed", out)
        self.assertIn("docs moved", out)
        self.wi("status", "limits", "in-progress", code=1)
        self.wi("status", "limits", "in-progress", "--note", "wording only")
        self.write("src/limit.py", "x = 1\n")
        self.assertNotIn("already exists", self.wi("check", "limits"))
        self.write(f"{D}/PLAN.md", GOOD + "\nExtra.\n")
        self.assertIn("changed since", self.wi("check", "limits", code=1))
        self.wi("status", "limits", "done", code=1)
        self.wi("approve", "limits", "--quote", "fine")
        self.assertIn("in-progress", self.wi("list"))
        self.wi("status", "limits", "done")
        state = self.read(f"{D}/STATE.md")
        self.assertIn("status: done", state)
        self.assertIn("title: Rate: limits", state)
        self.assertIn("in-progress -> done", state)

    def test_line_endings_are_not_drift(self):
        self.ready()
        self.write("docs/api.md", "# API\r\n")
        self.wi("drift", "limits")

    def test_archive_keeps_history(self):
        self.ready()
        self.write(f"{D}/notes.md", "old")
        self.wi("archive", "limits", "--label", "buckets", "--reason", "needs Redis", "--move", "notes.md")
        old = self.read(f"{D}/archive/01-buckets/PLAN.md")
        self.assertIn("needs Redis", old)
        self.assertIn("Requests over the limit", old)
        self.assertTrue((self.root / D / "archive/01-buckets/notes.md").exists())
        plan = self.read(f"{D}/PLAN.md")
        self.assertIn("[buckets](archive/01-buckets/PLAN.md): needs Redis", plan)
        self.assertIn("# Rate: limits", plan)
        self.assertIn("status: planning", self.read(f"{D}/STATE.md"))
        self.wi("status", "limits", "in-progress", code=1)
        self.wi("archive", "limits", "--label", "windows", "--reason", "too coarse")
        plan = self.read(f"{D}/PLAN.md")
        self.assertIn("needs Redis", plan)
        self.assertIn("02-windows", plan)
        self.wi("archive", "limits", "--label", "x", "--reason", "y", "--move", "../../../src/app.py", code=1)
        self.assertTrue((self.root / "src/app.py").exists())

    def test_visual(self):
        self.write(f"{D}/PLAN.md", GOOD)
        self.ask("confirmed", '"yes"')
        self.wi("visual", "limits", "request-flow")
        page = f"{D}/visuals/request-flow.html"
        self.assertIn("<svg", self.read(page))
        self.wi("check", "limits")
        self.wi("visual", "limits", "request-flow", code=1)
        self.write(page, self.read(page) + '<script src="https://cdn.example/x.js"></script>')
        self.assertIn("self-contained", self.wi("check", "limits", code=1))

    def test_refusals(self):
        self.wi("new", "limits", code=1)
        self.wi("new", "Bad Name", code=1)
        self.wi("new", "../up", code=1)
        self.assertIn("no workitem", self.wi("check", "nothing", code=1))


if __name__ == "__main__":
    unittest.main()
