"""Fold computed knowledge (weights, coupling, tests) back into cognate files,
write the index, and propose an initial set of cognates."""
from __future__ import annotations

import json
import math
import os
import posixpath
import re
from collections import Counter, defaultdict
from typing import Dict, List, Tuple

from . import blast
from .cognates import Cognate, cognate_dir, fingerprint, gist, with_generated
from .graph import HOME, KIND_WEIGHT, glob_match, read_json, write_atomic
from .sessions import open_gaps


def link(frm: Cognate, to: Cognate) -> str:
    rel = posixpath.relpath(to.rel, posixpath.dirname(frm.rel))
    return f"[{to.name}]({rel})"


def generated(st, c: Cognate, gaps: List[dict]) -> str:
    out: List[str] = ["## Related cognates", ""]
    rows = st.w.neighbours(c.name)
    keep = [r for r in rows if r[1] >= st.cfg["consider_threshold"]][:10]
    if keep:
        out += ["| Cognate | Weight | Verdict | Why |", "|---|---|---|---|"]
        out += [f"| {link(c, st.cogs[b])} | {w:.2f} | {st.w.verdict(w)} | {st.w.evidence(c.name, b)} |"
                for b, w in keep]
    else:
        out.append("None strong enough to list.")
    # Worth stating: things that look related but have proved not to be.
    skips = [b for b, w in rows if w < st.cfg["consider_threshold"] <= st.w.prior(c.name, b)
             and st.w.seen[(c.name, b)] > 0]
    if skips:
        out += ["", "Looks related but has proved safe to skip: " + ", ".join(link(c, st.cogs[b]) for b in skips) + "."]

    mine = set(st.own.files[c.name])
    pairs: Counter = Counter()
    for (a, b), w in st.w.file_links.items():
        if (a in mine) != (b in mine) and not (st.is_test(a) or st.is_test(b)):
            pairs[(a, b)] += w
    if pairs:
        out += ["", "## Strongest links across the boundary", ""]
        out += [f"- `{a}` uses `{b}` ({w:.1f})" for (a, b), w in
                sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0]))[:6]]

    out += ["", "## Tests", ""]
    ids = [n for f in mine for n in st.g.by_file.get(f, []) if not st.g.nodes[n]["test"]]
    reached = blast.walk(st.g, ids, depth=3, floor=0.2) if ids else {}
    scores: Dict[str, float] = defaultdict(float)
    for n, r in reached.items():
        if st.g.nodes[n]["test"]:
            scores[st.g.nodes[n]["file"]] += r["score"]
    best = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    out += [f"- `{f}`" for f, _ in best[:8]]
    if len(best) > 8:
        out.append(f"- and {len(best) - 8} more")
    bare = untested(st, ids)
    if not best and ids:
        out.append("- No test reaches this code, as far as the graph can see.")
    elif bare:
        out.append(f"- Not reached by any test: {', '.join(f'`{b}`' for b in bare[:6])}"
                   + (f" and {len(bare) - 6} more" if len(bare) > 6 else ""))
    elif not ids:
        out.append("- No modelled source here.")
    for gap in gaps:
        out.append(f"- Known gap `{gap['id']}` ({gap['date']}): {gap['text']}")
    return "\n".join(out)


def untested(st, ids: List[str]) -> List[str]:
    """Functions no test reaches, most depended-upon first."""
    if st.tested is None:
        tests = [n for n, a in st.g.nodes.items() if a["test"]]
        st.tested = set(blast.walk(st.g, tests, depth=8, floor=0.05, reverse=False)) if tests else set()
    rows = [n for n in ids if st.g.nodes[n]["kind"] in ("function", "method") and n not in st.tested]
    rows.sort(key=lambda n: (-len(st.g.inc.get(n, {})), n))
    return [st.g.nodes[n]["qual"] for n in rows]


def fold(st) -> List[str]:
    """Rewrite generated sections, the index and weights.json. Returns changed paths."""
    gaps: Dict[str, List[dict]] = defaultdict(list)
    for g in open_gaps(st.w.sessions):
        gaps[st.name(g["cognate"]) or g["cognate"]].append(g)
    changed = []
    for c in st.cogs.values():
        changed += _put(st.root, c.path, with_generated(c, generated(st, c, gaps[c.name])))
    base = os.path.join(st.root, *HOME.split("/"))
    changed += _put(st.root, os.path.join(base, "INDEX.md"), index(st))
    changed += folder_indexes(st)
    changed += _put(st.root, os.path.join(base, "weights.json"), json.dumps(st.w.export(), indent=1) + "\n")
    seen = read_json(verified_path(st.root), {})
    new = {n: seen[n] if n in seen else marks(st, n) for n in sorted(st.cogs)}
    for old, v in seen.items():  # carry the record across a rename
        name = st.name(old)
        if name and old not in st.cogs:
            new[name] = v
    changed += _put(st.root, verified_path(st.root), json.dumps(new, indent=1, sort_keys=True) + "\n")
    return changed


