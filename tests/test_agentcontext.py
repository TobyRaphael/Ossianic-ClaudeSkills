import json
import re
import shutil
import subprocess
import unittest

from helpers import AC, Sandbox
from acx.cognates import parse_frontmatter

HOME = ".claude/agentcontext"


class Mapped(Sandbox):
    fixture = "polyglot"

    def setUp(self):
        super().setUp()
        self.ac("init")
        for name, tags, files in (("orders", "money,csharp", "cs/Orders/**"), ("pricing", "money", "py/shop/pricing.py"),
                                  ("checkout", "python", "py/shop/checkout.py,py/shop/modern.py"),
                                  ("storage", "rust", "rs/src/**"), ("web-client", "web", "ts/src/lib/**"),
                                  ("user-card", "web", "ts/src/components/**")):
            self.ac("new", name, "--summary", f"About {name}: the parts.", "--tags", tags, "--files", files)
            self.fill(f"{HOME}/cognates/{name}.md")
        self.ac("refresh", code=None)
        self.commit("map")

    def ac(self, *args, code=0):
        return self.run_script(AC / "agentcontext.py", *args, code=code)

    def fill(self, rel):
        text = self.read(rel)
        globs = re.findall(r"^  - (.*)", text, re.M)
        refs = [p.relative_to(self.root).as_posix() for g in globs for p in sorted(self.root.glob(g.replace("/**", "/**/*")))
                if p.is_file()]
        self.write(rel, re.sub(r"TODO.*", "Written: " + ", ".join(f"`{r}`" for r in refs), text))

    def weight(self, a, b):
        return json.loads(self.read(f"{HOME}/weights.json"))["cognates"].get(a, {}).get(b, 0)

    def session(self, seed, edit=None, *close, target=None):
        self.ac("start", "--task", f"work on {seed}", "--seed", seed, *(["--target", target] if target else []))
        if edit:
            self.write(edit, self.read(edit) + "\n")
        return self.ac("conclude", "--done", *close)


