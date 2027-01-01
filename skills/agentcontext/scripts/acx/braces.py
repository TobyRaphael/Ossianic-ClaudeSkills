"""Symbol and reference extraction for C#, Rust and TypeScript/JavaScript.

These are tolerant declaration parsers, not compilers: they recognise the
declaration grammar well enough to get types, methods, bases, fields and calls,
and skip whatever they do not understand rather than failing. Resolution of
references to definitions happens later, in graph.py.
"""
from __future__ import annotations

from typing import List, Optional

from .lexer import Tok, lex, match_brackets
from .model import FileInfo, Symbol, is_test_path

CS_KW = set("""abstract as base bool break byte case catch char checked class const continue
decimal default delegate do double else enum event explicit extern false finally fixed float for
foreach goto if implicit in int interface internal is lock long namespace new null object operator
out override params private protected public readonly ref return sbyte sealed short sizeof stackalloc
static string struct switch this throw true try typeof uint ulong unchecked unsafe ushort using
virtual void volatile while await async var when where yield nameof not and or with get set init
dynamic nint nuint record partial required""".split())
RS_KW = set("""as async await break const continue crate dyn else enum extern false fn for if impl in
let loop match mod move mut pub ref return self Self static struct super trait true type unsafe use
where while bool char str u8 u16 u32 u64 u128 usize i8 i16 i32 i64 i128 isize f32 f64 Some None Ok
Err""".split())
TS_KW = set("""abstract any as async await boolean break case catch class const continue debugger
declare default delete do else enum export extends false finally for from function get if implements
import in infer instanceof interface is keyof let module namespace never new null number object of
out override private protected public readonly require return satisfies set static string super
switch symbol this throw true try type typeof undefined unique unknown var void while with
yield""".split())
KEYWORDS = {"csharp": CS_KW, "rust": RS_KW, "ts": TS_KW}
SEPS = {".", "?.", "::"}
SELF = {"csharp": {"this": "this", "base": "super"},
        "rust": {"self": "this", "Self": "this"},
        "ts": {"this": "this", "super": "super"}}


