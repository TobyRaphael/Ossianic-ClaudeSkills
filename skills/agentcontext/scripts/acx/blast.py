"""Blast radius: what a change reaches, walking the relationship graph."""
from __future__ import annotations

import heapq
import os
import re
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .graph import KIND_WEIGHT, Graph, GitError, git

HOP_DECAY = 0.85
TIERS = ((0.55, "strong"), (0.25, "likely"), (0.0, "possible"))


def tier(score: float) -> str:
    return next(name for floor, name in TIERS if score >= floor)


def find_symbols(g: Graph, query: str) -> List[str]:
    """Resolve what a person or agent would type: a path, path:line, node id,
    Qualified.name, or bare name. Exact matches win over suffix matches."""
    q = query.replace("\\", "/")
    q = q[2:] if q.startswith("./") else q
    if q in g.nodes:
        return [q]
    m = re.match(r"(.+?):(\d+)$", q)
    if m and m.group(1) in g.by_file:
        return at_lines(g, m.group(1), [(int(m.group(2)), int(m.group(2)))])
    if "::" in q and q.split("::", 1)[0] in g.by_file:
        path, rest = q.split("::", 1)
        return [n for n in g.by_file[path] if g.nodes[n]["qual"].endswith(rest)]
    dotted = re.sub(r"\(\)$", "", q).replace("::", ".")
    for test in (lambda n: n["qual"].replace("::", ".") == dotted,
                 lambda n: n["qual"].replace("::", ".").endswith("." + dotted),
                 lambda n: n["name"].lower() == dotted.lower()):
        hits = [i for i, n in g.nodes.items() if n["kind"] != "module" and test(n)]
        if hits:
            return hits
    return [p for p in g.by_file if p.endswith("/" + q)]


def at_lines(g: Graph, path: str, spans: Iterable[Tuple[int, int]]) -> List[str]:
    """Innermost symbols overlapping the given line spans."""
    out: Set[str] = set()
    for a, b in spans:
        hits = []
        for nid in g.by_file.get(path, []):
            n = g.nodes[nid]
            if n["kind"] == "module":
                continue
            for s, e in n["ranges"]:
                if s <= b and e >= a:
                    hits.append((s, e, nid))
        # Keep a container only where the change is outside all of its members.
        for s, e, nid in hits:
            inner = [(max(x, a), min(y, b)) for x, y, o in hits
                     if o != nid and s <= x and y <= e and (x, y) != (s, e)]
            covered = {ln for x, y in inner for ln in range(x, y + 1)}
            if any(ln not in covered for ln in range(max(s, a), min(e, b) + 1)):
                out.add(nid)
        if not hits and path in g.nodes:
            out.add(path)
    return sorted(out)


def diff_targets(g: Graph, root: str, base: str) -> Tuple[List[str], List[str]]:
    """Symbols touched since base (working tree included), and changed files
    the graph does not model."""
    text = git(root, "diff", "--unified=0", "--no-color", "--no-ext-diff", "--no-renames",
               "--src-prefix=a/", "--dst-prefix=b/", base, "--", check=True)
    spans: Dict[str, List[Tuple[int, int]]] = defaultdict(list)
    path, old = None, ""
    for line in text.splitlines():
        if line.startswith("--- "):
            old = line[6:].rstrip("\t")
        elif line.startswith("+++ "):
            path = old if line.startswith("+++ /dev/null") else line[6:].rstrip("\t")
            spans[path]
        elif line.startswith("@@") and path:
            m = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))?", line)
            if m:
                start, count = int(m.group(1)), int(m.group(2) or 1)
                spans[path].append((start, start + max(count, 1) - 1))
    for p in git(root, "ls-files", "-o", "--exclude-standard", "-z").split("\0"):
        if p:
            spans[p] = [(1, 10 ** 9)]
    ids, other = set(), []
    for p, sp in spans.items():
        if p in g.by_file:
            ids.update(g.by_file[p] if sp == [(1, 10 ** 9)] else at_lines(g, p, sp))
        else:
            other.append(p)
    return sorted(ids), sorted(other)


def expand(g: Graph, ids: Iterable[str]) -> Set[str]:
    """Changing a type or file means changing what is inside it."""
    out: Set[str] = set()
    for nid in ids:
        n = g.nodes[nid]
        out.add(nid)
        if n["kind"] == "module":
            out.update(g.by_file[n["file"]])
        elif n["kind"] in ("class", "interface", "enum", "impl", "suite"):
            pre = n["qual"] + "."
            out.update(o for o in g.by_file[n["file"]] if g.nodes[o]["qual"].startswith(pre))
    return out