class Lifecycle(Mapped):
    def test_map_is_clean_and_folded(self):
        self.assertIn("consistent", self.ac("check"))
        text = self.read(f"{HOME}/cognates/checkout.md")
        self.assertIn("[pricing](pricing.md)", text)
        self.assertIn("py/tests/test_checkout.py", text)
        self.assertRegex(self.read(f"{HOME}/INDEX.md"), r"Tags [^\n]*money")
        before = self.git("status", "--porcelain")
        self.ac("refresh")
        self.assertEqual(before, self.git("status", "--porcelain"))  # refresh is idempotent

    def test_lookup_finds_by_symbol_and_theme(self):
        self.assertRegex(self.ac("lookup", "round the VAT rule"), r"^\s*[\d.]+\s+pricing:")
        self.assertRegex(self.ac("lookup", "http transport"), r"^\s*[\d.]+\s+web-client:")
        self.ac("lookup", "zebra", code=1)

    def test_prediction_uses_weights_and_blast_radius(self):
        out = self.ac("start", "--task", "change VAT", "--target", "with_vat")
        self.assertIn("because owns py/shop/pricing.py", out)
        self.assertRegex(out, r"- checkout: .*\(.*(from pricing|blast radius)")
        self.assertIn("Tests to run: py/tests/test_checkout.py", out)

    def test_unneeded_link_decays_and_unexpected_one_rises(self):
        strong, absent = self.weight("pricing", "checkout"), self.weight("pricing", "storage")
        self.assertGreaterEqual(strong, 0.5)
        self.assertLess(absent, 0.2)
        for _ in range(8):
            out = self.session("pricing", "py/shop/pricing.py", "--needed", "storage")
        self.assertLess(self.weight("pricing", "checkout"), 0.35)
        self.assertGreater(self.weight("pricing", "storage"), 0.6)
        self.assertIn("expected, and involved: pricing [code], storage [relied on]", out)
        self.assertEqual(self.weight("storage", "pricing"), 0)  # directional: storage was never the seed

    def test_needed_link_does_not_fall(self):
        before = self.weight("pricing", "checkout")
        out = self.session("pricing", "py/shop/pricing.py", "--needed", "checkout")
        self.assertGreater(self.weight("pricing", "checkout"), before - 0.01)
        self.assertIn("needed in 1/1 sessions", self.read(f"{HOME}/cognates/pricing.md"))
        self.assertIn("1 closed", self.ac("sessions"))
        self.assertIn("involved, but not expected: none", out)

    def test_mistaken_seed_teaches_nothing(self):
        before = self.weight("orders", "pricing")
        self.session("orders", "py/shop/pricing.py")
        self.assertEqual(before, self.weight("orders", "pricing"))

    def test_only_this_sessions_changes_count(self):
        self.write("rs/src/engine.rs", self.read("rs/src/engine.rs") + "// already dirty\n")
        self.ac("start", "--task", "t", "--seed", "pricing")
        self.write("py/shop/pricing.py", self.read("py/shop/pricing.py") + "\n# more\n")
        self.git("add", "py")
        self.git("commit", "-qm", "during")  # committed work still counts
        self.write("ts/src/lib/new.ts", "export const n = 1\n")
        (self.root / "cs/Orders/Program.cs").unlink()
        self.assertIn("orders", self.ac("conclude", "--done", code=1))
        out = self.ac("conclude", "--done", "--unchanged", "orders,web-client")
        self.assertIn("3 files changed", out)
        self.assertIn("involved, but not expected: orders [code], web-client [code]", out)

    def test_learning_survives_rename_and_merge(self):
        self.session("pricing", "py/shop/pricing.py", "--needed", "storage")
        w = self.weight("pricing", "storage")
        self.assertGreater(w, 0.2)
        self.ac("rename", "pricing", "tax")
        self.ac("refresh")
        self.assertEqual(w, self.weight("tax", "storage"))
        self.assertIn("aliases: [pricing]", self.read(f"{HOME}/cognates/tax.md"))
        self.assertIn("consistent", self.ac("check"))
        # A lost weights.json is rebuilt from the session records alone.
        (self.root / HOME / "weights.json").unlink()
        shutil.rmtree(self.root / HOME / ".cache")
        self.ac("refresh")
        self.assertEqual(w, self.weight("tax", "storage"))

    def test_branches_learn_independently_and_merge(self):
        main = self.git("branch", "--show-current").strip()
        self.git("checkout", "-qb", "side")
        self.session("pricing", None, "--needed", "pricing,storage")
        self.git("add", f"{HOME}/sessions")
        self.git("commit", "-qm", "side")
        self.git("checkout", "-q", "--", ".")
        self.git("checkout", "-q", main)
        self.session("pricing", None, "--needed", "pricing,storage")
        self.git("add", f"{HOME}/sessions")
        self.git("commit", "-qm", "main")
        self.git("checkout", "-q", "--", ".")
        self.git("merge", "-q", "-m", "merge", "side")
        self.ac("refresh")
        self.assertIn("needed in 2/2 sessions", self.read(f"{HOME}/cognates/pricing.md"))

    def test_gaps_open_and_close(self):
        self.session("pricing", None, "--needed", "pricing", "--test-gap", "pricing: negative amounts")
        text = self.read(f"{HOME}/cognates/pricing.md")
        gid = re.search(r"Known gap `(\w+)`.*negative amounts", text).group(1)
        self.assertIn(gid, self.ac("start", "--task", "x", "--seed", "pricing"))
        self.ac("conclude", "--done", "--fixed-gap", "nope", code=1)
        self.ac("conclude", "--done", "--needed", "pricing", "--fixed-gap", gid)
        self.assertNotIn("Known gap", self.read(f"{HOME}/cognates/pricing.md"))


