"""Keep cognates true as code moves: what a session or a run of commits owes the
map, and what a merge may have done to it.

What an update covered is recorded as the commits it had seen, one small file
each, so it survives branching: after a merge the uncovered commits are simply
those reachable from HEAD and from no recorded commit."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Set, Tuple

from . import blast, fold
from .cognates import _GEN, ANCHOR, Cognate, parse_frontmatter, stale_references
from .graph import HOME, cache_dir, git, read_json, write_atomic
from .sessions import now

MARKER = re.compile(r"^(<{7}|={7}|>{7}|\|{7})( |$)", re.M)


def words_of(text: str) -> str:
    """A cognate file without its generated part, for comparing prose."""
    return _GEN.sub("\n", text.lstrip("\ufeff").replace("\r\n", "\n")).strip()


def prose_hash(c: Cognate) -> str:
    with open(c.path, encoding="utf-8-sig") as f:
        return hashlib.sha1(words_of(f.read()).encode()).hexdigest()[:12]


def prose_hashes(st) -> Dict[str, str]:
    return {n: prose_hash(c) for n, c in st.cogs.items()}


# -- what changed code asks of the map ------------------------------------------
def assess(st, files: Iterable[str], symbols: Set[str]) -> Dict[str, dict]:
    """For each cognate that owns some of the files: does its text need another
    look? It does if symbols came or went, if one its prose names was edited, or
    if it now points at something gone."""
    files = set(files)
    out: Dict[str, dict] = {}
    for f in sorted(files):
        for n in st.own.primary(f):
            out.setdefault(n, {"files": [], "why": []})["files"].append(f)
    by_file = defaultdict(set)
    for s in symbols:
        by_file[st.g.nodes[s]["file"]].add(st.g.nodes[s]["qual"].replace("::", "."))
    exists = lambda p: os.path.exists(os.path.join(st.root, p))  # noqa: E731
    for n, c in st.cogs.items():
        named = []
        for ref in dict.fromkeys(ANCHOR.findall(c.body)):
            path, _, sym = ref.partition("::")
            sym = sym.replace("::", ".").rstrip("()")
            if sym and path in files and any(q == sym or q.endswith("." + sym) for q in by_file[path]):
                named.append(sym)
        gone = [r for r in stale_references(c, st.g, exists) if r.partition("::")[0] in files]
        if not (n in out or named or gone):
            continue
        row = out.setdefault(n, {"files": [], "why": []})
        row["why"] += [f"moved: {d}" for d in fold.drift(st, n) if d.rsplit(" (", 1)[0] in row["files"]]
        if named:
            row["why"].append("its text names code that was edited: " + ", ".join(named[:8]))
        if gone:
            row["why"].append("its text refers to code that is gone: " + ", ".join(gone[:8]))
    return out


def homes(st, files: List[str]) -> List[Tuple[str, str]]:
    """Files no cognate covers, and the cognate each is most tied to."""
    rows = []
    for f in files:
        tie: Counter = Counter()
        for other, w, _ in st.w.file_neighbours(f)[:25]:
            for n in st.own.primary(other):
                tie[n] += w
        rows.append((f, ", ".join(n for n, _ in tie.most_common(2))))
    return rows


def mark(st, rows: Dict[str, List[str]]) -> None:
    """Vouch for cognates, but only as far as the files that were looked at."""
    seen = read_json(fold.verified_path(st.root), {})
    for n, files in rows.items():
        cur, old = fold.marks(st, n), dict(seen.get(n, {}))
        for f in files:
            old.pop(f, None)
            if f in cur:
                old[f] = cur[f]
        seen[n] = old if n in seen else cur
    write_atomic(fold.verified_path(st.root), json.dumps(seen, indent=1, sort_keys=True) + "\n")


# -- commits since the last update ----------------------------------------------
def record_dir(root: str) -> str:
    return os.path.join(root, *HOME.split("/"), "updates")


def records(root: str) -> List[Tuple[str, List[str]]]:
    return [(p, read_json(p, {}).get("heads", [])) for p in glob.glob(os.path.join(glob.escape(record_dir(root)), "*.json"))]


def commit_id(root: str, ref: str) -> str:
    return git(root, "rev-parse", "-q", "--verify", ref + "^{commit}").strip()


def baseline(root: str) -> List[str]:
    """Commits whose history the map already reflects."""
    known = [h for _, hs in records(root) for h in hs if commit_id(root, h)]
    if known:
        return sorted(set(known))
    # Never updated: whoever last wrote cognates had the code of that moment.
    last = git(root, "log", "-n1", "--format=%H", "--", f"{HOME}/cognates").strip()
    return [last or commit_id(root, "HEAD")] if commit_id(root, "HEAD") else []


def is_code(path: str) -> bool:
    return not path.startswith(".claude/")


def pending(root: str) -> Tuple[List[dict], List[dict]]:
    """(commits, merges) the map has not taken in. Left out: commits a session
    recorded, and ones whose files are as some recorded commit had them (a
    squash or rebase of work that was already covered)."""
    base = baseline(root)
    if not base:
        return [], []
    text = git(root, "log", "-c", "--name-only", "--no-renames", "--format=%x01%H%x02%P%x02%s%x02", "HEAD", "--not", *base)
    rows = []
    for chunk in text.split("\x01")[1:]:
        sha, parents, subject, names = chunk.split("\x02", 3)
        rows.append({"sha": sha, "parents": parents.split(), "subject": subject,
                     "names": [n for n in names.split("\n") if n]})
    covered: Set[str] = set()
    for r in rows:
        for p in r["names"]:
            if p.startswith(f"{HOME}/updates/") and len(r["parents"]) > 1:
                covered.add(r["sha"])  # assessed while the merge was being made
            if not p.startswith(f"{HOME}/sessions/"):
                continue
            try:
                s = json.loads(git(root, "show", f"{r['sha']}:{p}") or "{}")
            except ValueError:
                continue
            mine = set(s.get("changed_files", []))
            line = {r["sha"]}
            if s.get("head") and commit_id(root, s["head"]):
                line |= set(git(root, "rev-list", "--first-parent", f"{s['head']}..{r['sha']}").split())
            covered |= {o["sha"] for o in rows if o["sha"] in line and len(o["parents"]) < 2
                        and set(filter(is_code, o["names"])) <= mine}
    commits, merges = [], []
    for r in rows:
        r["files"] = [f for f in r["names"] if is_code(f)]
        if r["sha"] in covered:
            continue
        if len(r["parents"]) > 1:
            merges.append(r)
        elif r["files"] and not any(not git(root, "diff", "--name-only", h, r["sha"], "--", *r["files"]).strip()
                                    for h in base if len(r["files"]) <= 200):
            commits.append(r)
    return commits, merges


def merging(root: str) -> Optional[dict]:
    """A merge that is under way, as if it were a commit."""
    other = commit_id(root, "MERGE_HEAD")
    return {"sha": "", "parents": [commit_id(root, "HEAD"), other], "subject": "merge in progress"} if other else None


def changed_symbols(st, bases: List[str], files: Set[str]) -> Set[str]:
    """Symbols that differ from every base. After a merge, one that matches
    either side was already dealt with there."""
    sets = [set(blast.diff_targets(st.g, st.root, b)[0]) for b in bases]
    both = set.intersection(*sets) if sets else set()
    return {s for s in both if st.g.nodes[s]["file"] in files}


# -- merges ---------------------------------------------------------------------
class Tree:
    """Files as a commit, or the working tree (ref ''), has them."""

    def __init__(self, root: str, ref: str):
        self.root, self.ref = root, ref
        self.blobs = {}
        if ref:
            for row in git(root, "ls-tree", "-r", "-z", ref).split("\0"):
                meta, _, path = row.partition("\t")
                if path:
                    self.blobs[path] = meta.split()[2]

    def blob(self, path: str) -> str:
        if not self.ref and path not in self.blobs:
            full = os.path.join(self.root, path)
            self.blobs[path] = git(self.root, "hash-object", "--", path).strip() if os.path.isfile(full) else ""
        return self.blobs.get(path, "")

    def text(self, path: str) -> str:
        if self.ref:
            return git(self.root, "show", f"{self.ref}:{path}") if path in self.blobs else ""
        try:
            with open(os.path.join(self.root, path), encoding="utf-8-sig") as f:
                return f.read()
        except OSError:
            return ""


def _lines(text: str) -> List[str]:
    return [ln.strip() for ln in words_of(text).split("\n") if ln.strip()]


def _intent(root: str, base: str, side: str, paths: List[str], name: str, tree: Tree, old: Tree) -> List[str]:
    """Why this side changed things: its sessions say so best, then its commits."""
    out = []
    for p in sorted(set(tree.blobs) - set(old.blobs)):
        if p.startswith(f"{HOME}/sessions/"):
            try:
                s = json.loads(tree.text(p) or "{}")
            except ValueError:
                continue
            if name in s.get("needed", []):
                out.append("session: " + s.get("task", "") + (f" ({s['note']})" if s.get("note") else ""))
    log = git(root, "log", "--no-merges", "-n6", "--format=%h %s", f"{base}..{side}", "--", *paths)
    return out[:4] + ["commit " + ln for ln in log.splitlines()]


def assess_merge(st, m: dict) -> Dict[str, dict]:
    """Cognates a merge may have garbled or made stale. Compares four versions
    of both the text and the code: the common ancestor, each side, the result."""
    root, out = st.root, {}
    result, first = Tree(root, m["sha"]), m["parents"][0]
    for other in m["parents"][1:]:
        base = git(root, "merge-base", first, other).strip()
        if not base:
            continue
        old, trees = Tree(root, base), (Tree(root, first), Tree(root, other))
        moved = [{p for p in set(t.blobs) | set(old.blobs) if t.blob(p) != old.blob(p)} for t in trees]
        code = [defaultdict(list), defaultdict(list)]
        for i in (0, 1):
            for p in filter(is_code, moved[i]):
                for n in st.own.primary(p):
                    code[i][n].append(p)
        for n, c in st.cogs.items():
            was, wrote = _lines(old.text(c.rel)), [c.rel in moved[i] and
                                                   _lines(trees[i].text(c.rel)) != _lines(old.text(c.rel)) for i in (0, 1)]
            if not any(wrote) and not (code[0][n] and code[1][n]):
                continue
            now_lines = _lines(result.text(c.rel))
            said = [[ln for ln in _lines(trees[i].text(c.rel)) if ln not in was] if wrote[i] else [] for i in (0, 1)]
            kept = [[ln for ln in s if ln in now_lines] for s in said]
            lost = [[ln for ln in s if ln not in now_lines] for s in said]
            # Lines one side deleted that are back in the result.
            back = [[ln for ln in was if ln not in _lines(trees[i].text(c.rel)) and ln in now_lines] if wrote[i] else []
                    for i in (0, 1)]
            won: Dict[str, str] = {}
            for p in sorted(set(code[0][n]) | set(code[1][n])):
                r = result.blob(p)
                a, b = trees[0].blob(p), trees[1].blob(p)
                won[p] = "same on both" if a == b else "A" if r == a else "B" if r == b else "combined"
            why, must = [], False
            if wrote[0] and wrote[1]:
                why.append("both sides rewrote this text")
                must = True
            for i, me, you in ((0, "A", "B"), (1, "B", "A")):
                dropped = [p for p in code[i][n] if won[p] == you]
                theirs = [p for p in code[1 - i][n] if won[p] != me and won[p] != "same on both"]
                if wrote[i] and theirs:
                    why.append(f"{me}'s text was written without {you}'s change to {', '.join(theirs[:4])}")
                    must = True
                if kept[i] and dropped:
                    why.append(f"{me}'s text stayed, but its change to {', '.join(dropped[:4])} was not taken")
                    must = True
                if (lost[i] or back[i]) and any(won[p] in (me, "combined") for p in code[i][n]):
                    why.append(f"{me}'s code was taken, but part of what {me} wrote about it was not")
                    must = True
            mixed = [p for p, w in won.items() if w == "combined"]
            if not why and mixed:
                why.append("both sides changed " + ", ".join(mixed[:4]) + "; nobody has described the combination")
            if not why:
                continue
            out[n] = {"why": why, "must": must, "files": sorted(won), "won": won, "kept": kept, "lost": lost, "back": back,
                      "intent": [_intent(root, base, ref, code[i][n] + [c.rel], n, trees[i], old)
                                 for i, ref in enumerate((first, other))],
                      # Someone may have straightened the text out since.
                      "since": bool(m["sha"]) and _lines(Tree(root, "").text(c.rel)) != now_lines}
            if out[n]["since"]:
                out[n]["must"] = False
    return out


def repair_generated(root: str) -> List[str]:
    """A conflicted verified.json must not stop the work. Keep only what both
    sides vouch for in the same words; the rest will be reported as moved."""
    path = fold.verified_path(root)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        json.loads(text)
        return []
    except FileNotFoundError:
        return []
    except ValueError:
        pass
    rel = f"{HOME}/verified.json"
    sides = []
    for ref in ("HEAD", "MERGE_HEAD", "HEAD^2"):
        try:
            sides.append(json.loads(git(root, "show", f"{ref}:{rel}")))
        except ValueError:
            continue
    a, b = (sides + [{}, {}])[:2]
    out = {n: {f: v for f, v in a.get(n, {}).items() if b.get(n, {}).get(f) == v} for n in set(a) | set(b)}
    write_atomic(path, json.dumps(out, indent=1, sort_keys=True) + "\n")
    return [rel]


def garbled(st) -> Dict[str, List[str]]:
    """Damage a text merge leaves: conflict markers, sections there twice."""
    out = {}
    for n, c in st.cogs.items():
        with open(c.path, encoding="utf-8-sig") as f:
            text = words_of(f.read())
        _, body, problems = parse_frontmatter(text)
        why = list(problems)
        if MARKER.search(text):
            why.append("conflict markers are still in the file")
        twice = [h for h, k in Counter(re.findall(r"^#{1,3} .+", re.sub(r"```.*?```", "", body, flags=re.S), re.M)).items() if k > 1]
        if twice:
            why.append("sections appear twice: " + ", ".join(twice))
        if why:
            out[n] = why
    return out


# -- the update itself ------------------------------------------------------------
def plan_path(root: str) -> str:
    return os.path.join(cache_dir(root), "update.json")


def survey(st) -> dict:
    """Everything `update` reports, and a note of it for `update --done`."""
    commits, merges = pending(st.root)
    live = merging(st.root)
    if live:
        merges = [live] + merges
    files = {f for r in commits for f in r["files"]}
    rows = assess(st, files, changed_symbols(st, baseline(st.root), files) if files else set())
    for r in rows.values():
        r["must"] = bool(r["why"])
    merged = [(m, assess_merge(st, m)) for m in merges]
    bad = garbled(st)
    owed: Dict[str, Set[str]] = defaultdict(set)
    for n, r in list(rows.items()) + [x for _, a in merged for x in a.items()]:
        if r["must"]:
            owed[n] |= set(r["files"])
    for n in bad:
        owed[n] |= set()
    loose = sorted(f for f in files if f in st.g.by_file and not st.own.of.get(f) and not st.is_test(f))
    heads = [h for h in (commit_id(st.root, "HEAD"), live["parents"][1] if live else "") if h]
    plan = {"heads": heads, "owed": {n: sorted(f) for n, f in sorted(owed.items())}, "prose": prose_hashes(st)}
    if commits or merges or bad:
        write_atomic(plan_path(st.root), json.dumps(plan, indent=1))
    elif os.path.exists(plan_path(st.root)):
        os.remove(plan_path(st.root))
    return {"commits": commits, "merges": merged, "rows": rows, "garbled": bad, "loose": loose, "plan": plan}


def settle(st, unchanged: List[str]) -> dict:
    """Close an update: everything owed was either edited or looked at."""
    plan = read_json(plan_path(st.root), None)
    if not plan:
        raise SystemExit("error: run `update` first, to see what is owed")
    live = merging(st.root)
    heads = [h for h in (commit_id(st.root, "HEAD"), live["parents"][1] if live else "") if h]
    if heads != plan["heads"]:
        raise SystemExit("error: HEAD has moved since `update` ran. Run it again.")
    left = outstanding(st, plan["owed"], plan["prose"], unchanged)
    bad = garbled(st)
    if left or bad:
        raise SystemExit("error: not settled yet: " + "; ".join(left + [f"{n} ({', '.join(w)})" for n, w in bad.items()])
                         + "\nEdit each, or pass --unchanged NAME for ones you have read and found still true.")
    mark(st, {n: f for n, f in plan["owed"].items() if n in st.cogs})
    name = hashlib.sha1(" ".join(heads).encode()).hexdigest()[:12] + ".json"
    path = os.path.join(record_dir(st.root), name)
    write_atomic(path, json.dumps({"heads": heads, "at": now()}, indent=1) + "\n")
    # Records whose commits lie behind these ones have nothing left to say.
    for p, hs in records(st.root):
        if os.path.basename(p) != name and hs and all(
                h in heads or any(git(st.root, "merge-base", h, x).strip() == h for x in heads) for h in hs):
            os.remove(p)
    os.remove(plan_path(st.root))
    return plan


def outstanding(st, owed: Iterable[str], before: Dict[str, str], unchanged: List[str]) -> List[str]:
    return [n for n in owed if n in st.cogs and n not in unchanged and before.get(n) == prose_hash(st.cogs[n])]