def walk(g: Graph, ids: Iterable[str], depth: int = 4, floor: float = 0.1,
         reverse: bool = True) -> Dict[str, dict]:
    """Best-first traversal. Each reached node gets the score of its strongest
    path, the number of hops, and the edge that brought us there."""
    seeds = set(ids)
    best: Dict[str, dict] = {}
    heap = [(-1.0, 0, nid, "", "") for nid in sorted(seeds)]
    adj = g.inc if reverse else g.out
    done: Set[str] = set()
    while heap:
        neg, hops, nid, via, kind = heapq.heappop(heap)
        if nid in done:
            continue
        done.add(nid)
        if nid not in seeds:
            best[nid] = {"score": round(-neg, 3), "hops": hops, "via": via, "kind": kind}
        if hops >= depth:
            continue
        for other, (k, conf, _line) in adj[nid].items():
            if other in done:
                continue
            # Importing a file matters only when the file as a whole changed.
            if k == "import" and nid not in seeds:
                continue
            # impl -> interface -> sibling impl is not a real path: changing one
            # implementation does not change the others.
            if {kind, k} == {"dispatch", "implements"}:
                continue
            score = -neg * conf * KIND_WEIGHT[k] * (HOP_DECAY if hops else 1.0)
            if score >= floor:
                heapq.heappush(heap, (-score, hops + 1, other, nid, k))
    return best


def blast(g: Graph, ids: Iterable[str], depth: int = 4, floor: float = 0.1) -> dict:
    ids = [i for i in ids if i in g.nodes]
    seeds = expand(g, ids)
    reached = walk(g, seeds, depth, floor)
    files: Dict[str, float] = defaultdict(float)
    impacted, tests = [], []
    for nid, r in sorted(reached.items(), key=lambda kv: (-kv[1]["score"], kv[0])):
        n = g.nodes[nid]
        row = {"id": nid, "line": n["ranges"][0][0], "tier": tier(r["score"]), **r}
        (tests if n["test"] else impacted).append(row)
        files[n["file"]] = max(files[n["file"]], r["score"])
    return {"targets": ids, "impacted": impacted, "tests": tests,
            "files": dict(sorted(files.items(), key=lambda kv: (-kv[1], kv[0]))),
            "seed_files": sorted({g.nodes[i]["file"] for i in ids}),
            "untested": [i for i in ids if not tests and not g.nodes[i]["test"]]}


def label(g: Graph, nid: str) -> str:
    return nid if g.nodes[nid]["kind"] != "module" else f"{nid} (file scope)"


def render(g: Graph, res: dict, limit: int) -> str:
    out = [f"Targets ({len(res['targets'])}):"]
    out += [f"  {label(g, t)}  [{g.nodes[t]['kind']}, line {g.nodes[t]['ranges'][0][0]}]"
            for t in res["targets"][:limit]]
    if len(res["targets"]) > limit:
        out.append(f"  ... {len(res['targets']) - limit} more")
    for title, rows in (("Impacted code", res["impacted"]), ("Tests that exercise it", res["tests"])):
        out.append(f"\n{title} ({len(rows)}):" + ("" if rows else " none found"))
        for r in rows[:limit]:
            out.append(f"  {r['tier']:<8} {r['score']:.2f}  {label(g, r['id'])}:{r['line']}"
                       f"  ({r['kind']} -> {g.nodes[r['via']]['qual'] or os.path.basename(r['via'])})")
        if len(rows) > limit:
            out.append(f"  ... {len(rows) - limit} more (raise --limit, or use --json)")
    if res["untested"] and res["targets"]:
        out.append("\nNo test in the graph reaches these targets. Treat that as a testing gap to check.")
    return "\n".join(out)


def add_target_args(p) -> None:
    p.add_argument("targets", nargs="*", help="symbol, Type.method, path, or path:line")
    p.add_argument("--diff", nargs="?", const="HEAD", metavar="BASE",
                   help="use symbols changed since BASE (default HEAD), including the working tree")


def resolve_targets(g: Graph, root: str, targets: List[str], diff: Optional[str]) -> Tuple[List[str], List[str]]:
    """Returns (node ids, notes for the reader)."""
    ids: List[str] = []
    notes: List[str] = []
    for t in targets:
        hits = find_symbols(g, t)
        if not hits:
            notes.append(f"no match for '{t}'")
        elif len(hits) > 1:
            notes.append(f"'{t}' matched {len(hits)} symbols; use path::Name to narrow it")
        ids += hits
    if diff:
        try:
            found, other = diff_targets(g, root, diff)
        except GitError as e:
            raise SystemExit(f"error: cannot diff against {diff}: {e}")
        ids += found
        if other:
            notes.append(f"{len(other)} changed file(s) not modelled by the graph: " + ", ".join(other[:8]))
    return list(dict.fromkeys(ids)), notes