class Base:
    lang = ""

    def __init__(self, path: str, src: str):
        self.path = path
        self.t: List[Tok] = lex(src, self.lang)
        self.m = match_brackets(self.t)
        self.n = len(self.t)
        self.kw = KEYWORDS[self.lang]
        self.info = FileInfo(path=path, lang=self.lang)
        self.test_file = is_test_path(path)
        self.module = self.add("", "module", 1, src.count("\n") + 1, None)

    # -- helpers -----------------------------------------------------------
    def tx(self, i: int) -> str:
        return self.t[i].text if 0 <= i < self.n and self.t[i].kind != "str" else ""

    def is_id(self, i: int) -> bool:
        return 0 <= i < self.n and self.t[i].kind == "id"

    def ln(self, i: int) -> int:
        if not self.t:
            return 1
        return self.t[max(0, min(i, self.n - 1))].line

    def close(self, i: int) -> int:
        """Index just past the bracket group opening at i."""
        return self.m[i] + 1 if self.m[i] >= 0 else i + 1

    def angles(self, i: int) -> int:
        """If a generic argument list opens at i, index just past it, else i."""
        if self.tx(i) != "<":
            return i
        depth, j = 0, i
        while j < self.n:
            x = self.tx(j)
            if x == "<":
                depth += 1
            elif x == ">":
                depth -= 1
                if depth == 0:
                    return j + 1
            elif x in ("(", "[") or (x == "{" and self.lang != "csharp"):
                j = self.close(j)
                continue
            elif x in (";", "}", ")", "]", "&&", "||", "{", "=="):
                return i
            j += 1
        return i

    def add(self, name: str, kind: str, a: int, b: int, parent: Optional[Symbol],
            ns: str = "", test: bool = False) -> Symbol:
        qual = f"{parent.qual}.{name}" if parent is not None and parent.qual else name
        s = Symbol(name=name, qual=qual, kind=kind, line=a, end=b,
                   parent=parent.qual if parent is not None else "", ns=ns,
                   test=test or (parent.test if parent is not None else False))
        self.info.symbols.append(s)
        return s

    # -- references --------------------------------------------------------
    def receiver(self, k: int) -> Optional[str]:
        """Dotted receiver of the name at token k: None if bare, '?' if it is
        an expression we cannot name."""
        if self.tx(k - 1) not in SEPS:
            return None
        parts: List[str] = []
        j = k - 2
        while True:
            while self.tx(j) in ("!", "?"):
                j -= 1
            if self.lang == "rust" and self.tx(j) == ">":  # Foo::<T>::new()
                depth = 0
                while j >= 0:
                    depth += {">": 1, "<": -1}.get(self.tx(j), 0)
                    j -= 1
                    if depth == 0:
                        break
                if self.tx(j) == "::":
                    j -= 1
            if self.tx(j) == ")" and self.m[j] >= 0 and self.is_id(self.m[j] - 1) \
                    and self.tx(self.m[j] - 2) == "new":  # new Foo(..).Bar()
                parts.append(self.t[self.m[j] - 1].text)
                break
            if not self.is_id(j) or len(parts) > 4:
                return "?"
            parts.append(SELF[self.lang].get(self.t[j].text, self.t[j].text))
            if self.tx(j - 1) in SEPS:
                j -= 2
                continue
            break
        return ".".join(reversed(parts))

    def refs(self, a: int, b: int, owner: Symbol) -> None:
        """Record every reference in tokens [a, b) against owner."""
        lang, kw = self.lang, self.kw
        b = min(b, self.n)
        for k in range(a, b):
            tok = self.t[k]
            if tok.kind != "id":
                continue
            name, nx, pv = tok.text, self.tx(k + 1), self.tx(k - 1)
            if name in kw and pv not in SEPS:
                if name == "super" and nx == "(" and lang == "ts":
                    owner.ref("super", "", None, tok.line)
                continue
            after = k + 1
            if nx == "<":
                after = self.angles(k + 1)
            elif nx == "::" and self.tx(k + 2) == "<":
                after = self.angles(k + 2)
            elif nx == "?." and self.tx(k + 2) == "(":
                after = k + 2
            elif nx == "!" and self.tx(k + 2) in ("(", "[", "{") and lang == "rust":
                owner.ref("macro", name, None, tok.line)
                continue
            recv = self.receiver(k)
            if self.tx(after) == "(":
                back = k - 1
                while self.tx(back) in SEPS and self.is_id(back - 1):
                    back -= 2
                kind = "new" if self.tx(back) == "new" else "call"
                owner.ref(kind, name, None if kind == "new" else recv, tok.line)
            elif pv == "new" or (lang == "ts" and pv == "<" and not self.is_id(k - 2)
                                 and (name[0].isupper() or nx == ".")):
                owner.ref("new", name, None, tok.line)
            elif recv is not None:
                owner.ref("attr", name, recv, tok.line)
            elif name[0].isupper():
                owner.ref("type", name, None, tok.line)
            elif nx not in (":", "=") or lang == "csharp":
                owner.ref("name", name, None, tok.line)
            self._infer(k, b, owner)

    def _infer(self, k: int, b: int, owner: Symbol) -> None:
        """Cheap local typing: which names hold instances of which types."""
        lang, name, nx = self.lang, self.t[k].text, self.tx(k + 1)
        if nx == "=":
            called = self.called(k + 2, b)
            if called:
                owner.var(name, [called])
        if lang == "csharp":
            # Type name [= ; , ) in]
            j = self.angles(k + 1)
            while self.tx(j) in ("?", "[", "]"):
                j += 1
            if name[0].isupper() and self.is_id(j) and self.tx(j) not in self.kw \
                    and self.tx(j + 1) in ("=", ";", ",", ")", "in", "{", "=>"):
                owner.var(self.t[j].text, self.type_names(k, j))
            if nx == "=" and self.tx(k + 2) == "new" and self.is_id(k + 3):
                owner.var(name, self.type_names(k + 3, k + 4))
            return
        if nx == ":" or (nx in ("?", "!") and self.tx(k + 2) == ":"):
            start = k + (2 if nx == ":" else 3)
            end = self.type_end(start, b)
            owner.var(name, self.type_names(start, end))
        elif nx == "=" and self.tx(k + 2) == "new" and self.is_id(k + 3):
            owner.var(name, self.type_names(k + 3, k + 4))
        elif nx == "=" and lang == "rust" and self.is_id(k + 2) and self.t[k + 2].text[0].isupper() \
                and self.tx(k + 3) in ("::", "{", "("):
            owner.var(name, [self.t[k + 2].text])

    PASS_THROUGH = {"ConfigureAwait", "unwrap", "expect", "await", "clone", "unwrap_or_default"}

    def called(self, i: int, b: int) -> str:
        """'fn:a.b' if the expression at i is just a call to a.b(...)."""
        i += self.tx(i) == "await"
        parts: List[str] = []
        while self.is_id(i) and i < b:
            word = self.t[i].text
            if word in self.kw and word not in SELF[self.lang]:
                return ""
            parts.append(SELF[self.lang].get(word, word))
            j = self.angles(i + 1)
            if self.tx(j) == "(":
                j = self.close(j)
                while self.tx(j) in ("?", "!"):
                    j += 1
                if self.tx(j) in SEPS and self.tx(j + 1) not in self.PASS_THROUGH:
                    return ""
                if self.lang == "rust" and len(parts) > 1 and parts[-2][:1].isupper():
                    return ""  # Foo::new() is handled as a construction
                return "fn:" + ".".join(parts)
            if self.tx(j) not in SEPS:
                return ""
            i = j + 1
        return ""

    def type_end(self, i: int, b: int) -> int:
        """End of a type annotation starting at i."""
        while i < b:
            x = self.tx(i)
            if x in ("(", "[") or (x == "{" and self.lang == "ts"):
                i = self.close(i)
            elif x == "<":
                j = self.angles(i)
                i = j if j > i else i + 1
            elif x in (",", ")", "=", ";", "{", "}", "]", "=>"):
                break
            else:
                i += 1
        return min(i, b)

    def type_names(self, a: int, b: int) -> List[str]:
        """Capitalised identifiers in a type expression, outermost first. The
        resolver picks the first that is a type in this repo, which sees through
        wrappers such as Task<>, Arc<> and Promise<>."""
        out: List[str] = []
        for i in range(a, min(b, self.n)):
            if self.is_id(i) and self.t[i].text[0].isupper() and self.t[i].text not in out:
                out.append(self.t[i].text)
        return out[:6]

    def expr_end(self, i: int, end: int) -> int:
        """Index of the ';' ending the statement at i (or end)."""
        while i < end:
            x = self.tx(i)
            if x == ";":
                return i
            i = self.close(i) if x in ("(", "[", "{") else i + 1
        return end