class Consuming(Mapped):
    def test_start_briefs_rather_than_lists(self):
        rel = f"{HOME}/cognates/pricing.md"
        self.write(rel, self.read(rel).replace("## Rules that must hold\n", "## Rules that must hold\n\nNever round twice.\n"))
        out = self.ac("start", "--task", "x", "--seed", "pricing")
        self.assertIn("Never round twice.", out)
        self.assertNotIn("Strongest links", out)
        out = self.ac("start", "--task", "round the VAT rule", code=1)
        self.assertRegex(out, r"Closest by wording[^\n]*\n\s*[\d.]+\s+pricing:")

    def test_predictions_are_capped(self):
        self.write(f"{HOME}/config.json", json.dumps({"max_predicted": 1, "max_considered": 1, "pull_threshold": 0.05}))
        out = self.ac("start", "--task", "x", "--seed", "pricing")
        self.assertEqual(len(re.findall(r"^- ", out.split("Probably involved")[1], re.M)), 1)

    def test_show_prints_the_text_alone(self):
        out = self.ac("show", "pricing", "storage")
        self.assertIn("===== storage", out)
        self.assertIn("## Changing it safely", out)
        for noise in ("terms:", "Strongest links", "agentcontext:generated", "TODO"):
            self.assertNotIn(noise, out)
        brief = self.ac("show", "pricing", "--brief")
        self.assertIn("## Rules that must hold", brief)
        self.assertNotIn("## Changing it safely", brief)

    def test_extend_adds_only_what_is_new(self):
        self.ac("start", "--task", "x", "--seed", "pricing")
        out = self.ac("extend", "--seed", "storage", "--target", "with_vat")
        self.assertIn("===== storage", out)
        self.assertNotIn("===== pricing", out)
        self.assertIn("Tests to run: py/tests/test_checkout.py", out)
        self.assertIn("No cognates beyond", self.ac("extend", "--seed", "storage"))
        self.ac("extend", code=1)
        out = self.ac("conclude", "--done", "--needed", "pricing,storage")
        self.assertIn("involved, but not expected: storage", out)  # added late, so it was not foreseen
        self.assertGreater(self.weight("storage", "pricing"), 0.2)

    def test_use_is_remembered(self):
        self.ac("start", "--task", "x", "--seed", "pricing")
        self.ac("use", "storage")
        self.assertIn("pricing, storage", self.ac("use", "pricing").replace("storage, pricing", "pricing, storage"))
        self.assertIn("involved, but not expected: storage", self.ac("conclude", "--done"))

    def test_pulled_work_is_not_evidence(self):
        main = self.git("branch", "--show-current").strip()
        self.git("checkout", "-qb", "theirs")
        self.write("rs/src/engine.rs", self.read("rs/src/engine.rs") + "// theirs\n")
        self.git("add", "rs")
        self.git("-c", "user.email=other@example.invalid", "commit", "-qm", "theirs")
        for how in ("--ff-only", "--no-ff"):
            with self.subTest(how):
                self.git("checkout", "-qB", "work", main)
                self.ac("start", "--task", "t", "--seed", "pricing")
                self.write("py/shop/pricing.py", self.read("py/shop/pricing.py") + "\n# mine\n")
                self.git("stash", "-q")
                self.git("merge", "-q", how, *(["-m", "m"] if how == "--no-ff" else []), "theirs")
                self.git("stash", "pop", "-q")
                self.assertIn("1 files changed", self.ac("conclude", "--done"))
                self.git("checkout", "-q", "--", ".")

    def test_parallel_sessions_can_be_told_apart(self):
        a = re.search(r"Session (\S+)", self.ac("start", "--task", "a", "--seed", "pricing")).group(1)
        self.ac("start", "--task", "b", "--seed", "storage")
        for f in ("py/shop/pricing.py", "rs/src/engine.rs"):
            self.write(f, self.read(f) + "\n")
        out = self.ac("conclude", "--done", a, "--only", "py/**")
        self.assertIn("1 files changed", out)
        self.assertNotIn("other sessions", out)

    def test_terms_find_what_the_name_does_not_say(self):
        self.ac("lookup", "surcharge", code=1)
        rel = f"{HOME}/cognates/pricing.md"
        self.write(rel, self.read(rel).replace("terms: []", "terms: [surcharge]"))
        self.assertIn("pricing", self.ac("lookup", "surcharge"))


