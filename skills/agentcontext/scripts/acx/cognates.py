"""Cognate files: loading, validation, and the generated section inside each."""
from __future__ import annotations

import hashlib
import math
import os
import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .graph import HOME, Graph, glob_match

GEN_OPEN = "<!-- agentcontext:generated (rewritten by refresh; edit above this line only) -->"
GEN_CLOSE = "<!-- /agentcontext:generated -->"
_GEN = re.compile(r"\n*<!-- agentcontext:generated.*?<!-- /agentcontext:generated -->\n*", re.S)
NAME = re.compile(r"[a-z0-9][a-z0-9-]*(/[a-z0-9][a-z0-9-]*)*\Z")
ANCHOR = re.compile(r"`([^`\s]+/[^`\s]+\.\w+(?:::[^`]+)?)`")
LISTS = ("tags", "terms", "files", "related", "aliases")


@dataclass
class Cognate:
    name: str
    path: str  # absolute
    rel: str  # repo-relative
    meta: Dict[str, object]
    body: str  # without frontmatter or generated section
    rows: int
    problems: List[str] = field(default_factory=list)

    def items(self, key: str) -> List[str]:
        v = self.meta.get(key) or []
        return [str(x) for x in v] if isinstance(v, list) else [str(v)]

    @property
    def summary(self) -> str:
        return str(self.meta.get("summary") or "")


def prose(c: Cognate) -> str:
    """The hand-written part, as a reader needs it."""
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"<!--.*?-->", "", c.body, flags=re.S)).strip()


def gist(c: Cognate, width: int = 110) -> str:
    """The first sentence of the summary, for lists that must stay short."""
    text = re.split(r"(?<=\.)\s+(?=[A-Z])", c.summary.strip())[0]
    return text if len(text) <= width else text[:width].rsplit(" ", 1)[0].rstrip(",;:") + "..."


def sections(c: Cognate, wanted: Tuple[str, ...]) -> str:
    """Only the named ## sections of the hand-written text."""
    return "\n".join(p.strip() for p in re.split(r"(?m)^(?=## )", prose(c)) if p.startswith(tuple("## " + w for w in wanted)))


def cognate_dir(root: str) -> str:
    return os.path.join(root, *HOME.split("/"), "cognates")


def parse_frontmatter(text: str) -> Tuple[Dict[str, object], str, List[str]]:
    """The YAML subset cognates need: scalars, [inline, lists] and - block lists."""
    m = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", text, re.S)
    if not m:
        return {}, text, ["missing frontmatter"]
    meta: Dict[str, object] = {}
    problems: List[str] = []
    key = ""
    for raw in m.group(1).split("\n"):
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"\s*-\s+(.*)", line)
        if item and key:
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(_scalar(item.group(1)))  # type: ignore[union-attr]
            continue
        kv = re.match(r"([A-Za-z_][\w-]*):\s*(.*)", line)
        if not kv:
            problems.append(f"cannot read frontmatter line: {line.strip()!r}")
            continue
        key, val = kv.group(1), kv.group(2).strip()
        if val.startswith("[") and val.endswith("]"):
            meta[key] = [_scalar(v) for v in re.split(r",(?![^{]*\})", val[1:-1]) if v.strip()]
        else:
            meta[key] = _scalar(val) if val else ([] if key in LISTS else "")
    return meta, text[m.end():], problems


def _scalar(v: str) -> str:
    v = v.strip()
    if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return re.sub(r"\s+#.*$", "", v)


def load(root: str) -> Dict[str, Cognate]:
    base, out = cognate_dir(root), {}
    for d, dirs, names in os.walk(base):
        dirs.sort()
        for n in sorted(names):
            if not n.endswith(".md") or n.startswith("_"):  # _index.md is a generated listing
                continue
            full = os.path.join(d, n)
            rel = os.path.relpath(full, base).replace(os.sep, "/")[:-3]
            name = posixpath.dirname(rel) if posixpath.basename(rel) == "index" else rel
            with open(full, encoding="utf-8-sig") as f:
                text = f.read()
            meta, body, problems = parse_frontmatter(text)
            if meta.get("name") != name:
                problems.append(f"frontmatter name {meta.get('name')!r} should be {name!r}")
            c = Cognate(name, full, os.path.relpath(full, root).replace(os.sep, "/"), meta,
                        _GEN.sub("\n", body), len(text.splitlines()), problems)
            if name in out:
                out[name].problems.append(f"also defined by {c.rel}")
            else:
                out[name] = c
    return out


def resolve_name(cogs: Dict[str, Cognate], name: str) -> Optional[str]:
    """Follow aliases, so history survives renames."""
    if name in cogs:
        return name
    return next((c.name for c in cogs.values() if name in c.items("aliases")), None)


