import json
import sys
import unittest

from helpers import AC, Sandbox
from acx import blast, graph
from acx.braces import extract
from acx.lexer import lex


class Polyglot(Sandbox):
    fixture = "polyglot"

    def setUp(self):
        super().setUp()
        self.g = graph.load_graph(str(self.root))

    def node(self, q):
        hits = blast.find_symbols(self.g, q)
        self.assertEqual(len(hits), 1, f"{q}: {hits}")
        return hits[0]

    def assertEdge(self, a, b, kind=None, floor=0.7):
        e = self.g.out[self.node(a)].get(self.node(b))
        self.assertIsNotNone(e, f"no edge {a} -> {b}")
        self.assertGreaterEqual(e[1], floor)
        if kind:
            self.assertEqual(e[0], kind)

    def test_edges(self):
        for a, b, kind in [
            # C#: interface call, inferred `var` type, extension method, static, partial #if
            ("OrderService.SubmitAsync", "IOrderRepository.SaveAsync", "call"),
            ("OrderService.SubmitAsync", "Order.MarkSubmitted", "call"),
            ("OrderService.Summarise", "StringExtensions.Shout", "call"),
            ("Order.Total", "PriceCalculator.Sum", "call"),
            ("Order.MarkSubmitted", "Order.Describe", "call"),
            ("SqlOrderRepository.SaveAsync", "SqlOrderRepository.Audit", "call"),
            ("IOrderRepository.SaveAsync", "SqlOrderRepository.SaveAsync", "dispatch"),
            ("OrderServiceTests.Totals", "Order.AddLine", "call"),
            ("cs/Orders/Program.cs", "OrderService.SubmitAsync", "call"),
            # Rust: module path, trait object field, impl in another file, macro, crate by name
            ("Engine.update", "normalise", "call"),
            ("Engine.update", "Store.persist", "call"),
            ("Store.read", "MemoryStore.read", "dispatch"),
            ("Engine.update", "log_op", "macro"),
            ("tests::seeds", "MemoryStore.with_seed", "call"),
            ("rs/tests/engine_test.rs::updates", "Engine.update", "call"),
            # Python: aliased import, module attribute in nested function, property on a temporary
            ("Checkout.__init__", "VatRule", "new"),
            ("Checkout.total", "with_vat", "call"),
            ("Checkout.total", "Rule.adjust", "call"),
            ("TestCheckout.test_label", "Checkout.label", "attr"),
            ("quick_total", "Checkout.total", "call"),
            ("py/shop/modern.py::route", "quick_total", "call"),  # syntax newer than 3.9
            # TypeScript: tsconfig alias, barrel, rename, inferred const, JSX, template hole
            ("ts/src/components/UserCard.tsx::UserCard", "ApiClient.fetchUser", "call"),
            ("Avatar", "formatName", "call"),
            ("ts/src/components/UserCard.tsx::UserCard", "Avatar", "new"),
            ("ApiClient.fetchUser", "encodeId", "call"),
            ("ApiClient.fetchUser", "Transport.send", "call"),
            ("UserCard.fetches", "ApiClient.fetchUser", "call"),
        ]:
            with self.subTest(f"{a} -> {b}"):
                self.assertEdge(a, b, kind)

    def test_suite_title_does_not_shadow_import(self):
        self.assertEdge("UserCard.renders", "ts/src/components/UserCard.tsx::UserCard")

    def test_impact_crosses_interface_but_not_to_sibling_implementation(self):
        res = blast.blast(self.g, [self.node("SqlOrderRepository.SaveAsync")])
        ids = " ".join(r["id"] for r in res["impacted"])
        self.assertIn("OrderService.SubmitAsync", ids)
        self.assertNotIn("MemoryOrderRepository", ids)
        self.assertTrue(any("Submit_marks_order" in r["id"] for r in res["tests"]))

    def test_diff_picks_the_changed_method_only(self):
        p = "py/shop/pricing.py"
        self.write(p, self.read(p).replace("return amount * (1 + VAT)", "return round(amount * (1 + VAT), 2)"))
        self.write("notes.txt", "hello")
        self.write("py/shop/extra.py", "def added():\n    return 1\n")
        ids, other = blast.diff_targets(graph.load_graph(str(self.root)), str(self.root), "HEAD")
        self.assertEqual([i for i in ids if "extra" not in i], [p + "::with_vat"])
        self.assertIn("py/shop/extra.py::added", ids)
        self.assertEqual([o for o in other if not o.startswith(".claude")], ["notes.txt"])

    def test_cache_follows_edits_and_deletions(self):
        self.write("py/shop/pricing.py", "def renamed():\n    pass\n")
        (self.root / "py/shop/modern.py").unlink()
        g = graph.load_graph(str(self.root))
        self.assertTrue(blast.find_symbols(g, "renamed"))
        self.assertFalse(blast.find_symbols(g, "with_vat"))
        self.assertNotIn("py/shop/modern.py", g.nodes)
        self.assertEqual(self.git("status", "--porcelain", ".claude"), "")  # cache ignores itself

    def test_cli(self):
        s = AC / "blast_radius.py"
        self.assertIn("SubmitAsync", self.run_script(s, "impact", "Order.MarkSubmitted"))
        self.assertIn("Transport.send", self.run_script(s, "deps", "ts/src/lib/client.ts:17"))
        old = sys.version_info < (3, 10)  # modern.py uses match statements
        self.assertEqual("modern.py" in self.run_script(s, "stats"), old)
        json.loads(self.run_script(s, "impact", "normalise", "--json"))
        self.run_script(s, "impact", "NoSuchThing", code=1)
        self.assertIn("cannot diff", self.run_script(s, "impact", "--diff", "nope", code=1))
        self.assertIn("SubmitAsync", self.run_script(s, "find", "Submit", cwd=self.root / "cs"))


