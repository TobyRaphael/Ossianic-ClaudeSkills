"""One lexer for the brace languages (C#, Rust, TypeScript/JavaScript).

Produces a flat token list with comments removed and strings collapsed to a
single token, so the parsers never mistake text for code. Code embedded in
interpolated strings (`${x}` / $"{x}") is lexed properly, because calls made
from there are real calls.
"""
from __future__ import annotations

import re
from typing import List, NamedTuple, Optional, Tuple


class Tok(NamedTuple):
    kind: str  # id | num | str | p
    text: str
    line: int


_COMMON = (
    r"(?P<ws>\s+)"
    r"|(?P<lc>//[^\n]*)"
    r"|(?P<num>\d(?:[\w]|\.(?=\d))*)"
    r"|(?P<id>[^\W\d][\w$]*|\$[\w$]*)"
    r"|(?P<p>=>|->|::|\?\?|\?\.|&&|\|\||==|!=|\.\.\.|\.\.|[^\w\s])"
)
_SCAN = re.compile(_COMMON)
_CHAR = re.compile(r"'(?:\\(?:u\{[^}]*\}|[^'][^']*|')|[^\\'\n])'")
_LIFETIME = re.compile(r"'[^\W\d]\w*")
_REGEX = re.compile(r"/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*")
_RUST_RAW = re.compile(r'b?c?r(#*)"')
_CS_STR = re.compile(r'(?P<pre>[$@]*)(?P<q>"{3,}|")')
_REGEX_OK_AFTER = {
    "return", "typeof", "case", "in", "of", "delete", "void", "throw", "new",
    "else", "do", "yield", "await",
}


class _Lexer:
    def __init__(self, src: str, lang: str):
        self.src, self.lang, self.n = src, lang, len(src)
        self.toks: List[Tok] = []
        self.line = 1

    def emit(self, kind: str, text: str, line: Optional[int] = None) -> None:
        self.toks.append(Tok(kind, text, self.line if line is None else line))

    def skip(self, start: int, end: int) -> int:
        self.line += self.src.count("\n", start, end)
        return end

    # -- main loop ---------------------------------------------------------
    def run(self, pos: int = 0, nested: bool = False) -> int:
        """Lex from pos. If nested, stop at (and return the index of) the
        unmatched '}' closing an interpolation hole."""
        src, n, lang = self.src, self.n, self.lang
        depth = 0
        while pos < n:
            c = src[pos]
            if c == "/" and src.startswith("/*", pos):
                pos = self._block_comment(pos)
                continue
            if lang == "csharp" and c in '"$@':
                m = _CS_STR.match(src, pos)
                if m:
                    pos = self._cs_string(pos, m)
                    continue
                if c == "@":  # verbatim identifier: @class
                    pos += 1
                    continue
            elif lang == "rust" and c in 'rbc"':
                m = _RUST_RAW.match(src, pos)
                if m:
                    close = '"' + m.group(1)
                    end = src.find(close, m.end())
                    end = n if end < 0 else end
                    self.emit("str", src[m.end():end])
                    pos = self.skip(pos, min(n, end + len(close)))
                    continue
                if c == '"':
                    pos = self._plain_string(pos, '"', multiline=True)
                    continue
            elif lang == "ts":
                if c == "`":
                    pos = self._template(pos)
                    continue
                if c in "\"'":
                    pos = self._plain_string(pos, c, multiline=False)
                    continue
                if c == "/" and self._regex_allowed():
                    m = _REGEX.match(src, pos)
                    if m:
                        self.emit("str", "")
                        pos = m.end()
                        continue
            if c == "'":
                m = _CHAR.match(src, pos)
                if m:
                    self.emit("str", m.group()[1:-1])
                    pos = m.end()
                    continue
                m = _LIFETIME.match(src, pos)
                pos = m.end() if m else pos + 1
                continue
            m = _SCAN.match(src, pos)
            if not m:
                pos += 1
                continue
            kind, text = m.lastgroup, m.group()
            if kind == "ws":
                pos = self.skip(pos, m.end())
                continue
            if kind == "lc":
                pos = m.end()
                continue
            if nested and kind == "p":
                if text == "{":
                    depth += 1
                elif text == "}":
                    if depth == 0:
                        return pos
                    depth -= 1
            self.emit(kind, text)
            pos = m.end()
        return pos

    def _regex_allowed(self) -> bool:
        if not self.toks:
            return True
        prev = self.toks[-1]
        if prev.kind == "p":
            return prev.text not in (")", "]", "}", "<")
        return prev.kind == "id" and prev.text in _REGEX_OK_AFTER

    def _block_comment(self, pos: int) -> int:
        src, start = self.src, pos
        if self.lang != "rust":
            end = src.find("*/", pos + 2)
            return self.skip(start, self.n if end < 0 else end + 2)
        depth, pos = 1, pos + 2
        while pos < self.n and depth:
            o, c = src.find("/*", pos), src.find("*/", pos)
            if c < 0:
                pos = self.n
            elif 0 <= o < c:
                depth, pos = depth + 1, o + 2
            else:
                depth, pos = depth - 1, c + 2
        return self.skip(start, pos)

    def _plain_string(self, pos: int, quote: str, multiline: bool) -> int:
        src, i = self.src, pos + 1
        while i < self.n:
            c = src[i]
            if c == "\\":
                i += 2
                continue
            if c == quote:
                self.emit("str", src[pos + 1:i])
                return self.skip(pos, i + 1)
            if c == "\n" and not multiline:
                break  # a lone quote, e.g. an apostrophe in JSX text
            i += 1
        return pos + 1 if not multiline else self.skip(pos, self.n)

    def _hole(self, pos: int, width: int = 1) -> int:
        """Lex an interpolation hole whose opening braces end at pos."""
        self.emit("p", "(")  # parenthesised so refs stay inside one expression
        end = self.run(pos, nested=True)
        self.emit("p", ")")
        return min(self.n, end + width)

    def _template(self, pos: int) -> int:
        src, i, line = self.src, pos + 1, self.line
        self.emit("str", "", line)
        while i < self.n:
            c = src[i]
            if c == "\\":
                i = self.skip(i, min(self.n, i + 2))
            elif c == "`":
                return i + 1
            elif c == "$" and src.startswith("${", i):
                self.emit("p", ",")
                i = self._hole(i + 2)
            else:
                if c == "\n":
                    self.line += 1
                i += 1
        return i

    def _cs_string(self, pos: int, m) -> int:
        src, pre, q = self.src, m.group("pre"), m.group("q")
        dollars, verbatim, i, line = pre.count("$"), "@" in pre, m.end(), self.line
        raw = len(q) >= 3 and not verbatim
        if len(q) >= 3 and verbatim:  # @"""quoted""" - verbatim, not raw
            i, q = m.start("q") + 1, '"'
        if not raw and len(q) >= 3:
            q = '"'
        start = i
        self.emit("str", "", line)
        slot = len(self.toks) - 1
        holes = False
        while i < self.n:
            c = src[i]
            if raw and src.startswith(q, i):
                end = i + len(q)
                break
            if not raw and c == '"':
                if verbatim and src.startswith('""', i):
                    i += 2
                    continue
                end = i + 1
                break
            if not raw and not verbatim:
                if c == "\\":
                    i += 2
                    continue
                if c == "\n":
                    end = i
                    break
            if dollars and c == "{":
                run = 1
                while src.startswith("{", i + run):
                    run += 1
                if raw:
                    opens, width = run >= dollars, dollars
                else:
                    opens, width = run % 2 == 1, 1
                i += run
                if opens:
                    holes = True
                    self.emit("p", ",")
                    i = self._hole(i, width)
                continue
            if c == "\n":
                self.line += 1
            i += 1
        else:
            end = self.n
        if not holes:
            self.toks[slot] = Tok("str", src[start:max(start, i)], line)
        return end