class Ownership:
    """Which cognates claim which files."""

    def __init__(self, cogs: Dict[str, Cognate], files: Iterable[str]):
        self.files: Dict[str, List[str]] = {n: [] for n in cogs}
        self.of: Dict[str, List[str]] = defaultdict(list)
        self._best: Dict[str, List[str]] = {}
        globs = [(c.name, g, len(re.sub(r"[*?]", "", g))) for c in cogs.values() for g in c.items("files")]
        self.dead: Dict[str, List[str]] = defaultdict(list)
        hit: Set[Tuple[str, str]] = set()
        self._globs = globs
        for f in files:
            for name, g, _ in globs:
                if glob_match(f, g):
                    hit.add((name, g))
                    if name not in self.of[f]:
                        self.of[f].append(name)
                        self.files[name].append(f)
        for name, g, _ in globs:
            if (name, g) not in hit:
                self.dead[name].append(g)

    def primary(self, path: str) -> List[str]:
        """The most specific claim(s): src/auth/tokens/** beats src/auth/**.
        A part always beats the cognate it is part of. Works for files that no longer exist, so deleting one still counts."""
        if path not in self._best:
            claims = [(w, name) for name, g, w in self._globs if glob_match(path, g)]
            claims = [(w, n) for w, n in claims if not any(o.startswith(n + "/") for _, o in claims)]
            top = max((w for w, _ in claims), default=0)
            self._best[path] = list(dict.fromkeys(name for w, name in claims if w == top))
        return self._best[path]


def fingerprint(g: Graph, path: str) -> str:
    """Changes when a file's symbols do, not when their bodies do."""
    shape = sorted(f"{g.nodes[n]['kind']} {g.nodes[n]['qual']}" for n in g.by_file.get(path, []))
    return hashlib.sha1("\n".join(shape).encode()).hexdigest()[:8]


def stale_references(c: Cognate, g: Graph, exists) -> List[str]:
    """`path` and `path::Symbol` mentions in the prose that no longer resolve."""
    bad = []
    prose = re.sub(r"```.*?```|<!--.*?-->", "", c.body, flags=re.S)
    for ref in dict.fromkeys(re.findall(r"`([^`\s]+)`", prose)):
        path, _, sym = ref.partition("::")
        if "/" not in path or not re.search(r"\.\w+(:\d+)?$", path) or re.search(r"[*?<>{}$]|://", path):
            continue
        path = re.sub(r":\d+$", "", path)
        if not exists(path):
            bad.append(ref)
        elif sym and path in g.by_file and not any(
                g.nodes[n]["qual"].replace("::", ".").endswith(sym.replace("::", ".").rstrip("()"))
                for n in g.by_file[path]):
            bad.append(ref)
    return bad


def with_generated(c: Cognate, block: str) -> str:
    with open(c.path, encoding="utf-8-sig") as f:
        text = f.read()
    return _GEN.sub("\n", text).rstrip() + f"\n\n{GEN_OPEN}\n{block.strip()}\n{GEN_CLOSE}\n"


def tokens(text: str) -> List[str]:
    """Split identifiers and prose into comparable lower-case stems."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if len(w) < 2 or w in STOP:
            continue
        for suf in ("ations", "ation", "ings", "ing", "ies", "ed", "es", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                w = w[: -len(suf)] + ("y" if suf == "ies" else "")
                break
        out.append(w)
    return out


STOP = set("""the and for with that this from into when then than add fix make use using should would
could not are was has have its our you can will need needs want all any new get set src test tests
file files code index a an of to in on is it be or as by do we so if at""".split())


def search(cogs: Dict[str, Cognate], own: Ownership, g: Graph, query: str) -> List[Tuple[str, float, List[str]]]:
    """Rank cognates against a task description. Name, tag and summary hits
    count for more than file and symbol names, which count for more than prose."""
    want = list(dict.fromkeys(tokens(query)))
    docs: Dict[str, Dict[str, float]] = {}
    for c in cogs.values():
        w: Dict[str, float] = {}
        symbols = " ".join(g.nodes[n]["name"] for f in own.files[c.name] for n in g.by_file.get(f, []))
        for text, weight in ((c.name, 5), (" ".join(c.items("terms")), 5), (" ".join(c.items("tags")), 4), (c.summary, 3),
                             (" ".join(own.files[c.name]), 2), (symbols, 1.5), (c.body, 1)):
            for t in set(tokens(text)):
                w[t] = max(w.get(t, 0), weight)
        docs[c.name] = w
    df = {t: sum(t in d for d in docs.values()) for t in want}
    out = []
    for name, w in docs.items():
        score, hits = 0.0, []
        for t in want:
            if t in w:
                # A word most cognates use says little about which one is meant.
                score += w[t] * math.log((len(docs) + 1) / df[t]) / math.log(len(docs) + 1)
                hits.append(t)
        if score > 0:
            out.append((name, round(score, 2), hits))
    return sorted(out, key=lambda r: (-r[1], r[0]))