class Parsing(unittest.TestCase):
    def quals(self, src, lang, path):
        return {s.qual: s for s in extract(path, src, lang).symbols}

    def test_strings_do_not_unbalance_code(self):
        cases = {
            "csharp": ['var a = @"C:\\";', 'var a = $"{x:N2} {{ {F("}")}";', 'var a = $$"""{ {{x}} }""";',
                       "var a = '\"';", 'var a = @$"{x}"" }";', 'var a = """a "quoted" }""";'],
            "rust": ['let a = r##"}"#"##;', "let a = '\\'';", "let a: &'static str = \"}\";", "let a = b'{';",
                     "/* outer /* inner } */ } */"],
            "ts": ["const a = /[/}]\\/{/g", "const a = `x${ {b: `}`}.b }}`", "const a = 'it\\'s }'", "// }"],
        }
        for lang, lines in cases.items():
            for line in lines:
                with self.subTest(line):
                    toks = [t.text for t in lex(line + "\n END", lang) if t.kind != "str"]
                    self.assertEqual(toks[-1], "END")
                    for o, c in ("{}", "()"):
                        self.assertEqual(toks.count(o), toks.count(c), toks)

    def test_typescript_without_semicolons(self):
        q = self.quals("type A = { a: 1 }\n  | string\nexport const b = 1\nlet c: () => void = () => {}\n"
                       "function d(x: { y: number }): { z: number } {\n  return { z: e(x) }\n}\n"
                       "abstract class F<T extends object = {}> {\n  #p = 1\n  static async g?(): Promise<void>\n"
                       "  get h() { return this.#p }\n  i = async <U,>(u: U) => { j(u) }\n}\nconst k = 2\n", "ts", "a.ts")
        self.assertLessEqual({"A", "b", "c", "d", "F", "F.g", "F.h", "F.i", "k"}, set(q))
        self.assertEqual((q["d"].line, q["d"].end), (5, 7))
        self.assertEqual(q["F.i"].kind, "method")

    def test_csharp_members(self):
        q = self.quals("namespace N { [A(1)] public sealed partial class C<T> : B<T>, I where T : new() {\n"
                       "public C(int x) : base(x) { }\npublic static implicit operator int(C<T> c) => 1;\n"
                       "public (int a, string b) M<U>(Func<int, (int, int)> f) where U : class { return (1, \"\"); }\n"
                       "public int this[int i] => i;\npublic event Action E;\nvoid I.X() { }\n"
                       "public Dictionary<string, List<int>> P { get; set; } = new();\n~C() { }\n"
                       "enum K { One, Two }\n} }", "csharp", "a.cs")
        self.assertLessEqual({"C", "C.C", "C.M", "C.this[]", "C.X", "C.P", "C.K", "C.operator"}, set(q))
        self.assertEqual(q["C"].bases, ["B", "I"])
        self.assertEqual(q["C"].ns, "N")

    def test_rust_items(self):
        q = self.quals("impl<T: Fn(u8) -> u8> Tr<T> for a::Foo<T> where T: Copy { const K: u8 = 1; type O = u8;\n"
                       "fn f<'a>(&'a self) -> Result<(), E> { Ok(()) } }\npub(crate) const fn g() {}\n"
                       "pub trait Tr<T>: Send { fn f(&self); }\nmod m { pub struct S(u8); }\n"
                       "extern \"C\" fn h() {}\nenum E { A { x: u8 }, B }\n", "rust", "src/a.rs")
        self.assertLessEqual({"Foo", "Foo.f", "g", "Tr", "Tr.f", "S", "h", "E"}, set(q))
        self.assertEqual(q["Foo"].bases, ["Tr"])
        self.assertEqual(q["S"].ns, "m")

    def test_truncated_and_odd_input_is_survivable(self):
        for lang, path in (("csharp", "a.cs"), ("rust", "a.rs"), ("ts", "a.ts")):
            src = "class A { void f( { foo(\"x\n `${ } ] ) fn impl for use :: < < export default @ = => " * 3
            for cut in range(0, len(src), 3):
                extract(path, src[:cut], lang)

    def test_globs(self):
        for path, pat, want in [("src/a/b.ts", "src/**", 1), ("src/a/b.ts", "src/*", 1), ("src/a.ts", "src/*.ts", 1),
                                ("src/x/a.ts", "src/*.ts", 0), ("src/x/a.ts", "**/a.ts", 1), ("a.ts", "**/a.ts", 1),
                                ("srcs/a.ts", "src", 0), ("src/a.ts", "./src/", 1), ("src/a.tsx", "src/a.ts", 0)]:
            self.assertEqual(graph.glob_match(path, pat), bool(want), (path, pat))


if __name__ == "__main__":
    unittest.main()
