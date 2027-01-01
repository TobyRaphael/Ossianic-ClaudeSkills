"""Build the repository relationship graph: definitions, and edges between them.

An edge A -> B means "A depends on B", so a change to B may affect A. Every
edge has a confidence: resolution is lexical, so when a receiver's type cannot
be established the edge is kept but marked as a guess, or dropped if the name is
too common to mean anything.
"""
from __future__ import annotations

import builtins
import fnmatch
import hashlib
import io
import json
import os
import posixpath
import re
import subprocess
import sys
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Set, Tuple

from . import EXTRACTOR_VERSION, braces, pyast
from .model import LANG_BY_EXT, TYPE_KINDS, FileInfo, Symbol

HOME = ".claude/agentcontext"
SKIP_DIRS = {".git", "node_modules", "bin", "obj", "target", "dist", "build", "out", ".venv", "venv",
             "__pycache__", ".tox", ".mypy_cache", ".next", "coverage", "vendor", "packages", ".vs",
             ".idea", "site-packages", ".cache"}
SKIP_FILES = ["*.min.js", "*.Designer.cs", "*.g.cs", "*.g.i.cs", "*.generated.*", "*.AssemblyInfo.cs",
              "*.bundle.js", "*_pb2.py", "*_pb2_grpc.py"]
MAX_BYTES = 1_000_000

# Method names too common to link on name alone when the receiver is unknown.
GENERIC = set("""add all any append apply args as_ref as_str await bind build call catch clear clone close
collect commit concat contains copy count create default delete dispose equals exec execute exists
extend filter find first flush fmt foreach format from get getasync getenumerator gethashcode handle has
hash includes index init insert into into_iter invoke is_empty is_none is_some items iter join json keys
last len length load log lower main map map_err match max merge min new next not ok on open or_else
order orderby parse pop post push put query raise read reduce release remove render replace reset
resolve run save search select send set setup single slice sort split start stop strip sub sum
swap sync take test text then to_owned to_string toarray tolist tostring trim try unwrap update upper
use validate value values where with write writeline zip
addeventlistener and_then as_bytes as_slice at bind contains_key emit ends_with endswith entries every
file_name findindex finally flatmap flatten foreachasync getbytes haskey into_bytes invokeasync is_file
is_dir isnullorempty iter_mut localecompare lines metadata name off on_error once ok_or padend padstart
path pipe preventdefault reverse removelistener some splice startswith starts_with stringify substring
throwifnull to_lowercase to_path_buf to_str to_uppercase tolower tolowercase toupper touppercase trimend
trimstart unshift unwrap_or unwrap_or_else with_capacity""".split())
# Everything Python's own containers, strings and files answer to.
GENERIC |= {n.lower() for t in (str, bytes, list, dict, set, int, float, tuple, io.TextIOWrapper, object)
            for n in dir(t)}

MAX_GUESSES = 3  # with more same-named candidates than this, a guess is noise

KIND_WEIGHT = {"call": 1.0, "new": 1.0, "implements": 1.0, "inherits": 0.9, "dispatch": 0.9,
               "attr": 0.8, "macro": 0.8, "name": 0.7, "type": 0.6, "import": 0.4}


class GitError(RuntimeError):
    pass


def git(root: str, *args: str, check: bool = False) -> str:
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True,
                           encoding="utf-8", errors="replace")
    except OSError as e:
        if check:
            raise GitError(str(e))
        return ""
    if r.returncode and check:
        raise GitError(r.stderr.strip() or f"git {args[0]} failed")
    return r.stdout if r.returncode == 0 else ""


def find_root(start: Optional[str] = None) -> str:
    start = os.path.abspath(start or os.getcwd())
    top = git(start, "rev-parse", "--show-toplevel").strip()
    return os.path.normpath(top) if top else start


