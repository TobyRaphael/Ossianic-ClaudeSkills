"""Data shared by the extractors and the graph builder."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

LANG_BY_EXT = {
    ".cs": "csharp", ".rs": "rust", ".py": "python", ".pyi": "python",
    ".ts": "ts", ".tsx": "ts", ".mts": "ts", ".cts": "ts",
    ".js": "ts", ".jsx": "ts", ".mjs": "ts", ".cjs": "ts",
}
TYPE_KINDS = {"class", "interface", "enum", "type", "impl"}

_TEST_PATH = re.compile(
    r"(^|/)(tests?|specs?|__tests__|e2e)/"
    r"|(^|/)(test_[^/]*|conftest|[^/]*_test)\.pyi?$"
    r"|\.(test|spec|cy)\.[cm]?[jt]sx?$"
    r"|(^|/)[^/]*\.?(Tests?|Specs?)/"
    r"|(^|/)[^/]*(Tests?|Specs?)\.cs$"
    r"|(^|/)tests?\.rs$|_tests?\.rs$"
)


def is_test_path(path: str) -> bool:
    return bool(_TEST_PATH.search(path))


@dataclass
class Symbol:
    name: str
    qual: str
    kind: str  # module class interface enum type impl function method property const macro suite test
    line: int
    end: int
    parent: str = ""
    ns: str = ""
    test: bool = False
    ext: bool = False  # C# extension method
    bases: List[str] = field(default_factory=list)
    # name -> candidate types; "fn:a.b" means "whatever calling a.b returns"
    vars: Dict[str, List[str]] = field(default_factory=dict)
    ret: List[str] = field(default_factory=list)
    refs: List[list] = field(default_factory=list)  # [kind, name, receiver, first line, count]

    def ref(self, kind: str, name: str, recv: Optional[str], line: int) -> None:
        seen = self.__dict__.setdefault("_seen", {})
        key = (kind, name, recv)
        if key in seen:
            seen[key][4] += 1
        else:
            seen[key] = [kind, name, recv, line, 1]
            self.refs.append(seen[key])

    def var(self, name: str, types: List[str]) -> None:
        if types and name not in self.vars:
            self.vars[name] = types


@dataclass
class FileInfo:
    path: str
    lang: str
    symbols: List[Symbol] = field(default_factory=list)
    imports: List[dict] = field(default_factory=list)
    aliases: Dict[str, str] = field(default_factory=dict)  # exported name -> local name
    default: str = ""
    warning: str = ""

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["symbols"] = [{k: v for k, v in s.__dict__.items() if k != "_seen"} for s in self.symbols]
        return d

    @staticmethod
    def from_dict(d: dict) -> "FileInfo":
        d = dict(d)
        d["symbols"] = [Symbol(**s) for s in d["symbols"]]
        return FileInfo(**d)