class CSharp(Base):
    lang = "csharp"
    MODS = set("""public private protected internal static abstract sealed virtual override async
    partial readonly extern unsafe new required volatile const ref fixed event implicit explicit
    file""".split())
    TEST_ATTRS = {"Fact", "Theory", "Test", "TestCase", "TestMethod", "DataTestMethod",
                  "TestCaseSource", "Property"}

    def parse(self) -> FileInfo:
        self.region(0, self.n, None, "")
        return self.info

    def region(self, i: int, end: int, typ: Optional[Symbol], ns: str) -> None:
        while i < end:
            nxt = self.member(i, end, typ, ns)
            if isinstance(nxt, tuple):  # file-scoped namespace
                ns, i = nxt
            else:
                i = nxt if nxt > i else i + 1

    def member(self, i: int, end: int, typ: Optional[Symbol], ns: str):
        t0 = i
        attrs: List[str] = []
        while self.tx(i) == "[":
            stop = self.close(i)
            attrs += [self.t[k].text for k in range(i, min(stop, self.n)) if self.is_id(k)]
            self.refs(i, stop, typ or self.module)
            i = stop
        while self.tx(i) in self.MODS and i < end:
            i += 1
        x = self.tx(i)
        if x in (";", "}", ""):
            return i + 1
        if typ is None:
            if x == "global" and self.tx(i + 1) == "using":
                i, x = i + 1, "using"
            if x == "using" and self.tx(i + 1) not in ("(", "var"):
                stop = self.expr_end(i, end)
                words = [self.t[k].text for k in range(i + 1, stop)
                         if self.is_id(k) and self.t[k].text != "static"]
                alias = words.pop(0) if self.tx(i + 2) == "=" and words else ""
                glob = self.tx(i - 1) == "global"
                self.info.imports.append({"module": ".".join(words), "alias": alias,
                                          "names": [], "line": self.ln(i), "global": glob,
                                          "static": self.tx(i + 1) == "static"})
                return stop + 1
            if x == "extern":
                return self.expr_end(i, end) + 1
            if x == "namespace":
                j, words = i + 1, []
                while self.is_id(j) or self.tx(j) == ".":
                    if self.is_id(j):
                        words.append(self.t[j].text)
                    j += 1
                name = ".".join([ns] * bool(ns) + words)
                if self.tx(j) == "{":
                    self.region(j + 1, self.close(j) - 1, None, name)
                    return self.close(j)
                return (name, j + 1)
        if x in ("class", "struct", "interface", "enum") or \
                (x == "record" and self.is_id(i + 1) and self.tx(i + 2) in
                 ("(", "{", ";", ":", "<") or x == "record" and self.tx(i + 1) in ("class", "struct")):
            return self.type_decl(i, end, typ, ns)
        if x == "delegate" and self.tx(i + 1) != "*":
            stop = self.expr_end(i, end)
            for k in range(i + 1, stop):
                if self.tx(k) == "(" and self.is_id(k - 1):
                    s = self.add(self.t[k - 1].text, "type", self.ln(t0), self.ln(stop), typ, ns)
                    self.refs(i + 1, stop, s)
                    break
            return stop + 1
        return self.func_or_field(t0, i, end, typ, ns, attrs)

    def type_decl(self, i: int, end: int, typ: Optional[Symbol], ns: str) -> int:
        kw = self.tx(i)
        if kw == "record" and self.tx(i + 1) in ("class", "struct"):
            i += 1
        name_i = i + 1
        if not self.is_id(name_i):
            return i + 1
        kind = {"interface": "interface", "enum": "enum"}.get(kw, "class")
        s = self.add(self.t[name_i].text, kind, self.ln(i), self.ln(i), typ, ns)
        j = self.angles(name_i + 1)
        if self.tx(j) == "(":  # primary constructor: parameters act as fields
            self.refs(j, self.close(j), s)
            j = self.close(j)
        if self.tx(j) == ":":
            j += 1
            depth_start = j
            while j < end and self.tx(j) not in ("{", ";", "where"):
                if self.is_id(j) and self.tx(j + 1) != ".":
                    s.bases.append(self.t[j].text)
                    k = self.angles(j + 1)
                    j = self.close(k) if self.tx(k) == "(" else k
                    continue
                j += 1
            self.refs(depth_start, j, s)
        while j < end and self.tx(j) not in ("{", ";"):
            j += 1
        if self.tx(j) == "{":
            stop = self.close(j)
            s.end = self.ln(stop - 1)
            if kind != "enum":
                self.region(j + 1, stop - 1, s, ns)
            return stop
        s.end = self.ln(j)
        return j + 1

    def func_or_field(self, t0: int, i: int, end: int, typ: Optional[Symbol], ns: str,
                      attrs: List[str]) -> int:
        j, name_i, first = i, -1, i
        test = bool(self.TEST_ATTRS.intersection(attrs))
        while j < end:
            x = self.tx(j)
            if x == "operator":
                while j < end and self.tx(j) != "(":
                    j += 1
                name_i = -2
                break
            if x == "(":
                prev = j - 1
                if self.tx(prev) == ">":  # generic method: walk back over <T>
                    depth = 0
                    while prev > first:
                        depth += {">": 1, "<": -1}.get(self.tx(prev), 0)
                        prev -= 1
                        if depth == 0:
                            break
                if self.is_id(prev) and prev >= first and self.t[prev].text not in \
                        (self.kw - {"get", "set", "init", "with", "when", "not", "and", "or"}):
                    name_i = prev
                    break
                j = self.close(j)
                continue
            if x == "[":
                j = self.close(j)
                continue
            if x == "<":
                k = self.angles(j)
                j = k if k > j else j + 1
                continue
            if x in ("{", ";", "=", "=>", "}"):
                break
            j += 1
        x = self.tx(j)
        # Top-level statements (Program.cs) are not declarations.
        if typ is None:
            after = self.close(j) if x == "(" else j
            local = x == "(" and name_i > first and self.tx(name_i - 1) not in ("", ".", "=") \
                and self.tx(first) not in ("await", "return", "if", "for", "foreach", "while",
                                           "switch", "using", "lock", "throw", "try") \
                and self.tx(after) in ("{", "=>", "where")
            if not local:
                stop = self.expr_end(first, end)
                self.refs(first, stop, self.module)
                return stop + 1
        if x == "(":
            name = self.t[name_i].text if name_i >= 0 else "operator"
            after = self.close(j)
            s = self.add(name, "method" if typ else "function", self.ln(t0), self.ln(j), typ, ns, test)
            s.ext = self.tx(j + 1) == "this"
            k = after
            while k < end and self.tx(k) not in ("{", ";", "=>"):
                if self.tx(k) == "base" and self.tx(k + 1) == "(":
                    s.ref("super", "", None, self.ln(k))
                k = self.close(k) if self.tx(k) in ("(", "[") else k + 1
            stop = self.close(k) if self.tx(k) == "{" else self.expr_end(k, end) + 1
            sig_end = name_i if name_i >= 0 else j
            s.ret = self.type_names(first, sig_end)
            self.refs(first, sig_end, s)
            self.refs(j, stop, s)
            s.end = self.ln(stop - 1)
            return stop
        if x in ("{", "=>") and typ is not None and j > first:
            indexer = self.tx(j - 1) == "]"
            name = "this[]" if indexer else self.tx(j - 1)
            s = self.add(name, "property", self.ln(t0), self.ln(j), typ, ns)
            typ.var(name, self.type_names(first, j - 1))
            stop = self.close(j) if x == "{" else self.expr_end(j, end) + 1
            if x == "{" and self.tx(stop) == "=":
                stop = self.expr_end(stop, end) + 1
            self.refs(first, j - 1, s)
            self.refs(j, stop, s)
            s.end = self.ln(stop - 1)
            return stop
        stop = self.expr_end(j, end)
        owner = typ or self.module
        self.refs(first, stop, owner)
        return stop + 1


