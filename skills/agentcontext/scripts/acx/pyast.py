"""Python extraction via the ast module, with an indentation-based fallback for
files the running interpreter is too old (or the file too broken) to parse."""
from __future__ import annotations

import ast
import re
import warnings
from typing import List, Optional

from .model import FileInfo, Symbol, is_test_path


def _end(node: ast.AST) -> int:
    return getattr(node, "end_lineno", None) or getattr(node, "lineno", 1)


def _dotted(node: ast.AST) -> Optional[str]:
    """a.b.c -> 'a.b.c'; anything that is not a plain name chain -> '?'."""
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append({"self": "this", "cls": "this"}.get(node.id, node.id))
        return ".".join(reversed(parts))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "super":
        return ".".join(["super"] + parts[::-1])
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id[:1].isupper():
        return ".".join([node.func.id] + parts[::-1])  # Foo().bar
    return "?"


def _type_names(node: Optional[ast.AST]) -> List[str]:
    if node is None:
        return []
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return re.findall(r"[A-Za-z_]\w*", node.value)[:6]
    out: List[str] = []
    stack = [node]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, ast.Name):
            out.append(cur.id)
        elif isinstance(cur, ast.Attribute):
            out.append(cur.attr)
        elif isinstance(cur, ast.Constant) and isinstance(cur.value, str):
            out += re.findall(r"[A-Za-z_]\w*", cur.value)
        else:
            stack += list(ast.iter_child_nodes(cur))
    return [n for n in out if n not in ("Optional", "None")][:6]


class _Refs(ast.NodeVisitor):
    """Collect references in a body, attributing them to one owner symbol."""

    def __init__(self, owner: Symbol, cls: Optional[Symbol]):
        self.o, self.cls = owner, cls

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        if isinstance(f, ast.Name):
            self.o.ref("call", f.id, None, node.lineno)
        elif isinstance(f, ast.Attribute):
            self.o.ref("call", f.attr, _dotted(f.value), node.lineno)
            self.visit(f.value)
        else:
            self.visit(f)
        for a in node.args:
            self.visit(a)
        for k in node.keywords:
            self.visit(k.value)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.o.ref("attr", node.attr, _dotted(node.value), node.lineno)
        self.visit(node.value)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.o.ref("name", node.id, None, node.lineno)

    def visit_arg(self, node: ast.arg) -> None:
        self.o.var(node.arg, _type_names(node.annotation))
        if node.annotation is not None:
            self._annotation(node.annotation)

    def _annotation(self, node: ast.AST) -> None:
        for n in _type_names(node):
            self.o.ref("type", n, None, getattr(node, "lineno", self.o.line))

    def _bind(self, target: ast.AST, types: List[str]) -> None:
        if not types:
            return
        if isinstance(target, ast.Name):
            self.o.var(target.id, types)
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) \
                and target.value.id in ("self", "cls") and self.cls is not None:
            self.cls.var(target.attr, types)

    def _value_types(self, v: Optional[ast.AST]) -> List[str]:
        if isinstance(v, ast.Await):
            v = v.value
        if isinstance(v, ast.BoolOp):  # self.x = x or X()
            return [t for part in v.values for t in self._value_types(part)][:6]
        if isinstance(v, ast.Call):
            name = _dotted(v.func)
            if name and "?" not in name:
                last = name.split(".")[-1]
                return ([last] if last[:1].isupper() else []) + [f"fn:{name}"]
        if isinstance(v, ast.Name):
            return self.o.vars.get(v.id, [])
        return []

    def visit_Assign(self, node: ast.Assign) -> None:
        for t in node.targets:
            self._bind(t, self._value_types(node.value))
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._bind(node.target, _type_names(node.annotation))
        self._annotation(node.annotation)
        self.visit(node.target)
        if node.value is not None:
            self.visit(node.value)

    def visit_withitem(self, node: ast.withitem) -> None:
        if node.optional_vars is not None:
            self._bind(node.optional_vars, self._value_types(node.context_expr))
        self.generic_visit(node)

    def visit_FunctionDef(self, node) -> None:  # nested function: fold into owner
        if node.returns is not None:
            self._annotation(node.returns)
        for d in node.decorator_list:
            self.visit(d)
        self.visit(node.args)
        for b in node.body:
            self.visit(b)

    visit_AsyncFunctionDef = visit_FunctionDef


def _imports(info: FileInfo, node: ast.AST) -> None:
    if isinstance(node, ast.Import):
        for a in node.names:
            info.imports.append({"module": a.name, "alias": a.asname or a.name, "names": [],
                                 "line": node.lineno})
    elif isinstance(node, ast.ImportFrom):
        info.imports.append({"module": "." * node.level + (node.module or ""), "alias": "",
                             "names": [[a.name, a.asname or a.name] for a in node.names],
                             "line": node.lineno})