_CS_DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*(\w+)[^\n]*", re.M)


def _strip_cs_directives(src: str) -> str:
    """Blank preprocessor lines. An #else branch whose braces don't balance is
    blanked too, otherwise it would corrupt nesting for the rest of the file."""
    if "#" not in src:
        return src
    out, last = [], 0
    stack: List[Optional[int]] = []
    spans: List[Tuple[int, int]] = []
    for m in _CS_DIRECTIVE.finditer(src):
        word = m.group(1)
        if word not in ("if", "elif", "else", "endif", "region", "endregion", "nullable",
                        "pragma", "define", "undef", "warning", "error", "line"):
            continue
        if word == "if":
            stack.append(None)
        elif word in ("elif", "else", "endif") and stack:
            begin = stack[-1]
            if begin is not None:
                body = src[begin:m.start()]
                if body.count("{") != body.count("}"):
                    spans.append((begin, m.start()))
            stack[-1] = m.end()
            if word == "endif":
                stack.pop()
        spans.append((m.start(), m.end()))
    for a, b in sorted(spans):
        if b <= last:
            continue
        a = max(a, last)
        out.append(src[last:a])
        out.append("\n" * src.count("\n", a, b))
        last = b
    out.append(src[last:])
    return "".join(out)


def lex(src: str, lang: str) -> List[Tok]:
    if src.startswith("\ufeff"):
        src = src[1:]
    if lang == "csharp":
        src = _strip_cs_directives(src)
    elif src.startswith("#!") and not src.startswith("#!["):
        src = "//" + src[2:]
    lx = _Lexer(src, lang)
    lx.run()
    return lx.toks


def match_brackets(toks: List[Tok]) -> List[int]:
    """match[i] is the index of the bracket paired with token i, else -1.
    Tolerates imbalance: a stray closer never unwinds past a mismatched brace."""
    match = [-1] * len(toks)
    stack: List[int] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    for i, t in enumerate(toks):
        if t.kind != "p":
            continue
        if t.text in "([{":
            stack.append(i)
        elif t.text in pairs:
            want = pairs[t.text]
            j = len(stack) - 1
            while j >= 0 and toks[stack[j]].text != want:
                if toks[stack[j]].text == "{" and want != "{":
                    j = -1
                    break
                j -= 1
            if j >= 0:
                match[stack[j]], match[i] = i, stack[j]
                del stack[j:]
    for i in stack:  # unclosed: treat as running to end of file
        match[i] = len(toks)
    return match