class Rust(Base):
    lang = "rust"

    def parse(self) -> FileInfo:
        self.region(0, self.n, None, "", self.test_file)
        return self.info

    def region(self, i: int, end: int, typ: Optional[Symbol], ns: str, test: bool) -> None:
        attrs: List[str] = []
        start = i
        while i < end:
            x = self.tx(i)
            if x == "#":
                j = i + 1 + (self.tx(i + 1) == "!")
                if self.tx(j) == "[":
                    stop = self.close(j)
                    attrs += [self.t[k].text for k in range(j, min(stop, self.n)) if self.is_id(k)]
                    i = stop
                    continue
            if x == "pub":
                i = self.close(i + 1) if self.tx(i + 1) == "(" else i + 1
                continue
            if x in ("async", "unsafe", "default") or (x == "const" and self.tx(i + 1) in
                                                       ("fn", "unsafe", "async")):
                i += 1
                continue
            if x == "extern":
                i += 2 if i + 1 < self.n and self.t[i + 1].kind == "str" else 1
                if self.tx(i) == "crate":
                    i = self.expr_end(i, end) + 1
                continue
            is_test = test or ("test" in attrs and "not" not in attrs) or "rstest" in attrs
            nxt = self.item(x, i, end, typ, ns, is_test, start)
            attrs, i = [], (nxt if nxt > i else i + 1)
            start = i

    def item(self, x: str, i: int, end: int, typ: Optional[Symbol], ns: str, test: bool,
             start: int) -> int:
        nm = self.t[i + 1].text if self.is_id(i + 1) else ""
        if x == "use":
            stop = self.expr_end(i, end)
            self.use_tree(i + 1, stop, [], self.ln(i), self.tx(i - 1) == "pub"
                          or (self.tx(i - 1) == ")" and self.tx(self.m[i - 1] - 1) == "pub"), ns)
            return stop + 1
        if x == "mod" and nm:
            if self.tx(i + 2) == "{":
                stop = self.close(i + 2)
                self.region(i + 3, stop - 1, None, f"{ns}::{nm}" if ns else nm, test)
                return stop
            self.info.imports.append({"module": nm, "alias": "", "names": [], "mod": True,
                                      "line": self.ln(i)})
            return i + 3
        if x in ("struct", "enum", "union", "trait") and nm and (x != "union" or
                                                                 self.tx(i + 2) in ("{", "<")):
            kind = {"trait": "interface", "enum": "enum"}.get(x, "class")
            s = self.add(nm, kind, self.ln(start), self.ln(i), typ, ns, test)
            j = self.angles(i + 2)
            body = j
            while j < end and self.tx(j) not in ("{", ";"):
                j = self.close(j) if self.tx(j) in ("(", "[") else j + 1
            if x == "trait":
                if self.tx(body) == ":":
                    s.bases = self.type_names(body, j)
                self.refs(body, j, s)
                if self.tx(j) == "{":
                    self.region(j + 1, self.close(j) - 1, s, ns, test)
            else:
                self.refs(i + 2, self.close(j) if self.tx(j) == "{" else j, s)
            stop = self.close(j) if self.tx(j) == "{" else j + 1
            s.end = self.ln(stop - 1)
            return stop
        if x == "impl":
            return self.impl(i, end, ns, test)
        if x == "fn" and nm:
            s = self.add(nm, "method" if typ else "function", self.ln(start), self.ln(i), typ, ns, test)
            j = self.angles(i + 2)
            sig = i + 2
            while j < end and self.tx(j) not in ("{", ";"):
                j = self.close(j) if self.tx(j) in ("(", "[") else j + 1
            stop = self.close(j) if self.tx(j) == "{" else j + 1
            params = self.close(sig) if self.tx(sig) == "(" else self.close(self.angles(sig))
            if self.tx(params) == "->":
                names = self.type_names(params + 1, j)
                s.ret = [typ.name if n == "Self" and typ else n for n in names]
            self.refs(sig, stop, s)
            s.end = self.ln(stop - 1)
            return stop
        if x in ("const", "static", "type"):
            j = i + 1 + (self.tx(i + 1) == "mut")
            stop = self.expr_end(i, end)
            if self.is_id(j) and typ is None:
                s = self.add(self.t[j].text, "type" if x == "type" else "const", self.ln(start),
                             self.ln(stop), typ, ns, test)
                self.refs(j + 1, stop, s)
                if x != "type" and self.tx(j + 1) == ":":
                    self.module.var(s.name, self.type_names(j + 2, self.type_end(j + 2, stop)))
            else:
                self.refs(j + 1, stop, typ or self.module)
            return stop + 1
        if x == "macro_rules" and self.tx(i + 1) == "!" and self.is_id(i + 2):
            stop = self.close(i + 3)
            s = self.add(self.t[i + 2].text, "macro", self.ln(start), self.ln(stop - 1), None, ns, test)
            self.refs(i + 3, stop, s)
            return stop
        if self.is_id(i) and self.tx(i + 1) == "!":  # item-position macro call
            j = i + 2
            stop = self.close(j) if self.tx(j) in ("(", "[", "{") else j + 1
            self.refs(i, stop, typ or self.module)
            return stop
        return self.close(i) if x in ("(", "[", "{") else i + 1

    def impl(self, i: int, end: int, ns: str, test: bool) -> int:
        j = self.angles(i + 1)
        head, split = j, -1
        while j < end and self.tx(j) not in ("{", ";", "where"):
            if self.tx(j) == "for" and self.tx(j + 1) != "<":
                split = j
            k = self.angles(j) if self.tx(j) == "<" else j
            j = k if k > j else (self.close(j) if self.tx(j) in ("(", "[") else j + 1)
        target = self._path_tail(split + 1 if split >= 0 else head, j)
        trait = self._path_tail(head, split) if split >= 0 else ""
        while j < end and self.tx(j) not in ("{", ";"):
            j += 1
        if self.tx(j) != "{":
            return j + 1
        stop = self.close(j)
        if not target:
            return stop
        # An impl is a fragment of its type, which may live in another file.
        s = self.add(target, "impl", self.ln(i), self.ln(stop - 1), None, ns, test)
        s.bases = [trait] if trait else []
        self.refs(head, j, s)
        self.region(j + 1, stop - 1, s, ns, test)
        return stop

    def _path_tail(self, a: int, b: int) -> str:
        """Last segment of the first path in [a, b): `&mut x::Foo<T>` -> Foo."""
        name, i = "", a
        while i < b:
            if self.is_id(i) and self.t[i].text not in ("mut", "dyn", "const"):
                name = self.t[i].text
                if self.tx(i + 1) != "::" or self.tx(i + 2) == "<":
                    return name
            i += 1
        return name

    def use_tree(self, a: int, b: int, prefix: List[str], line: int, pub: bool, ns: str) -> None:
        path, i = list(prefix), a
        while i < b:
            x = self.tx(i)
            if x == "{":
                stop, j, k = self.close(i) - 1, i + 1, i + 1
                while k <= stop:
                    if k == stop or self.tx(k) == ",":
                        if k > j:
                            self.use_tree(j, k, path, line, pub, ns)
                        j = k + 1
                    k = self.close(k) if k < stop and self.tx(k) == "{" else k + 1
                return
            if x == "*":
                self._use(path, "*", "", line, pub, ns)
                return
            if x == "as":
                self._use(path[:-1], path[-1] if path else "", self.tx(i + 1), line, pub, ns)
                return
            if self.is_id(i):
                path.append(self.t[i].text)
            i += 1
        if path[-1:] == ["self"]:
            path.pop()
        if path:
            self._use(path[:-1], path[-1], "", line, pub, ns)

    def _use(self, path: List[str], name: str, alias: str, line: int, pub: bool, ns: str) -> None:
        self.info.imports.append({"module": "::".join(path), "names": [[name, alias or name]],
                                  "alias": "", "line": line, "reexport": pub, "ns": ns})