def _put(root: str, path: str, text: str) -> List[str]:
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return []
    except FileNotFoundError:
        pass
    write_atomic(path, text)
    return [os.path.relpath(path, root).replace(os.sep, "/")]


def verified_path(root: str) -> str:
    return os.path.join(root, *HOME.split("/"), "verified.json")


def marks(st, name: str) -> Dict[str, str]:
    return {f: fingerprint(st.g, f) for f in st.own.files[name] if f in st.g.by_file}


def drift(st, name: str) -> List[str]:
    """Files whose symbols changed since someone last vouched for the cognate."""
    old = read_json(verified_path(st.root), {}).get(name)
    if old is None:
        return []
    cur = marks(st, name)
    return [f"{f} ({'new' if f not in old else 'gone' if f not in cur else 'symbols changed'})"
            for f in sorted(set(old) | set(cur)) if old.get(f) != cur.get(f)]


def parts_of(st, parent: str) -> List[Cognate]:
    return [c for n, c in sorted(st.cogs.items()) if posixpath.dirname(n) == parent]


def index(st) -> str:
    """Top-level concerns only, so that one read shows the whole repository."""
    out = ["# Agent context index", "",
           "<!-- Generated by agentcontext refresh. Do not edit. -->", "",
           "One line per concern. `name/` has parts, listed after it and described in cognates/name/_index.md.",
           "Each concern is cognates/NAME.md, or cognates/NAME/index.md when it has parts. `lookup WORDS` searches them all.", ""]
    for n, c in sorted(st.cogs.items()):
        if "/" in n:
            continue
        kids = [k.name.rsplit("/", 1)[1] for k in parts_of(st, n)]
        out.append(f"- {n}{'/' if kids else ''}: {gist(c) or '(no summary)'}" + (f" Parts: {', '.join(kids)}" if kids else ""))
    tags = sorted({t for c in st.cogs.values() for t in c.items("tags")})
    if tags:
        out += ["", "Tags (`lookup TAG`): " + ", ".join(tags)]
    return "\n".join(out) + "\n"


def folder_index(st, parent: str) -> str:
    """The parts of one concern: a map of file to tags, then one block each,
    marked so that it can be cut out by name."""
    kids = parts_of(st, parent)
    names = [k.name.rsplit("/", 1)[1] for k in kids]
    out = [f"# Parts of {parent}", "",
           "<!-- Generated by agentcontext refresh. Do not edit. -->", "",
           "index.md is the overview. Each part's block runs from `@@ part` to `@@ end part`.", ""]
    out += [f"{s}.md -> {', '.join(k.items('tags')) or '-'}" for s, k in zip(names, kids)]
    for s, k in zip(names, kids):
        out += ["", f"@@ {s}", gist(k, 200) or "(no summary)"]
        if k.items("terms"):
            out.append("terms: " + ", ".join(k.items("terms")[:10]))
        deeper = [d.name.rsplit("/", 1)[1] for d in parts_of(st, k.name)]
        if deeper:
            out.append(f"parts: {', '.join(deeper)} (see {s}/_index.md)")
        out.append(f"@@ end {s}")
    return "\n".join(out) + "\n"


def folder_indexes(st) -> List[str]:
    parents = {posixpath.dirname(n) for n in st.cogs if "/" in n}
    changed, wanted = [], set()
    for p in sorted(parents):
        path = os.path.join(cognate_dir(st.root), *p.split("/"), "_index.md")
        wanted.add(os.path.normcase(path))
        changed += _put(st.root, path, folder_index(st, p))
    for d, _, files in os.walk(cognate_dir(st.root)):  # left behind by a rename or merge
        path = os.path.join(d, "_index.md")
        if "_index.md" in files and os.path.normcase(path) not in wanted:
            os.remove(path)
            changed.append(os.path.relpath(path, st.root).replace(os.sep, "/"))
    return changed


def expected(files: int) -> Tuple[int, int]:
    """Roughly how many concerns a code base of this size tends to have. A
    sanity check on a list of cognates, not a target."""
    low = max(3, round(math.sqrt(files)))
    return low, round(low * 1.7)