class Concluding(Mapped):
    CODE, TEXT = "py/shop/pricing.py", f"{HOME}/cognates/pricing.md"

    def edit(self, rel, *swaps):
        text = self.read(rel)
        for a, b in swaps:
            self.assertIn(a, text)
            text = text.replace(a, b, 1)
        self.write(rel, text)

    def test_conclude_reports_then_settles(self):
        self.ac("start", "--task", "discounts", "--seed", "pricing")
        self.write(self.CODE, self.read(self.CODE) + "\ndef discount():\n    pass\n")
        self.write("py/shop/coupon.py", "from shop.pricing import discount\n\ndef coupon():\n    return discount()\n")
        out = self.ac("conclude")
        self.assertIn("pricing (", out)
        self.assertIn("symbols changed", out)
        self.assertRegex(out, r"py/shop/coupon\.py  \(closest: .*pricing")
        self.assertIn("open  ", self.ac("sessions"))  # reporting records nothing
        self.assertIn("not concluded", self.ac("conclude", "--done", code=1))
        self.edit(self.TEXT, ("Written", "Discounts come before VAT. Written"))
        out = self.ac("conclude", "--done", "--needed", "storage")
        self.assertIn("pricing [code+text]", out)
        self.assertRegex(out, r"pricing -> storage: 0\.\d+ to 0\.\d+")
        self.assertNotIn("code moved", self.ac("check"))
        rec = json.loads(next((self.root / HOME / "sessions").glob("*.json")).read_text())
        self.assertEqual(rec["updated"], ["pricing"])
        self.commit("discounts")
        self.assertIn("Up to date", self.ac("update"))  # the session already covered this commit

    def test_conclude_when_named_code_is_edited(self):
        self.edit(self.TEXT, ("Written", "The rule is `py/shop/pricing.py::with_vat`. Written"))
        self.ac("start", "--task", "t", "--seed", "pricing")
        self.edit(self.CODE, ("(1 + VAT)", "(VAT + 1)"))
        self.assertIn("names code that was edited: with_vat", self.ac("conclude"))
        self.ac("conclude", "--done", "--unchanged", "pricing")

    def test_new_cognate_during_a_session(self):
        self.ac("start", "--task", "t", "--seed", "pricing")
        self.write("py/shop/coupon.py", "def coupon():\n    pass\n")
        self.ac("new", "coupons", "--summary", "Coupons", "--files", "py/shop/coupon.py")
        self.assertIn("involved, but not expected: coupons [code+text]", self.ac("conclude", "--done"))

    def test_update_follows_commits(self):
        self.assertIn("Up to date", self.ac("update"))
        self.write(self.CODE, self.read(self.CODE) + "\ndef discount():\n    pass\n")
        self.commit("Add discounts")
        self.edit("rs/src/engine.rs", ("fn ", "// note\nfn "))
        self.commit("Tidy")
        self.assertIn("note: 2 commit(s)", self.ac("start", "--task", "t", "--seed", "orders"))
        out = self.ac("update")
        self.assertIn("Add discounts  [pricing]", out)
        self.assertRegex(out, r"Reread and correct[^\n]*\n  pricing ")
        self.assertRegex(out, r"Only the insides[^\n]*storage")
        self.assertIn("not settled yet: pricing", self.ac("update", "--done", code=1))
        self.edit(self.TEXT, ("Written", "Discounts too. Written"))
        self.ac("update", "--done")
        self.commit("map")
        self.assertIn("Up to date", self.ac("update"))
        self.assertNotIn("code moved", self.ac("check"))
        self.assertIn("run `update` first", self.ac("update", "--done", code=1))

    def fork(self, ours, theirs):
        """Two branches from here, each edited, committed and brought up to date."""
        self.ac("update")
        main = self.git("branch", "--show-current").strip()
        for branch, change in (("theirs", theirs), ("ours", ours)):
            self.git("checkout", "-qb", branch, main)
            change()
            self.commit(f"{branch} intent")
            if "Up to date" not in self.ac("update"):
                self.ac("update", "--done", "--unchanged", "pricing,storage")
                self.commit(f"{branch} map")

    def test_merge_keeps_text_whose_code_lost(self):
        def ours():
            self.edit(self.CODE, ("(1 + VAT)", "(1 + VAT + 0.01)"))
            self.edit(self.TEXT, ("## Rules that must hold\n", "## Rules that must hold\n\nA surcharge of 1% is added.\n"))

        def theirs():
            self.edit(self.CODE, ("(1 + VAT)", "(1 + VAT) * 2"))
        self.fork(ours, theirs)
        self.run_git_merge("theirs", "-X", "theirs")
        out = self.ac("update")
        self.assertIn("A's text stayed, but its change to py/shop/pricing.py was not taken", out)
        self.assertIn("A wrote, kept: A surcharge of 1% is added.", out)
        self.assertIn("ours intent", out)
        self.assertIn("theirs intent", out)
        self.assertIn("py/shop/pricing.py: B", out)
        self.ac("update", "--done", code=1)
        self.edit(self.TEXT, ("A surcharge of 1% is added.", "Prices are doubled."))
        self.ac("update", "--done")
        self.commit("settle")
        self.assertIn("Up to date", self.ac("update"))
        self.assertEqual(len(list((self.root / HOME / "updates").glob("*.json"))), 1)  # superseded records are dropped

    def run_git_merge(self, branch, *args, ok=True):
        r = subprocess.run(["git", "merge", "-q", "-m", "merge", *args, branch], cwd=self.root, capture_output=True, encoding="utf-8")
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)

    def test_merge_leaves_text_that_never_saw_the_other_code(self):
        def ours():
            self.edit(self.TEXT, ("## Changing it safely\n", "## Changing it safely\n\nThere is only one rate.\n"))

        def theirs():
            self.write(self.CODE, self.read(self.CODE) + "\ndef reduced_rate():\n    pass\n")
        self.fork(ours, theirs)
        self.run_git_merge("theirs")
        self.assertIn("A's text was written without B's change to py/shop/pricing.py", self.ac("update"))
        self.assertIn("not settled yet: pricing", self.ac("update", "--done", code=1))
        self.ac("update", "--done", "--unchanged", "pricing")

    def test_conflicted_merge_is_settled_before_it_is_committed(self):
        def side(n):
            def change():
                self.edit(self.CODE, ("(1 + VAT)", f"(1 + VAT) * {n}"))
                self.write(self.CODE, self.read(self.CODE) + f"\ndef only_{n}():\n    pass\n")
                self.edit(self.TEXT, ("Written", f"Times {n}. Written"))
            return change
        self.fork(side(2), side(3))
        self.run_git_merge("theirs", ok=False)
        out = self.ac("update")
        self.assertIn("(in progress)", out)
        self.assertIn("conflict markers are still in the file", out)
        self.assertIn("both sides rewrote this text", out)
        self.ac("update", "--done", "--unchanged", "pricing", code=1)  # markers cannot be waved through
        self.git("checkout", "--theirs", self.CODE)
        for rel in (self.TEXT,):
            text = re.sub(r"<{7}.*?\n.*?={7}\n(.*?)>{7}[^\n]*\n", r"\1", self.read(rel), flags=re.S)
            self.write(rel, text.replace("Times 3.", "Prices are tripled."))
        self.ac("update")
        self.ac("update", "--done", "--unchanged", "pricing")
        self.commit("merged")
        self.assertIn("Up to date", self.ac("update"))
        self.assertNotIn("<<<<", self.read(f"{HOME}/verified.json") + self.read(f"{HOME}/weights.json"))

    def test_squashed_work_is_not_assessed_twice(self):
        main = self.git("branch", "--show-current").strip()
        self.fork(lambda: self.write(self.CODE, self.read(self.CODE) + "\ndef extra():\n    pass\n"), lambda: None)
        self.git("checkout", "-q", main)
        self.git("merge", "--squash", "ours")
        self.commit("squashed")
        self.assertIn("Up to date", self.ac("update"))