def write_atomic(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def read_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except ValueError as e:
        raise SystemExit(f"error: {path} is not valid JSON ({e}). Fix or delete it, then re-run.")


def cache_dir(root: str) -> str:
    """Local, disposable state. The directory ignores itself."""
    d = os.path.join(root, *HOME.split("/"), ".cache")
    if not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
        write_atomic(os.path.join(d, ".gitignore"), "*\n")
    return d


def load_config(root: str) -> dict:
    cfg = {"exclude": [], "max_rows": 200, "half_life_sessions": 40, "prior_strength": 3.0,
           "pull_threshold": 0.5, "consider_threshold": 0.2, "cochange_commits": 400,
           "max_predicted": 5, "max_considered": 6, "broad_files": 60}
    cfg.update(read_json(os.path.join(root, *HOME.split("/"), "config.json"), {}))
    return cfg


def glob_match(path: str, pattern: str) -> bool:
    """Gitignore-flavoured globs: ** crosses directories, * does not, a bare
    directory matches everything beneath it."""
    return bool(_glob_re(pattern).match(path))


_GLOBS: Dict[str, "re.Pattern"] = {}


def _glob_re(pattern: str) -> "re.Pattern":
    if pattern not in _GLOBS:
        p, out, i = pattern.strip().replace("\\", "/"), "", 0
        p = p[2:] if p.startswith("./") else p.lstrip("/")
        if p.endswith("/"):
            p += "**"
        while i < len(p):
            if p.startswith("**/", i):
                out, i = out + r"(?:.*/)?", i + 3
            elif p.startswith("**", i):
                out, i = out + r".*", i + 2
            elif p[i] == "*":
                out, i = out + r"[^/]*", i + 1
            elif p[i] == "?":
                out, i = out + r"[^/]", i + 1
            else:
                out, i = out + re.escape(p[i]), i + 1
        _GLOBS[pattern] = re.compile(out + r"(?:/.*)?\Z")
    return _GLOBS[pattern]


def list_files(root: str) -> List[str]:
    """Every tracked or untracked-but-not-ignored file, as repo-relative posix paths."""
    out = git(root, "ls-files", "-co", "--exclude-standard", "-z")
    if out:
        return sorted({p for p in out.split("\0") if p and os.path.isfile(os.path.join(root, p))})
    found = []
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        rel = os.path.relpath(base, root).replace(os.sep, "/")
        found += [n if rel == "." else f"{rel}/{n}" for n in names]
    return sorted(found)


def source_files(root: str, cfg: dict) -> List[str]:
    out = []
    for p in list_files(root):
        base = posixpath.basename(p)
        if posixpath.splitext(p)[1].lower() not in LANG_BY_EXT or p.startswith(HOME + "/"):
            continue
        if any(part in SKIP_DIRS - {"packages", "vendor", "build", "out", "target", "bin"}
               for part in p.split("/")[:-1]):
            continue
        if any(fnmatch.fnmatch(base, g) for g in SKIP_FILES) or \
                any(glob_match(p, g) for g in cfg["exclude"]):
            continue
        out.append(p)
    return out


def extract_all(root: str, cfg: dict) -> Tuple[Dict[str, FileInfo], str]:
    """Extract every source file, reusing cached results for unchanged content."""
    path = os.path.join(cache_dir(root), "extract.json")
    # A parser upgrade (either ours or the interpreter's) invalidates everything.
    version = [EXTRACTOR_VERSION, list(sys.version_info[:2])]
    try:
        old = read_json(path, {})
    except SystemExit:
        old = {}
    cached = old.get("files", {}) if old.get("version") == version else {}
    files, new, dirty = {}, {}, False
    digest = hashlib.sha1(json.dumps(version).encode())
    for p in source_files(root, cfg):
        full = os.path.join(root, p)
        st = os.stat(full)
        if st.st_size > MAX_BYTES:
            continue
        hit = cached.get(p)
        if not hit or hit["stat"] != [st.st_size, st.st_mtime_ns]:
            dirty = True
            with open(full, "rb") as f:
                raw = f.read()
            sha = hashlib.sha1(raw).hexdigest()
            if hit and hit["sha"] == sha:
                hit = dict(hit, stat=[st.st_size, st.st_mtime_ns])
            else:
                src = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
                hit = {"stat": [st.st_size, st.st_mtime_ns], "sha": sha,
                       "info": _extract(p, src).to_dict()}
        new[p] = hit
        digest.update(f"{p}\0{hit['sha']}\n".encode())
        files[p] = FileInfo.from_dict(hit["info"])
    if dirty or len(new) != len(cached):
        write_atomic(path, json.dumps({"version": version, "files": new}, separators=(",", ":")))
    for name in ("tsconfig.json", "jsconfig.json", "package.json", "Cargo.toml"):
        for p in _manifests(root, name):
            with open(os.path.join(root, p), "rb") as f:
                digest.update(p.encode() + hashlib.sha1(f.read()).digest())
    return files, digest.hexdigest()


def _extract(path: str, src: str) -> FileInfo:
    lang = LANG_BY_EXT[posixpath.splitext(path)[1].lower()]
    try:
        return pyast.extract(path, src) if lang == "python" else braces.extract(path, src, lang)
    except Exception as e:  # one odd file must not take down the whole map
        info = FileInfo(path=path, lang=lang, warning=f"extraction failed: {type(e).__name__}: {e}")
        info.symbols.append(Symbol("", "", "module", 1, src.count("\n") + 1))
        return info


_MANIFESTS: Dict[Tuple[str, str], List[str]] = {}


def _manifests(root: str, name: str) -> List[str]:
    key = (root, name)
    if key not in _MANIFESTS:
        for n in ("tsconfig.json", "jsconfig.json", "package.json", "Cargo.toml"):
            _MANIFESTS[(root, n)] = []
        for p in list_files(root):
            b = posixpath.basename(p)
            if (root, b) in _MANIFESTS and "node_modules/" not in p:
                _MANIFESTS[(root, b)].append(p)
    return _MANIFESTS[key]


class Graph:
    """nodes: id -> attributes; out/inc: id -> {other id: [kind, confidence, line]}"""

    def __init__(self, nodes: Dict[str, dict], edges: List[list], warnings: List[str], stats: dict):
        self.nodes, self.edges, self.warnings, self.stats = nodes, edges, warnings, stats
        self.out: Dict[str, Dict[str, list]] = defaultdict(dict)
        self.inc: Dict[str, Dict[str, list]] = defaultdict(dict)
        self.by_file: Dict[str, List[str]] = defaultdict(list)
        for a, b, kind, conf, line in edges:
            self.out[a][b] = [kind, conf, line]
            self.inc[b][a] = [kind, conf, line]
        for nid, n in nodes.items():
            self.by_file[n["file"]].append(nid)

    def substantial(self, path: str) -> bool:
        """False for files with nothing in them to describe, like an empty __init__.py."""
        return len(self.by_file[path]) > 1 or bool(self.out.get(path))

    def file_weights(self) -> Dict[Tuple[str, str], float]:
        """Structural coupling between files: summed edge strength a -> b."""
        w: Dict[Tuple[str, str], float] = defaultdict(float)
        for a, b, kind, conf, _ in self.edges:
            fa, fb = self.nodes[a]["file"], self.nodes[b]["file"]
            if fa != fb:
                w[(fa, fb)] += KIND_WEIGHT[kind] * conf
        return w


def load_graph(root: str, cfg: Optional[dict] = None) -> Graph:
    cfg = cfg or load_config(root)
    files, digest = extract_all(root, cfg)
    path = os.path.join(cache_dir(root), "graph.json")
    try:
        old = read_json(path, {})
    except SystemExit:
        old = {}
    if old.get("digest") == digest:
        return Graph(old["nodes"], old["edges"], old["warnings"], old["stats"])
    g = Resolver(root, files).build()
    write_atomic(path, json.dumps({"digest": digest, "nodes": g.nodes, "edges": g.edges,
                                   "warnings": g.warnings, "stats": g.stats}, separators=(",", ":")))
    return g


# What a receiver expression turned out to be.
TYPE, FILE, NODE, EXTERNAL = "type", "file", "node", "external"


class Resolver:
    def __init__(self, root: str, files: Dict[str, FileInfo]):
        self.root, self.files = root, files
        self.nodes: Dict[str, dict] = {}
        self.edges: Dict[Tuple[str, str], list] = {}
        self.syms: List[Tuple[str, Symbol, FileInfo]] = []
        self.by_name: Dict[Tuple[str, str], List[str]] = defaultdict(list)
        self.types: Dict[Tuple[str, str], List[str]] = defaultdict(list)
        self.top: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
        self.file_types: Dict[str, Dict[str, str]] = defaultdict(dict)
        self.members: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
        self.fields: Dict[str, Dict[str, Tuple[List[str], str]]] = defaultdict(dict)
        self.bases: Dict[str, List[str]] = defaultdict(list)
        self.module_vars: Dict[str, Dict[str, List[str]]] = {}
        self.ns_of: Dict[str, str] = {}
        self.enclosing: Dict[str, str] = {}
        self.partials: Dict[Tuple[str, str], str] = {}
        self._bind: Dict[str, dict] = {}
        self._busy: Set[Tuple[str, str]] = set()
        self.unresolved = 0
        self.sym_of: Dict[str, Symbol] = {}
        self._depth = 0
        self._index_modules()

    # -- module systems ----------------------------------------------------
    def _index_modules(self) -> None:
        self.py: Dict[str, List[str]] = defaultdict(list)
        self.rs: Dict[Tuple[str, str], str] = {}
        self.rs_home: Dict[str, Tuple[str, str]] = {}
        crates: Dict[str, str] = {}
        for p in _manifests(self.root, "Cargo.toml"):
            text = self._read(p)
            m = re.search(r"\[package\][^\[]*?^\s*name\s*=\s*\"([^\"]+)\"", text, re.S | re.M)
            if m:
                crates[posixpath.dirname(p)] = m.group(1).replace("-", "_")
        self.crate_names = {v: k for k, v in crates.items()}
        for p, info in self.files.items():
            if info.lang == "python":
                parts = posixpath.splitext(p)[0].split("/")
                if parts[-1] == "__init__":
                    parts.pop()
                for i in range(len(parts)):
                    self.py[".".join(parts[i:])].append(p)
            elif info.lang == "rust":
                d = posixpath.dirname(p)
                while d and d not in crates:
                    d = posixpath.dirname(d)
                rel = posixpath.splitext(p[len(d) + 1 if d else 0:])[0].split("/")
                if rel[0] == "src":
                    rel = rel[1:]
                if rel and rel[-1] in ("mod", "lib", "main"):
                    rel.pop()
                self.rs_home[p] = (d, "::".join(rel))
                key = (d, "::".join(rel))
                if key not in self.rs or p.endswith("lib.rs"):
                    self.rs[key] = p
        self.ts_paths: List[Tuple[str, str, List[str]]] = []
        for name in ("tsconfig.json", "jsconfig.json"):
            for p in _manifests(self.root, name):
                text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/',
                              lambda m: m.group(1) or "", self._read(p), flags=re.S)
                try:
                    opts = json.loads(re.sub(r",(\s*[}\]])", r"\1", text)).get("compilerOptions", {})
                except (ValueError, AttributeError):
                    continue
                here = posixpath.dirname(p)
                base = posixpath.normpath(posixpath.join(here, opts.get("baseUrl", ".")))
                for pat, targets in (opts.get("paths") or {}).items():
                    self.ts_paths.append((here, pat, [posixpath.normpath(posixpath.join(base, t))
                                                      for t in targets]))
                if "baseUrl" in opts:
                    self.ts_paths.append((here, "*", [posixpath.normpath(posixpath.join(base, "*"))]))
        self.ts_paths.sort(key=lambda e: (-len(e[0]), -len(e[1])))
        self.npm: Dict[str, str] = {}
        for p in _manifests(self.root, "package.json"):
            try:
                name = json.loads(self._read(p)).get("name")
            except (ValueError, AttributeError):
                continue
            if name:
                self.npm[name] = posixpath.dirname(p)

    def _read(self, p: str) -> str:
        with open(os.path.join(self.root, p), encoding="utf-8-sig", errors="replace") as f:
            return f.read()

    def module_file(self, module: str, frm: str) -> Optional[str]:
        lang = self.files[frm].lang
        if lang == "ts":
            return self._ts_module(module, frm)
        if lang == "python":
            return self._py_module(module, frm)
        if lang == "rust":
            return self._rs_module(module.split("::") if module else [], frm)
        return None

    def _ts_file(self, base: str) -> Optional[str]:
        base = posixpath.normpath(base)
        stem = re.sub(r"\.([cm]?)jsx?$", "", base)
        exts = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".d.ts")
        for cand in [base] + [b + e for b in dict.fromkeys((base, stem)) for e in exts] \
                + [f"{base}/index{e}" for e in exts]:
            if cand in self.files:
                return cand
        return None

    def _ts_module(self, module: str, frm: str) -> Optional[str]:
        if module.startswith("."):
            return self._ts_file(posixpath.join(posixpath.dirname(frm), module))
        for here, pat, targets in self.ts_paths:
            if here and not frm.startswith(here + "/"):
                continue
            pre, star, post = pat.partition("*")
            if star and module.startswith(pre) and module.endswith(post):
                mid = module[len(pre):len(module) - len(post) or None]
            elif not star and module == pat:
                mid = ""
            else:
                continue
            for t in targets:
                hit = self._ts_file(t.replace("*", mid))
                if hit:
                    return hit
        for name, d in self.npm.items():
            if module == name or module.startswith(name + "/"):
                rest = module[len(name) + 1:]
                for sub in ([rest, f"src/{rest}"] if rest else ["src/index", "index", "src/main"]):
                    hit = self._ts_file(posixpath.join(d, sub))
                    if hit:
                        return hit
        return None

    def _py_module(self, module: str, frm: str) -> Optional[str]:
        if module.startswith("."):
            level = len(module) - len(module.lstrip("."))
            d = posixpath.dirname(frm)
            for _ in range(level - 1):
                d = posixpath.dirname(d)
            base = "/".join([d] * bool(d) + [x for x in module.lstrip(".").split(".") if x])
        else:
            rel = module.replace(".", "/")
            d = posixpath.dirname(frm)
            sib = posixpath.join(d, rel)
            for cand in (f"{sib}.py", f"{sib}/__init__.py", f"{sib}.pyi"):
                if cand in self.files and cand != frm:
                    return cand
            hits = self.py.get(module, [])
            if len(hits) > 1:  # prefer import roots nearest the importer
                hits = sorted(hits, key=lambda h: (-len(posixpath.commonpath([h, frm])), len(h)))
            for h in hits:
                root = h[: -len(rel) - (12 if h.endswith("/__init__.py") else 3)].rstrip("/")
                # A bare name buried in some directory is probably not what
                # `import json` meant, unless that directory is an import root.
                if "." in module or root in ("", "src", "lib", "python") or \
                        (h.endswith("/__init__.py") and f"{root}/__init__.py" not in self.files):
                    return h
            return None
        for cand in (f"{base}.py", f"{base}/__init__.py", f"{base}.pyi"):
            if cand in self.files:
                return cand
        return None

    def _rs_module(self, parts: List[str], frm: str) -> Optional[str]:
        crate, here = self.rs_home[frm]
        at = here.split("::") if here else []
        if not parts:
            return frm
        parts = list(parts)
        if parts[0] == "crate":
            at, parts = [], parts[1:]
        elif parts[0] in ("self", "super", "this"):
            while parts and parts[0] in ("self", "super", "this"):
                at = at[:-1] if parts[0] == "super" else at
                parts.pop(0)
        elif parts[0] in self.crate_names:
            crate, at, parts = self.crate_names[parts[0]], [], parts[1:]
        else:
            sibling = "::".join(at + parts)
            return self.rs.get((crate, sibling)) or self.rs.get((crate, "::".join(at[:-1] + parts)))
        return self.rs.get((crate, "::".join(at + parts)))

    # -- names -------------------------------------------------------------
    def bindings(self, path: str) -> Dict[str, Tuple[str, object]]:
        """What each imported local name refers to."""
        if path in self._bind:
            return self._bind[path]
        out: Dict[str, Tuple[str, object]] = {}
        self._bind[path] = out
        info = self.files[path]
        for imp in info.imports:
            if info.lang == "csharp":
                if imp["alias"]:
                    out[imp["alias"]] = ("cs", imp["module"].split(".")[-1])
                continue
            target = self.module_file(imp["module"], path)
            if imp["alias"]:
                out[imp["alias"]] = (FILE, target) if target else (EXTERNAL, None)
            if imp.get("mod"):
                if target:
                    out.setdefault(imp["module"], (FILE, target))
                continue
            for name, local in imp["names"]:
                if name == "*":
                    if local != "*":
                        out[local] = (FILE, target) if target else (EXTERNAL, None)
                    continue
                sub = None
                if info.lang == "python":
                    sep = "" if imp["module"].endswith(".") else "."
                    sub = self.module_file(imp["module"] + sep + name, path)
                elif info.lang == "rust":
                    sub = self.module_file("::".join(filter(None, [imp["module"], name])), path)
                if target and target != path:
                    out[local] = ("lazy", (target, name, sub))
                elif sub and sub != path:
                    out[local] = (FILE, sub)
                elif not target:
                    out[local] = (EXTERNAL, None)
        return out

    def binding(self, path: str, name: str) -> Optional[Tuple[str, object]]:
        b = self.bindings(path).get(name)
        if b and b[0] == "lazy":
            target, orig, sub = b[1]
            hit = self.export(target, orig)
            b = (NODE, hit) if hit else ((FILE, sub) if sub else (EXTERNAL, None))
            self._bind[path][name] = b
        return b

    def export(self, path: str, name: str) -> List[str]:
        """Nodes that `name` means when imported from `path`, through re-exports."""
        key = (path, name)
        if key in self._busy:
            return []
        self._busy.add(key)
        try:
            info = self.files[path]
            local = info.default if name == "default" and info.default else info.aliases.get(name, name)
            if local in self.top[path]:
                return self.top[path][local]
            b = self.binding(path, local)
            if b and b[0] == NODE:
                return b[1]  # type: ignore[return-value]
            for imp in info.imports:
                if ["*", "*"] in imp["names"]:
                    target = self.module_file(imp["module"], path)
                    if target and target != path:
                        hit = self.export(target, name)
                        if hit:
                            return hit
            return []
        finally:
            self._busy.discard(key)

    def star_imports(self, path: str, name: str) -> List[str]:
        for imp in self.files[path].imports:
            if ["*", "*"] in imp["names"] and not (imp.get("reexport") and self.files[path].lang == "ts"):
                target = self.module_file(imp["module"], path)
                if target and target != path:
                    hit = self.export(target, name)
                    if hit:
                        return hit
        return []

    def visible_ns(self, path: str, ns: str) -> Set[str]:
        out = {i["module"] for i in self.files[path].imports} | self.global_usings
        parts = ns.split(".")
        return out | {".".join(parts[:i]) for i in range(1, len(parts) + 1)} | {""}

    def find_type(self, name: str, path: str, ns: str = "") -> List[Tuple[str, float]]:
        lang = self.files[path].lang
        local = self.file_types[path].get(name)
        if local:
            return [(local, 1.0)]
        b = self.binding(path, name)
        if b:
            if b[0] == NODE:
                return [(n, 1.0) for n in b[1] if self.nodes[n]["kind"] in TYPE_KINDS]  # type: ignore
            if b[0] == "cs":
                name = b[1]  # type: ignore[assignment]
            elif b[0] == EXTERNAL:
                return []
        if lang in ("ts", "python"):
            return [(n, 0.95) for n in self.star_imports(path, name) if self.nodes[n]["kind"] in TYPE_KINDS]
        cands = self.types.get((lang, name), [])
        if lang == "csharp" and cands:
            vis = self.visible_ns(path, ns)
            seen = [c for c in cands if self.ns_of[c] in vis]
            if seen:
                return [(c, 1.0 / len(seen)) for c in seen[:3]]
        if lang == "rust" and cands:
            star = [n for n in self.star_imports(path, name) if n in cands]
            if star:
                return [(n, 1.0) for n in star]
        return [(c, 0.6 / len(cands)) for c in cands] if 0 < len(cands) <= 3 else []

    def first_type(self, names: Iterable[str], path: str, ns: str) -> List[Tuple[str, float]]:
        for n in names:
            hit = self.find_type(n, path, ns)
            if hit:
                return hit
        return []

    def value_type(self, names: List[str], nid: str, s: Symbol, path: str):
        """Receiver for a variable with these candidate types. EXTERNAL if we know
        it is something outside the repo, None if we simply do not know."""
        hit = self.first_type([n for n in names if not n.startswith("fn:")], path, s.ns)
        if hit:
            return (TYPE, hit)
        calls = [n[3:] for n in names if n.startswith("fn:")]
        if not calls:
            return (EXTERNAL, None)
        if self._depth > 4:
            return None
        self._depth += 1
        try:
            for call in calls:
                recv, _, fn = call.rpartition(".")
                targets: List[str] = []
                if recv:
                    what = self.receiver(recv, nid, s, path)
                    if what and what[0] == EXTERNAL:
                        return what
                    if what and what[0] == TYPE:
                        targets = [m for t, _ in what[1] for m in self.member(t, fn)]
                    elif what and what[0] == FILE:
                        targets = self.export(what[1], fn)
                else:
                    cls = self.enclosing.get(nid)
                    if cls and self.files[path].lang == "csharp":
                        targets = self.member(cls, fn)
                    if not targets:
                        b = self.binding(path, fn)
                        if b and b[0] == EXTERNAL:
                            return (EXTERNAL, None)
                        targets = self.top[path].get(fn) or (b[1] if b and b[0] == NODE else [])  # type: ignore
                for t in targets:
                    f = self.sym_of.get(t)
                    if f is not None and f.ret:
                        hit = self.first_type(f.ret, self.nodes[t]["file"], f.ns)
                        return (TYPE, hit) if hit else (EXTERNAL, None)
            return None
        finally:
            self._depth -= 1

    def member(self, typ: str, name: str, seen: Optional[Set[str]] = None) -> List[str]:
        """Look a member up on a type, then its bases."""
        seen = seen if seen is not None else set()
        if typ in seen:
            return []
        seen.add(typ)
        if name in self.members[typ]:
            return self.members[typ][name]
        for b in self.bases[typ]:
            hit = self.member(b, name, seen)
            if hit:
                return hit
        return []

    def field(self, typ: str, name: str, depth: int = 0) -> Optional[Tuple[List[str], str]]:
        if name in self.fields[typ]:
            return self.fields[typ][name]
        if depth < 6:
            for b in self.bases[typ]:
                hit = self.field(b, name, depth + 1)
                if hit:
                    return hit
        return None

    # -- receivers ---------------------------------------------------------
    def receiver(self, recv: str, nid: str, s: Symbol, path: str):
        """Resolve a dotted receiver to (what, value), or None if unknown."""
        ns, lang = s.ns, self.files[path].lang
        whole = self.binding(path, recv)
        if whole and whole[0] == FILE:
            return whole
        parts = recv.split(".")
        if lang == "rust" and len(parts) > 1 and parts[0] in ("crate", "super", "this"):
            target = self._rs_module(parts, path)
            if target:
                return (FILE, target)
        cur = self._first(parts[0], nid, s, path)
        for part in parts[1:]:
            if cur is None or cur[0] == EXTERNAL:
                return cur
            if cur[0] == TYPE:
                step = None
                for t, conf in cur[1]:
                    f = self.field(t, part)
                    if f:
                        step = self.value_type(f[0], t, self.sym_of.get(t, s), f[1])
                        if step and step[0] == TYPE:
                            step = (TYPE, [(h, c * conf) for h, c in step[1]])
                        break
                    nested = [m for m in self.member(t, part) if self.nodes[m]["kind"] in TYPE_KINDS]
                    if nested:
                        step = (TYPE, [(m, conf) for m in nested])
                        break
                cur = step
            elif cur[0] == FILE:
                hit = self.export(cur[1], part)
                if hit:
                    cur = self._as_receiver(hit)
                else:
                    sep = {"python": ".", "rust": "::"}.get(lang)
                    d, base = posixpath.split(cur[1])
                    inner = posixpath.join(d, part) if base in ("__init__.py", "mod.rs", "lib.rs") else ""
                    nxt = next((c for c in (f"{inner}.py", f"{inner}/__init__.py", f"{inner}.rs",
                                            f"{inner}/mod.rs") if sep and inner and c in self.files), None)
                    cur = (FILE, nxt) if nxt else None
            else:
                return cur  # member of a const object: attribute to the object
        return cur

    def _as_receiver(self, nodes: List[str]):
        types = [n for n in nodes if self.nodes[n]["kind"] in TYPE_KINDS]
        if types:
            return (TYPE, [(t, 1.0) for t in types])
        n = self.nodes[nodes[0]]
        var = self.module_vars.get(n["file"], {}).get(n["name"])
        if var:
            what = self.value_type(var, nodes[0], self.sym_of[nodes[0]], n["file"])
            if what and what[0] == TYPE:
                return what
        return (NODE, nodes)

    def _first(self, name: str, nid: str, s: Symbol, path: str):
        if name == "?":
            return None
        cls = self.enclosing.get(nid)
        if name == "this":
            return (TYPE, [(cls, 1.0)]) if cls else None
        if name == "super":
            if self.files[path].lang == "rust":
                return None
            return (TYPE, [(b, 1.0) for b in self.bases[cls]]) if cls and self.bases[cls] else (EXTERNAL, None)
        if name in s.vars:
            return self.value_type(s.vars[name], nid, s, path)
        if cls and self.files[path].lang == "csharp":  # implicit this
            f = self.field(cls, name)
            if f:
                return self.value_type(f[0], cls, self.sym_of.get(cls, s), f[1])
        hit = self.find_type(name, path, s.ns)
        if hit:
            return (TYPE, hit)
        if name in self.module_vars.get(path, {}):
            what = self.value_type(self.module_vars[path][name], nid, s, path)
            if what and what[0] == TYPE:
                return what
        b = self.binding(path, name)
        if b:
            return self._as_receiver(b[1]) if b[0] == NODE else (b if b[0] != "cs" else None)
        if name in self.top[path]:
            return (NODE, self.top[path][name])
        if self.files[path].lang == "rust":
            target = self._rs_module([name], path)
            if target and target != path:
                return (FILE, target)
        # Not a local, field, import or repo type. A capitalised name (Object,
        # Task, Vec) or a Python builtin is then the platform's, not ours.
        if name[:1].isupper() or (self.files[path].lang == "python" and hasattr(builtins, name)):
            return (EXTERNAL, None)
        return None

    # -- building ----------------------------------------------------------
    def build(self) -> Graph:
        self._index_symbols()
        for nid, s, info in self.syms:
            for ref in s.refs:
                self._resolve(nid, s, info, ref)
        for path, info in self.files.items():
            if info.lang == "csharp":
                continue
            for imp in info.imports:
                targets = {self.module_file(imp["module"], path)}
                for _, local in imp["names"]:
                    b = self.bindings(path).get(local)
                    if b and b[0] == FILE:
                        targets.add(b[1])  # type: ignore[arg-type]
                for t in targets:
                    if t and t != path:
                        self.edge(path, t, "import", 1.0, imp["line"])
        warnings = [f"{p}: {i.warning}" for p, i in self.files.items() if i.warning]
        edges = [[a, b, *v] for (a, b), v in sorted(self.edges.items())]
        stats = {"files": len(self.files), "symbols": sum(n["kind"] != "module" for n in self.nodes.values()),
                 "edges": len(edges), "ambiguous_dropped": self.unresolved,
                 "languages": {l: sum(i.lang == l for i in self.files.values())
                               for l in sorted({i.lang for i in self.files.values()})}}
        return Graph(self.nodes, edges, warnings, stats)

    def _index_symbols(self) -> None:
        self.global_usings = {i["module"] for f in self.files.values() if f.lang == "csharp"
                              for i in f.imports if i.get("global")}
        impls = []
        for path, info in self.files.items():
            for s in info.symbols:
                ns = f"{s.ns}::" if info.lang == "rust" and s.ns else ""
                nid = f"{path}::{ns}{s.qual}" if s.kind != "module" else path
                node = self.nodes.get(nid)
                if node is None:
                    node = self.nodes[nid] = {"name": s.name or posixpath.basename(path),
                                              "qual": ns + s.qual, "kind": s.kind, "file": path,
                                              "ranges": [], "test": s.test}
                elif node["kind"] == "impl" and s.kind != "impl":
                    node["kind"] = s.kind
                node["ranges"].append([s.line, s.end])
                self.syms.append((nid, s, info))
                self.ns_of[nid] = s.ns
                if s.kind == "module":
                    self.module_vars[path] = s.vars
                    continue
                if s.kind == "impl":
                    impls.append((nid, s, info))
                    continue
                if nid not in self.by_name[(info.lang, s.name)]:
                    self.by_name[(info.lang, s.name)].append(nid)
                self.sym_of.setdefault(nid, s)
                if not s.parent and s.kind not in ("suite", "test"):  # titles are not names
                    if nid not in self.top[path][s.name]:
                        self.top[path][s.name].append(nid)
                if s.kind in TYPE_KINDS:
                    self.file_types[path].setdefault(s.name, nid)
                    key = (s.ns, s.qual) if info.lang == "csharp" else (path, ns + s.qual)
                    canon = self.partials.setdefault(key, nid)  # C# partial classes share members
                    if canon == nid and nid not in self.types[(info.lang, s.name)]:
                        self.types[(info.lang, s.name)].append(nid)
                    if canon != nid:
                        self.file_types[path][s.name] = canon
        owner: Dict[Tuple[str, str, str], str] = {}  # (file, ns, qual) -> type node
        for nid, s, info in self.syms:
            if s.kind in TYPE_KINDS and s.kind != "impl":
                key = (s.ns, s.qual) if info.lang == "csharp" else \
                    (info.path, (f"{s.ns}::" if info.lang == "rust" and s.ns else "") + s.qual)
                owner[(info.path, s.ns, s.qual)] = self.partials[key]
        for nid, s, info in impls:
            hit = self.find_type(s.name, info.path, s.ns)
            owner.setdefault((info.path, s.ns, s.qual), hit[0][0] if hit else nid)
        for nid, s, info in self.syms:
            home = owner.get((info.path, s.ns, s.parent)) if s.parent else None
            if s.kind in TYPE_KINDS:
                own = owner[(info.path, s.ns, s.qual)]
                self.enclosing[nid] = own
                for name, types in s.vars.items():
                    self.fields[own].setdefault(name, (types, info.path))
                if own != nid:  # fragment (impl block, partial class) belongs to its type
                    self.edge(nid, own, "type", 1.0, s.line)
                    self.edge(own, nid, "type", 0.5, s.line)
            elif home:
                self.enclosing[nid] = home
            if home and nid not in self.members[home][s.name]:
                self.members[home][s.name].append(nid)
        for nid, s, info in self.syms:
            if s.kind in TYPE_KINDS and s.bases:
                own = self.enclosing[nid]
                for b in s.bases:
                    for t, conf in self.find_type(b, info.path, s.ns):
                        if t != own and t not in self.bases[own]:
                            self.bases[own].append(t)
                            self.edge(own, t, "inherits", conf, s.line)
        for own in list(self.bases):
            for name, mine in list(self.members[own].items()):
                for b in self.bases[own]:
                    for theirs in self.member(b, name):
                        for m in mine:
                            if m != theirs:
                                line = self.nodes[m]["ranges"][0][0]
                                self.edge(m, theirs, "implements", 1.0, line)
                                self.edge(theirs, m, "dispatch", 0.8, line)

    def edge(self, a: str, b: str, kind: str, conf: float, line: int) -> None:
        if a == b:
            return
        old = self.edges.get((a, b))
        if old is None or KIND_WEIGHT[kind] * conf > KIND_WEIGHT[old[0]] * old[1]:
            self.edges[(a, b)] = [kind, round(conf, 2), line]

    def _to_type(self, nid: str, t: str, conf: float, line: int) -> None:
        """Construction: depends on the type and on its constructor."""
        self.edge(nid, t, "new", conf, line)
        for ctor in ("__init__", "constructor", self.nodes[t]["name"]):
            for m in self.member(t, ctor):
                self.edge(nid, m, "new", conf, line)

    def _to_nodes(self, nid: str, nodes: Iterable[str], kind: str, conf: float, line: int) -> None:
        for n in nodes:
            if kind == "call" and self.nodes[n]["kind"] in TYPE_KINDS:
                self._to_type(nid, n, conf, line)
            else:
                self.edge(nid, n, kind, conf, line)

    def _resolve(self, nid: str, s: Symbol, info: FileInfo, ref: list) -> None:
        kind, name, recv, line = ref[:4]
        path, lang, cls = info.path, info.lang, self.enclosing.get(nid)
        if kind == "macro":
            hits = self.by_name.get((lang, name), [])
            hits = [h for h in hits if self.nodes[h]["kind"] == "macro"]
            self._to_nodes(nid, hits[:2], "macro", 0.9, line)
            return
        if kind == "super":
            for b in self.bases.get(cls or "", []):
                self._to_type(nid, b, 1.0, line)
            return
        if recv is None:
            self._bare(nid, s, path, lang, cls, kind, name, line)
            return
        what = self.receiver(recv, nid, s, path)
        if what is not None:
            if what[0] == TYPE:
                found = False
                for t, conf in what[1]:
                    hits = self.member(t, name)
                    if hits:
                        found = True
                        self._to_nodes(nid, hits, kind, conf * 0.95, line)
                    elif recv != "this" and self.field(t, name) is None and kind == "attr":
                        self.edge(nid, t, "attr", conf * 0.7, line)
                if found or kind != "call":
                    return
                if recv.split(".")[0] not in ("this", "super"):
                    for t, conf in what[1]:
                        self.edge(nid, t, "type", conf * 0.8, line)
            elif what[0] == FILE:
                self._to_nodes(nid, self.export(what[1], name), kind, 0.95, line)
                return
            elif what[0] == NODE:
                self._to_nodes(nid, what[1], "attr", 0.9, line)
                return
        if kind == "call":
            self._guess(nid, path, lang, name, line, extension_only=what is not None)

    def _guess(self, nid: str, path: str, lang: str, name: str, line: int, extension_only: bool) -> None:
        """The receiver's type is unknown, so the method name is all we have."""
        cands = [c for c in self.by_name.get((lang, name), [])
                 if self.nodes[c]["kind"] in ("method", "property")]
        if extension_only:
            if lang != "csharp":
                return
            cands = [c for c in cands if c in self.extensions]
        if not cands:
            return
        generic = name.lower() in GENERIC and not extension_only
        if len(cands) > MAX_GUESSES or generic:
            self.unresolved += 1
            return
        linked = {b[1] for b in self.bindings(path).values() if b[0] == FILE} | \
                 {self.nodes[b[1][0]]["file"] for b in self.bindings(path).values()
                  if b[0] == NODE and b[1]} | {path}  # type: ignore[index]
        for c in cands:
            near = self.nodes[c]["file"] in linked or extension_only
            self.edge(nid, c, "call", (0.8 if near else 0.5) / len(cands), line)

    @property
    def extensions(self) -> Set[str]:
        if not hasattr(self, "_ext"):
            self._ext = {n for n, s, _ in self.syms if s.ext}
        return self._ext

    def _bare(self, nid: str, s: Symbol, path: str, lang: str, cls: Optional[str], kind: str,
              name: str, line: int) -> None:
        if kind == "name" and name in s.vars:
            return
        if kind in ("type", "new"):
            found = self.find_type(name, path, s.ns)
            for t, conf in found:
                if kind == "new":
                    self._to_type(nid, t, conf, line)
                else:
                    self.edge(nid, t, "type", conf, line)
            if found:
                return
        if lang == "csharp" and cls:
            outer: Optional[str] = cls
            while outer:
                hits = self.member(outer, name)
                if hits:
                    self._to_nodes(nid, hits, "call" if kind == "call" else "attr", 1.0, line)
                    return
                outer = self._outer(outer)
        local = self.top[path].get(name)
        if local:
            use = "type" if kind == "type" else kind
            self._to_nodes(nid, local, use, 1.0, line)
            return
        b = self.binding(path, name)
        if b:
            if b[0] == NODE:
                self._to_nodes(nid, b[1], kind, 1.0, line)  # type: ignore[arg-type]
            return
        star = self.star_imports(path, name) if lang != "csharp" else []
        if star:
            self._to_nodes(nid, star, kind, 0.9, line)
            return
        if kind == "call" and lang in ("rust", "csharp"):
            cands = [c for c in self.by_name.get((lang, name), []) if self.nodes[c]["kind"] in
                     (("function",) if lang == "rust" else ("function", "method"))]
            if lang == "csharp":  # using static
                static = {i["module"].split(".")[-1] for i in self.files[path].imports if i.get("static")}
                cands = [c for c in cands if self.nodes[c]["qual"].split(".")[0] in static]
            if len(cands) == 1:
                self.edge(nid, cands[0], "call", 0.6, line)
            elif cands:
                self.unresolved += 1

    def _outer(self, typ: str) -> Optional[str]:
        n = self.nodes[typ]
        if "." not in n["qual"]:
            return None
        cand = f"{n['file']}::{n['qual'].rsplit('.', 1)[0]}"
        return cand if cand in self.nodes else None