def extract(path: str, src: str) -> FileInfo:
    info = FileInfo(path=path, lang="python")
    test_file = is_test_path(path)
    module = Symbol("", "", "module", 1, src.count("\n") + 1, test=test_file)
    info.symbols.append(module)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(src)
    except (SyntaxError, ValueError, RecursionError) as e:
        info.warning = f"parsed approximately ({type(e).__name__}: line {getattr(e, 'lineno', '?')})"
        _fallback(info, src, test_file)
        return info
    for node in ast.walk(tree):
        _imports(info, node)

    def body(stmts, parent: Optional[Symbol]) -> None:
        for n in stmts:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                s = _sym(n, "method" if parent else "function", parent)
                _Refs(s, parent).visit_FunctionDef(n)
                if parent and any(isinstance(d, ast.Name) and d.id in ("property", "cached_property")
                                  for d in n.decorator_list):
                    s.kind = "property"
                    parent.var(n.name, _type_names(n.returns))
            elif isinstance(n, ast.ClassDef):
                s = _sym(n, "class", parent)
                for b in n.bases:
                    s.bases += _type_names(b)
                r = _Refs(s, s)
                for d in list(n.decorator_list) + list(n.bases) + [k.value for k in n.keywords]:
                    r.visit(d)
                body(n.body, s)
            elif isinstance(n, (ast.If, ast.Try)):  # TYPE_CHECKING guards, optional imports
                if isinstance(n, ast.If):
                    _Refs(parent or module, parent).visit(n.test)
                    body(n.body + n.orelse, parent)
                else:
                    body(n.body + [x for h in n.handlers for x in h.body] + n.orelse + n.finalbody, parent)
            elif isinstance(n, (ast.Assign, ast.AnnAssign)) and parent is None:
                target = n.targets[0] if isinstance(n, ast.Assign) else n.target
                if isinstance(target, ast.Name):
                    s = Symbol(target.id, target.id, "const", n.lineno, _end(n), test=test_file)
                    info.symbols.append(s)
                    r = _Refs(s, None)
                    r.visit(n)
                    module.vars.update({k: v for k, v in s.vars.items() if k not in module.vars})
                else:
                    _Refs(module, None).visit(n)
            elif not isinstance(n, (ast.Import, ast.ImportFrom)):
                r = _Refs(parent or module, parent)
                r.visit(n)
                if parent is not None and isinstance(n, ast.AnnAssign):
                    parent.var(getattr(n.target, "id", ""), _type_names(n.annotation))

    def _sym(n, kind: str, parent: Optional[Symbol]) -> Symbol:
        start = min([n.lineno] + [d.lineno for d in n.decorator_list])
        s = Symbol(n.name, f"{parent.qual}.{n.name}" if parent else n.name, kind, start, _end(n),
                   parent=parent.qual if parent else "",
                   test=test_file or n.name.startswith("test_") or bool(parent and parent.test),
                   ret=_type_names(getattr(n, "returns", None)))
        info.symbols.append(s)
        return s

    body(tree.body, None)
    return info


_DEF = re.compile(r"^([ \t]*)(?:async\s+)?(def|class)\s+(\w+)\s*(\(([^)]*)\))?")
_CALL = re.compile(r"(?:([\w.]+)\.)?([A-Za-z_]\w*)\s*\(")
_FROM = re.compile(r"^\s*from\s+([.\w]+)\s+import\s+\(?([^)#\n]*)")
_IMP = re.compile(r"^\s*import\s+([\w.]+)(?:\s+as\s+(\w+))?")


def _fallback(info: FileInfo, src: str, test_file: bool) -> None:
    lines = src.splitlines()
    stack: List[tuple] = []  # (indent, symbol)
    module = info.symbols[0]
    for no, raw in enumerate(lines, 1):
        text = raw.split("#", 1)[0].rstrip()
        if not text.strip():
            continue
        indent = len(text) - len(text.lstrip())
        while stack and indent <= stack[-1][0] and text.lstrip()[0] not in ")]}":
            stack.pop()
        m = _DEF.match(text)
        if m:
            owner = stack[-1][1] if stack else None
            if owner is not None and owner.kind != "class":
                continue
            kind = "class" if m.group(2) == "class" else ("method" if owner else "function")
            s = Symbol(m.group(3), f"{owner.qual}.{m.group(3)}" if owner else m.group(3), kind, no, no,
                       parent=owner.qual if owner else "", test=test_file or m.group(3).startswith("test_"))
            if kind == "class" and m.group(5):
                s.bases = re.findall(r"(\w+)\s*(?:,|$|\[)", m.group(5))
            info.symbols.append(s)
            stack.append((indent, s))
            continue
        for _, s in stack:
            s.end = no
        f, i = _FROM.match(text), _IMP.match(text)
        if f:
            names = [re.split(r"\s+as\s+", n.strip()) for n in f.group(2).split(",") if n.strip()]
            info.imports.append({"module": f.group(1), "alias": "", "line": no,
                                 "names": [[n[0], n[-1]] for n in names]})
            continue
        if i:
            info.imports.append({"module": i.group(1), "alias": i.group(2) or i.group(1), "names": [],
                                 "line": no})
            continue
        owner = stack[-1][1] if stack else module
        for c in _CALL.finditer(text):
            recv = c.group(1)
            if recv:
                recv = re.sub(r"^(self|cls)\b", "this", recv)
            owner.ref("call", c.group(2), recv, no)