class TypeScript(Base):
    lang = "ts"
    MODS = {"public", "private", "protected", "static", "readonly", "abstract", "override",
            "async", "declare", "accessor", "get", "set"}
    STMT = set("""export import const let var function class interface type enum abstract async
    declare namespace return if for while switch try throw module do break continue""".split())
    SUITE = {"describe", "context", "suite"}
    CASE = {"it", "test", "specify", "bench"}
    CONT = {"extends", "implements", "instanceof", "in", "of", "as", "satisfies", "is", "keyof", "typeof"}

    def parse(self) -> FileInfo:
        self.region(0, self.n, None)
        return self.info

    def asi_end(self, i: int, end: int) -> int:
        """End (exclusive) of the statement at i, honouring missing semicolons."""
        j = i
        while j < end:
            x, tok = self.tx(j), self.t[j]
            if x == ";":
                return j + 1
            if j > i and tok.line > self.t[j - 1].line:
                pt = self.t[j - 1]
                open_ended = pt.kind == "p" and pt.text not in (")", "]", "}", ">", "!") \
                    or (pt.kind == "id" and pt.text in self.CONT)
                starts = tok.kind in ("id", "str", "num") and x not in self.CONT or x in ("@", "}", "#", "[", "{")
                if x in self.STMT and not (pt.kind == "p" and pt.text in ("=", "=>", "(", ",", "|", "&")):
                    return j
                if starts and not open_ended:
                    return j
            j = self.close(j) if x in ("(", "[", "{") else j + 1
        return end

    def region(self, i: int, end: int, parent: Optional[Symbol]) -> None:
        while i < end:
            nxt = self.stmt(i, end, parent)
            i = nxt if nxt > i else i + 1

    def stmt(self, i: int, end: int, parent: Optional[Symbol]) -> int:
        t0, exported, default = i, False, False
        while True:
            x = self.tx(i)
            if x == "@" and self.is_id(i + 1):
                j = i + 2
                while self.tx(j) == "." and self.is_id(j + 1):
                    j += 2
                j = self.close(j) if self.tx(j) == "(" else j
                self.refs(i, j, parent or self.module)
                i = j
            elif x == "export" and i == t0 or (x == "export" and self.tx(i - 1) == ")"):
                exported = True
                if self.tx(i + 1) in ("{", "*") or (self.tx(i + 1) == "type" and self.tx(i + 2) in ("{", "*")):
                    return self.export_from(i + 1, end)
                i += 1
            elif x == "default" and exported:
                default, i = True, i + 1
            elif x in ("declare", "abstract") and self.is_id(i + 1):
                i += 1
            elif x == "async" and self.tx(i + 1) == "function":
                i += 1
            else:
                break
        x = self.tx(i)
        if x == "import" and self.tx(i + 1) not in ("(", "."):
            return self.import_stmt(i, end)
        if x in ("class", "interface") and (self.is_id(i + 1) or default):
            return self.class_decl(t0, i, end, parent, default)
        if x == "enum" or (x == "const" and self.tx(i + 1) == "enum"):
            i += x == "const"
            stop = self.close(i + 2)
            if self.is_id(i + 1):
                self.add(self.t[i + 1].text, "enum", self.ln(t0), self.ln(stop - 1), parent)
            return stop
        if x in ("namespace", "module") and self.t[min(i + 1, self.n - 1)].kind in ("id", "str"):
            j = i + 1
            while j < end and self.tx(j) != "{":
                j += 1
            if j < end:
                self.region(j + 1, self.close(j) - 1, parent)
                return self.close(j)
        if x == "type" and self.is_id(i + 1) and self.tx(i + 2) in ("=", "<"):
            stop = self.asi_end(i, end)
            s = self.add(self.t[i + 1].text, "type", self.ln(t0), self.ln(stop - 1), parent)
            self.refs(i + 2, stop, s)
            return stop
        if x == "function":
            j = i + 1 + (self.tx(i + 1) == "*")
            name = self.t[j].text if self.is_id(j) else "default"
            j = self.angles(j + 1) if self.is_id(j) else j
            if self.tx(j) != "(":
                return j + 1
            s = self.add(name, "function", self.ln(t0), self.ln(j), parent)
            stop = self.after_params(j, end)
            s.ret = self.return_type(j, stop)
            self.refs(j, stop, s)
            s.end = self.ln(stop - 1)
            if default:
                self.info.default = name
            return stop
        if x in ("const", "let", "var"):
            return self.var_decl(t0, i, end, parent)
        if self.is_id(i) and self.t[i].text in self.SUITE | self.CASE:
            stop = self.test_block(i, end, parent)
            if stop:
                return stop
        stop = self.asi_end(i, end)
        if default:
            if self.is_id(i) and stop - i <= 2:
                self.info.default = self.t[i].text
            else:
                s = self.add("default", "function", self.ln(t0), self.ln(stop - 1), parent)
                self.refs(i, stop, s)
                self.info.default = "default"
                return stop
        self.refs(i, stop, parent or self.module)
        return stop

    def after_params(self, j: int, end: int) -> int:
        """Given '(' of a parameter list, index just past the body or signature."""
        k = self.close(j)
        if self.tx(k) == ":":
            k += 1
            expect = True  # a '{' here starts an object type, not the body
            while k < end:
                x = self.tx(k)
                if x == "{" and not expect:
                    break
                if x == ";" or (not expect and self.t[k].line > self.t[k - 1].line and x not in ("|", "&")):
                    return k + (x == ";")
                if x in ("(", "[", "{"):
                    k, expect = self.close(k), False
                    continue
                if x == "<":
                    a = self.angles(k)
                    k, expect = (a if a > k else k + 1), False
                    continue
                expect = x in ("|", "&", "=>", ":", "is", "keyof", "extends", "?")
                k += 1
        if self.tx(k) == "{":
            return self.close(k)
        return k + (self.tx(k) == ";")

    def return_type(self, paren: int, end: int) -> List[str]:
        """Declared return type after a parameter list, or the X in `=> new X(`."""
        if self.tx(paren) != "(":
            return []
        k = self.close(paren)
        if self.tx(k) == ":":
            return self.type_names(k + 1, self.type_end(k + 1, end))
        if self.tx(k) == "=>" and self.tx(k + 1) == "new" and self.is_id(k + 2):
            return [self.t[k + 2].text]
        return []

    def class_decl(self, t0: int, i: int, end: int, parent: Optional[Symbol], default: bool) -> int:
        kind = "interface" if self.tx(i) == "interface" else "class"
        named = self.is_id(i + 1) and self.tx(i + 1) not in ("extends", "implements")
        name = self.t[i + 1].text if named else "default"
        if default:
            self.info.default = name
        s = self.add(name, kind, self.ln(t0), self.ln(i), parent)
        j = self.angles(i + 1 + named)
        head, clause = j, False
        while j < end and self.tx(j) != "{":
            if self.tx(j) in ("extends", "implements", ","):
                clause = True
            elif clause and self.is_id(j):
                while self.tx(j + 1) == "." and self.is_id(j + 2):
                    j += 2
                s.bases.append(self.t[j].text)
                clause = False
            k = self.angles(j) if self.tx(j) == "<" else j
            j = k if k > j else (self.close(j) if self.tx(j) == "(" else j + 1)
        self.refs(head, j, s)
        stop = self.close(j) if j < self.n else j
        s.end = self.ln(stop - 1)
        k = j + 1
        while k < stop - 1:
            nxt = self.class_member(k, stop - 1, s)
            k = nxt if nxt > k else k + 1
        return stop

    def class_member(self, i: int, end: int, cls: Symbol) -> int:
        t0 = i
        while self.tx(i) == "@" and self.is_id(i + 1):
            j = i + 2
            while self.tx(j) == "." and self.is_id(j + 1):
                j += 2
            j = self.close(j) if self.tx(j) == "(" else j
            self.refs(i, j, cls)
            i = j
        while (self.tx(i) in self.MODS and self.tx(i + 1) not in ("(", "=", ":", ";", "?", "!", "<", "}")) \
                or self.tx(i) in ("*", "#"):
            i += 1
        if i >= end or self.tx(i) in (";", ","):
            return i + 1
        if self.tx(i) == "{":  # static block
            self.refs(i, self.close(i), cls)
            return self.close(i)
        if self.tx(i) == "[":
            name, j = "[computed]", self.close(i)
        elif self.t[i].kind in ("id", "str", "num"):
            name, j = self.t[i].text or "[computed]", i + 1
        else:  # call signature or something unexpected
            return self.asi_end(i, end)
        if self.tx(j) in ("?", "!"):
            j += 1
        p = self.angles(j)
        if self.tx(p) == "(":
            s = self.add(name, "method", self.ln(t0), self.ln(p), cls)
            stop = self.after_params(p, end)
            s.ret = self.return_type(p, stop)
            self.refs(p, stop, s)
            s.end = self.ln(stop - 1)
            if name == "constructor":  # parameter properties are fields
                for k in range(p + 1, self.close(p) - 1):
                    if self.tx(k) in ("private", "public", "protected", "readonly") and \
                            self.is_id(k + 1) and self.t[k + 1].text in s.vars:
                        cls.var(self.t[k + 1].text, s.vars[self.t[k + 1].text])
            return stop
        stop = self.asi_end(i, end)
        eq = self.type_end(j + 1, stop) if self.tx(j) == ":" else j
        if self.tx(j) == ":":
            cls.var(name, self.type_names(j + 1, eq))
        elif self.tx(j) == "=" and self.tx(j + 1) == "new" and self.is_id(j + 2):
            cls.var(name, [self.t[j + 2].text])
        if self.tx(eq) == "=" and self.is_callable(eq + 1, stop):
            s = self.add(name, "method", self.ln(t0), self.ln(stop - 1), cls)
            s.ret = self.return_type(self.angles(eq + 1 + (self.tx(eq + 1) == "async")), stop)
            self.refs(j, stop, s)
        else:
            self.refs(j, stop, cls)
        return stop

    def is_callable(self, i: int, end: int) -> bool:
        """Does the initialiser at i create a function (directly or wrapped)?"""
        i += self.tx(i) == "async"
        if self.tx(i) == "function":
            return True
        i = self.angles(i)
        if self.tx(i) == "(":
            k = self.close(i)
            if self.tx(k) == ":":
                k = self.type_end(k + 1, end)
            return self.tx(k) == "=>"
        if self.is_id(i):
            if self.tx(i + 1) == "=>":
                return True
            j = i + 1  # memo(() => ...), React.forwardRef<..>((p, r) => ...)
            while self.tx(j) == "." and self.is_id(j + 1):
                j += 2
            j = self.angles(j)
            if self.tx(j) == "(" and j + 1 < end:
                return self.is_callable(j + 1, self.close(j) - 1)
        return False

    def var_decl(self, t0: int, i: int, end: int, parent: Optional[Symbol]) -> int:
        stop = self.asi_end(i, end)
        if not self.is_id(i + 1):  # destructuring
            owner = parent or self.module
            self.refs(i, stop, owner)
            return stop
        name, j = self.t[i + 1].text, i + 2
        eq = self.type_end(j + 1, stop) if self.tx(j) == ":" else j
        while eq < stop and self.tx(eq) == "=>":  # annotation was a function type
            eq = self.type_end(eq + 1, stop)
        fn = self.tx(eq) == "=" and self.is_callable(eq + 1, stop)
        s = self.add(name, "function" if fn else "const", self.ln(t0), self.ln(stop - 1), parent)
        if fn:
            s.ret = self.return_type(self.angles(eq + 1 + (self.tx(eq + 1) == "async")), stop)
        self.refs(i + 1, stop, s)
        if name in s.vars:
            (parent or self.module).var(name, s.vars[name])
        if self.tx(eq + 1) == "require" and self.tx(eq + 2) == "(" and self.t[eq + 3].kind == "str":
            self.info.symbols.remove(s)
            self.info.imports.append({"module": self.t[eq + 3].text, "alias": name, "names": [],
                                      "line": self.ln(i)})
        return stop

    def test_block(self, i: int, end: int, parent: Optional[Symbol]) -> int:
        word, j = self.t[i].text, i + 1
        while self.tx(j) == "." and self.is_id(j + 1):
            j += 2
            if self.tx(j) == "(" and self.t[j - 1].text == "each":
                j = self.close(j)
        if self.tx(j) != "(" or j + 1 >= self.n or self.t[j + 1].kind != "str":
            return 0
        stop = self.close(j)
        title = " ".join(self.t[j + 1].text.split())[:80] or f"line {self.ln(i)}"
        s = self.add(title, "suite" if word in self.SUITE else "test", self.ln(i),
                     self.ln(stop - 1), parent, test=True)
        if word in self.SUITE:
            k = j + 1
            while k < stop - 1 and self.tx(k) != "{":
                k += 1
            if k < stop - 1:
                self.region(k + 1, self.close(k) - 1, s)
        else:
            self.refs(j + 1, stop, s)
        return stop + (self.tx(stop) == ";")

    def import_stmt(self, i: int, end: int) -> int:
        j, words = i + 1, i + 1
        while j < end and self.t[j].kind != "str":
            if self.tx(j) == ";" or self.tx(j) == "=":
                break
            j += 1
        if j >= end or self.t[j].kind != "str":
            return self.asi_end(i, end)
        imp = {"module": self.t[j].text, "alias": "", "names": [], "line": self.ln(i)}
        k = words
        if self.tx(k) == "type" and self.tx(k + 1) != "from":
            k += 1
        while k < j:
            x = self.tx(k)
            if x == "{":
                imp["names"] += self.name_list(k)
                k = self.close(k)
                continue
            if x == "*" and self.tx(k + 1) == "as":
                imp["alias"] = self.tx(k + 2)
                k += 3
                continue
            if self.is_id(k) and x != "from":
                imp["names"].append(["default", x])
            k += 1
        self.info.imports.append(imp)
        return j + 1 + (self.tx(j + 1) == ";")

    def name_list(self, k: int) -> List[List[str]]:
        out, stop, k = [], self.close(k) - 1, k + 1
        while k < stop:
            if self.tx(k) == "type" and self.is_id(k + 1) and self.tx(k + 1) != "as":
                k += 1
            if self.is_id(k):
                if self.tx(k + 1) == "as":
                    out.append([self.tx(k), self.tx(k + 2)])
                    k += 3
                    continue
                out.append([self.tx(k), self.tx(k)])
            k += 1
        return out

    def export_from(self, i: int, end: int) -> int:
        i += self.tx(i) == "type"
        names, star = [], self.tx(i) == "*"
        if star:
            j = i + 1
            if self.tx(j) == "as":
                names, j = [["*", self.tx(j + 1)]], j + 2
            else:
                names = [["*", "*"]]
        else:
            names, j = self.name_list(i), self.close(i)
        if self.tx(j) == "from" and j + 1 < self.n and self.t[j + 1].kind == "str":
            self.info.imports.append({"module": self.t[j + 1].text, "alias": "", "names": names,
                                      "line": self.ln(i), "reexport": True})
            j += 2
        else:
            for local, public in names:
                if local != public:
                    self.info.aliases[public] = local
                if public == "default":
                    self.info.default = local
        return j + (self.tx(j) == ";")


PARSERS = {"csharp": CSharp, "rust": Rust, "ts": TypeScript}


def extract(path: str, src: str, lang: str) -> FileInfo:
    p = PARSERS[lang](path, src)
    info = p.parse()
    if p.test_file:
        for s in info.symbols:
            s.test = True
    return info