COMMON = set("""added adding fixed fixes issue issues that when with from this have been were will would could should into
also some only using used uses does doesn didn not wasn new now support supported supports method methods property properties
class version value values incorrect incorrectly correctly wrong caused causing cause causes throw throws thrown exception error
errors same other than then more most which where after before while there their they them each both between bug features minor
updated changed changes change removed certain cases case handling handled instead being under over file files function functions
excel public parameter parameters return returned returns result set sets get gets name names null default multiple""".split())
DOC = re.compile(r"\.(md|markdown|rst|adoc|txt)$", re.I)
DOC_NAME = re.compile(r"readme|feature|changelog|changes|release|history|news|whats?.?new|architecture|design|overview|guide|"
                      r"index|toc|summary|roadmap|contributing", re.I)
NOT_DOC = re.compile(r"license|licence|notice|copying|requirements|robots|cmakelists|(^|/)(node_modules|vendor|third.?party|"
                     r"fixtures?|testdata|resources|\.github|\.claude)/", re.I)


def documents(st, most: int = 25, lines: int = 25) -> List[dict]:
    """Readmes and feature documentation, outlined. What the authors say the
    product does is evidence of its concerns that coupling cannot show."""
    found = []
    for f in st.all_files:
        base = posixpath.basename(f)
        folder = re.search(r"(^|/)(docs?|documentation|wiki|adr|rfcs?)/", f, re.I)
        if DOC.search(f) and not NOT_DOC.search(f) and not st.is_test(f) and (folder or DOC_NAME.search(base)):
            found.append((0 if DOC_NAME.search(base) else 1, f.count("/"), f))
    out = []
    for _, _, f in sorted(found):
        try:
            with open(os.path.join(st.root, f), encoding="utf-8-sig", errors="replace") as fh:
                text = fh.read(400_000).splitlines()
        except OSError:
            continue
        heads, fenced = [], False
        for i, ln in enumerate(text):
            fenced ^= ln.lstrip().startswith("```")
            under = i + 1 < len(text) and re.match(r"(=+|-{3,}|~{3,})\s*$", text[i + 1]) and re.match(r"\w", ln)
            if not fenced and (re.match(r"#{1,4}\s+\S", ln) or under):
                heads.append(ln.lstrip("# ").strip())
        # Feature lists are often bullets rather than headings.
        points = [m.group(1) for m in (re.match(r"\s*[-*+]\s+(.{3,})", ln) for ln in text) if m]
        clean = lambda xs: [re.sub(r"\[([^\]]*)\]\([^)]*\)|[*`]", r"\1", x)[:90] for x in dict.fromkeys(xs)]  # noqa: E731
        # A changelog is the best evidence there is: what the product gained, and
        # what kept breaking. Too long to outline, so say what it talks about.
        words: Counter = Counter()
        for p in points if len(points) > 60 else []:
            words.update({w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{3,}", p)} - COMMON)
        out.append({"path": f, "topics": [f"{w} {n}" for w, n in words.most_common(70) if n > 2], "headings": clean(heads)[:lines], "points": clean(points)[:lines],
                    "omitted": max(0, len(set(heads)) - lines) + max(0, len(set(points)) - lines)})
        if len(out) >= most:
            break
    return out


def landmarks(st, within: str = "") -> Dict[str, List[str]]:
    """The biggest and the most often changed source files. Both tend to hold
    several concerns, or one that keeps causing trouble."""
    size = {f: max((r[1] for n in ids for r in st.g.nodes[n]["ranges"]), default=0) for f, ids in st.g.by_file.items()
            if not st.is_test(f) and (not within or glob_match(f, within))}
    churn = Counter(f for group in st.w.commits for f in group if f in size)
    return {"largest": [f"{f} ({n} lines)" for f, n in sorted(size.items(), key=lambda x: (-x[1], x[0]))[:15]],
            "most_changed": [f"{f} ({n} commits)" for f, n in churn.most_common(15) if n > 1]}


def test_areas(st) -> List[Tuple[str, int]]:
    """Test folders: the areas someone thought worth checking on their own."""
    return Counter(posixpath.dirname(f) or "." for f in st.g.by_file if st.is_test(f)).most_common(40)


def facets(files: List[str], base: str) -> List[str]:
    """What a big cluster is made of: its folders, and for files lying side by
    side, the words their names start with. Hints for dividing it."""
    dirs = Counter(posixpath.dirname(f) for f in files)
    out = [f"{d[len(base):].strip('/') or d}/ {n}" for d, n in dirs.most_common(12) if d != base] if len(dirs) > 1 else []
    flat = [posixpath.basename(f).split(".")[0] for f in files if posixpath.dirname(f) == dirs.most_common(1)[0][0]]
    stems: Counter = Counter()
    for name in flat:
        words = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", name)
        stems.update({"".join(words[:n]) for n in (1, 2, 3) if len(words) > n})
    names = [(s, n) for s, n in stems.items() if 3 <= n <= 0.6 * len(flat)]
    out += [f"{s}* {n}" for s, n in sorted(names, key=lambda x: (-x[1], x[0]))[:12]]
    return out


def suggest(st, most: int = 0, within: str = "") -> List[dict]:
    """Cluster source files by coupling, starting from directories."""
    files = [f for f in st.g.by_file if not st.is_test(f) and (not within or glob_match(f, within))]
    near: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for (a, b), w in st.w.file_links.items():
        near[a][b] += math.log1p(w)
        near[b][a] += math.log1p(w)
    known = set(files)
    for group in st.w.commits:
        group = [f for f in group if f in known]
        for a in group:
            for b in group:
                if a != b:
                    near[a][b] += 1 / len(group)
    # Files everything uses would drag unrelated clusters together.
    dirs = {f: posixpath.dirname(f) for f in files}
    spread = {f: len({dirs.get(o, o) for o in near[f]}) for f in files}
    hub_at = max(6, sorted(spread.values())[int(len(files) * 0.98)]) if files else 0
    hubs = {f for f in files if spread[f] >= hub_at}
    lab = dict(dirs)
    size = Counter(lab.values())
    for _ in range(12):
        moved = 0
        for f in files:
            pull: Dict[str, float] = defaultdict(float)
            pull[lab[f]] += 0.01
            for o, w in near[f].items():
                if o in lab and o not in hubs:
                    pull[lab[o]] += w
            total = sum(pull.values())
            score = {k: v / total + (0.5 if k == dirs[f] else 0) - 0.15 * size[k] / len(files)
                     for k, v in pull.items()}
            best = max(sorted(score), key=lambda k: score[k])
            if best != lab[f] and score[best] > score.get(lab[f], 0) + 1e-9:
                size[lab[f]] -= 1
                size[best] += 1
                lab[f], moved = best, moved + 1
        if not moved:
            break
    groups: Dict[str, List[str]] = defaultdict(list)
    for f in files:
        groups[lab[f]].append(f)
    links: Dict[Tuple[str, str], float] = defaultdict(float)
    for a in files:
        for b, w in near[a].items():
            if b in lab and lab[a] != lab[b]:
                links[(lab[a], lab[b])] += w
    # Absorb scraps; anything larger only if the caller set a limit. Folding real
    # clusters together to shorten the list is how concerns get lost.
    while len(groups) > 1:
        small = min(groups, key=lambda k: (len(groups[k]), k))
        if len(groups[small]) >= 3 and (not most or len(groups) <= most):
            break
        ties = {b: w / math.sqrt(len(groups[b])) for (a, b), w in links.items() if a == small and b in groups}
        parent = [k for k in groups if k != small]
        into = max(sorted(ties), key=lambda k: ties[k]) if ties else \
            max(sorted(parent), key=lambda k: len(posixpath.commonprefix([k + "/", small + "/"])))
        groups[into] += groups.pop(small)
        for (a, b), w in list(links.items()):
            if small in (a, b):
                del links[(a, b)]
                a, b = into if a == small else a, into if b == small else b
                if a != b:
                    links[(a, b)] += w
    out = []
    for key, members in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        ids = [n for f in members for n in st.g.by_file[f] if st.g.nodes[n]["kind"] != "module"]
        inside = set(members)
        weight = {n: sum(KIND_WEIGHT[e[0]] * e[1] for e in st.g.inc.get(n, {}).values()) for n in ids}
        top = sorted(ids, key=lambda n: (-weight[n], n))[:8]
        by_dir = defaultdict(list)
        for f in members:
            by_dir[dirs[f]].append(f)
        globs = []
        for d, fs in sorted(by_dir.items()):
            whole = [f for f in files if dirs[f] == d]
            globs += [f"{d}/*" if d else "*"] if len(fs) == len(whole) and len(fs) > 1 else sorted(fs)
        near_to = sorted(((w, b) for (a, b), w in links.items() if a == key and b in groups), reverse=True)[:4]
        tests = Counter(a for (a, b), _ in st.w.file_links.items() if b in inside and st.is_test(a))
        out.append({"around": key or ".", "files": len(members), "globs": globs,
                    "made_of": facets(members, key) if len(members) > (8 if within else 25) else [],
                    "symbols": [st.g.nodes[n]["qual"] for n in top],
                    "linked_to": [b or "." for _, b in near_to],
                    "shared_hubs": sorted(inside & hubs), "tests": [t for t, _ in tests.most_common(4)]})
    return out