class Upkeep(Mapped):
    def test_thin_and_broad_cognates_are_reported(self):
        self.write(f"{HOME}/config.json", json.dumps({"broad_files": 1}))
        rel = f"{HOME}/cognates/orders.md"
        self.write(rel, re.sub(r"Written.*", "Written.", self.read(rel)))
        out = self.ac("check")
        self.assertRegex(out, r"orders\.md: covers \d+ source files with no parts")
        self.assertIn("orders.md: names 0 place(s)", out)

    def test_drift_until_verified(self):
        p = "py/shop/pricing.py"
        self.write(p, self.read(p).replace("* (1 + VAT)", "* (VAT + 1)"))
        self.assertIn("consistent", self.ac("check"))  # a body edit is not drift
        self.write(p, self.read(p) + "\ndef discount():\n    pass\n")
        self.assertIn("pricing.md: code moved", self.ac("check"))
        self.ac("refresh")
        self.assertIn("code moved", self.ac("check"))  # refreshing is not verifying
        self.ac("check", "--strict", code=1)
        self.ac("verify", "pricing")
        self.assertIn("consistent", self.ac("check"))

    def test_check_reports_what_is_wrong(self):
        rel = f"{HOME}/cognates/orders.md"
        good = self.read(rel)
        for change, want in [
            (lambda t: t + "\nSee `cs/Orders/Gone.cs`.\n", "cs/Orders/Gone.cs"),
            (lambda t: t + "\nSee `cs/Orders/Order.cs::Order.Vanished`.\n", "Order.Vanished"),
            (lambda t: t.replace("related: []", "related: [nobody]"), "does not exist: nobody"),
            (lambda t: t.replace("cs/Orders/**", "cs/Nope/**"), "matches nothing"),
            (lambda t: t.replace("name: orders", "name: order"), "should be 'orders'"),
            (lambda t: t.replace("---\n", "", 1), "missing frontmatter"),
            (lambda t: t + "row\n" * 200, "over the limit of 200"),
            (lambda t: t + "\nTODO: more\n", "TODOs"),
        ]:
            with self.subTest(want):
                self.write(rel, change(good))
                self.assertIn(want, self.ac("check", code=1))
        self.write(rel, good + "\nFine: `cs/Orders/Order.cs::Order.AddLine`, `cs/Orders/Order.cs:12`, `a/b`, `x/*.cs`.\n")
        self.assertIn("consistent", self.ac("check"))

    def test_split(self):
        self.ac("split", "orders", "--into", "lifecycle,persistence")
        self.ac("check", code=1)
        base = f"{HOME}/cognates/orders"
        for part, glob in (("lifecycle", "cs/Orders/Order*.cs"), ("persistence", "cs/Orders/*Repository.cs")):
            t = self.read(f"{base}/{part}.md")
            self.write(f"{base}/{part}.md", t.replace("summary: ", "summary: The " + part).replace("files:\n", f"files:\n  - {glob}"))
            self.fill(f"{base}/{part}.md")
        self.assertIn("consistent", self.ac("refresh"))
        self.assertRegex(self.read(f"{HOME}/INDEX.md"), r"- orders/: .*Parts: lifecycle, persistence")
        listing = self.read(f"{base}/_index.md")
        self.assertIn("lifecycle.md -> money, csharp", listing)
        block = listing.split("\n@@ lifecycle\n")[1].split("\n@@ end lifecycle")[0]
        self.assertIn("The lifecycle", block)
        self.assertNotIn("persistence", block)
        self.assertIn("persistence: The persistence", self.ac("parts", "orders"))
        self.assertIn("[orders/lifecycle](lifecycle.md)", self.read(f"{base}/index.md"))
        self.assertIn("[orders](index.md)", self.read(f"{base}/lifecycle.md"))
        out = self.session("orders/lifecycle", "cs/Orders/SqlOrderRepository.cs")
        self.assertRegex(out, r"involved.*: orders/persistence")  # the specific part, not its parent
        self.ac("rename", "orders", "sales")
        self.assertIn("consistent", self.ac("refresh"))
        self.assertIn("aliases: [orders/lifecycle]", self.read(f"{HOME}/cognates/sales/lifecycle.md"))
        self.assertIn("# Parts of sales", self.read(f"{HOME}/cognates/sales/_index.md"))
        for part in ("lifecycle", "persistence"):
            (self.root / HOME / "cognates" / "sales" / f"{part}.md").unlink()
        self.ac("refresh", code=None)
        self.assertFalse((self.root / HOME / "cognates" / "sales" / "_index.md").exists())

    def test_new_from_a_list(self):
        self.write("list.json", json.dumps([
            {"name": "orders/lines", "summary": "Lines: one per product", "files": ["cs/Orders/Order*.cs"], "related": ["ghost"]},
            {"name": "docs", "summary": "Words", "tags": ["web"], "terms": ["help"], "files": ["nowhere/**"]},
            {"name": "docs/api", "summary": "-ish"}, {"name": "pricing", "summary": "not replaced"}]))
        out = self.ac("new", "--from", "list.json")
        for want in ("kept pricing", "docs: nowhere/**", "orders/lines: ghost"):
            self.assertIn(want, out)
        self.assertIn('summary: "Lines: one per product"', self.read(f"{HOME}/cognates/orders/lines.md"))
        self.assertIn("terms: [help]", self.read(f"{HOME}/cognates/docs/index.md"))
        self.assertIn("About pricing", self.read(f"{HOME}/cognates/pricing.md"))
        self.write("list.json", "{}")
        self.write("bad.json", '[{"nam": 1}]')
        self.assertIn("JSON list", self.ac("new", "--from", "bad.json", code=1))

    def test_uncovered_and_suggest(self):
        self.write("py/shop/loose.py", "def f():\n    pass\n")
        self.assertIn("py/shop/loose.py", self.ac("check"))
        self.write("README.md", "# Shop\n\n## Loyalty points\n\n- Imports [CSV](x.csv) orders\n\n```\n# not a heading\n```\n")
        self.write("LICENSE.md", "# Terms\n")
        got = json.loads(self.ac("suggest", "--json"))
        self.assertEqual([d["path"] for d in got["documents"]], ["README.md"])
        self.assertEqual(got["documents"][0]["headings"], ["Shop", "Loyalty points"])
        self.assertEqual(got["documents"][0]["points"], ["Imports CSV orders"])
        self.assertIn("Loyalty points", self.ac("suggest"))
        near = json.loads(self.ac("suggest", "--json", "--within", "py/**"))
        self.assertTrue(near["clusters"] and all(g.startswith("py/") for r in near["clusters"] for g in r["globs"]))
        out = got["clusters"]
        flat = [g for r in out for g in r["globs"]]
        self.assertTrue(any(g.startswith("rs/src/store") for g in flat))
        self.assertFalse(any("Tests" in g for g in flat))

    def test_refusals(self):
        self.ac("new", "Bad Name", "--summary", "x", code=1)
        self.ac("new", "orders", "--summary", "x", code=1)
        self.ac("new", "nobody/part", "--summary", "x", code=1)
        self.ac("new", "--summary", "x", code=1)
        self.ac("start", "--task", "x", code=1)
        self.ac("start", "--task", "x", "--seed", "nobody", code=1)
        self.ac("conclude", "--done", code=1)
        self.ac("start", "--task", "x", "--seed", "orders")
        self.ac("start", "--task", "y", "--seed", "orders")
        self.assertIn("several", self.ac("conclude", "--done", code=1))

    def test_line_endings_and_bom(self):
        rel = f"{HOME}/cognates/orders.md"
        self.write(rel, "\ufeff" + self.read(rel).replace("\n", "\r\n"))
        self.assertIn("consistent", self.ac("refresh"))


class Empty(Sandbox):
    def test_repo_without_commits_or_code(self):
        ac = AC / "agentcontext.py"
        self.assertIn("Run `agentcontext.py init`", self.run_script(ac, "check", code=1))
        self.run_script(ac, "init")
        self.run_script(ac, "suggest")
        self.run_script(ac, "refresh")
        self.write("a.py", "def f(): pass\n")
        self.run_script(ac, "new", "one", "--summary", "s", "--files", "a.py")
        self.run_script(ac, "start", "--task", "t", "--seed", "one")
        self.write("a.py", "def g(): pass\n")
        self.assertIn("expected, and involved: one", self.run_script(ac, "conclude", "--done", "--unchanged", "one"))

    def test_frontmatter(self):
        meta, body, bad = parse_frontmatter('---\nname: a\nsummary: "x: y"\ntags: [a, "b c"]\nfiles:\n  - "**/*.py"\n---\nB')
        self.assertEqual(meta, {"name": "a", "summary": "x: y", "tags": ["a", "b c"], "files": ["**/*.py"]})
        self.assertEqual((body, bad), ("B", []))


if __name__ == "__main__":
    unittest.main()
