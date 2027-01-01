"""How strongly concerns, and files, pull each other into a task.

Every weight starts from a prior that can be computed on day one (code edges,
git co-change, shared tags, declared links) and is then moved by evidence from
closed sessions. Weights are never stored as running counters: they are replayed
from the session records, so branches that learned different things merge.

weight(A -> B) reads: "given that a task is about A, how likely is B needed?"
"""
from __future__ import annotations

import glob
import json
import math
import os
from collections import Counter, defaultdict
from typing import Dict, List, Set, Tuple

from .cognates import Cognate, Ownership, resolve_name
from .graph import HOME, Graph, cache_dir, git, read_json, write_atomic

BULK = 30  # commits/sessions touching more files than this say little about coupling


def session_dir(root: str) -> str:
    return os.path.join(root, *HOME.split("/"), "sessions")


def closed_sessions(root: str) -> List[dict]:
    out = [read_json(p, {}) for p in glob.glob(os.path.join(glob.escape(session_dir(root)), "*.json"))]
    return sorted((s for s in out if s.get("closed")), key=lambda s: (s["closed"], s["id"]))


def commits(root: str, limit: int) -> List[List[str]]:
    """Files per recent commit, cached against HEAD. Root commits are skipped:
    everything arriving at once is not evidence that it belongs together."""
    head = git(root, "rev-parse", "HEAD").strip()
    path = os.path.join(cache_dir(root), "commits.json")
    old = read_json(path, {})
    if head and old.get("key") == [head, limit]:
        return old["commits"]
    text = git(root, "log", f"-n{limit}", "--no-merges", "--min-parents=1", "--no-renames", "--name-only", "--format=%x01")
    out = []
    for chunk in text.split("\x01")[1:]:
        files = [f for f in chunk.split("\n") if f.strip() and not f.startswith(".claude/")]
        if 1 < len(files) <= BULK:
            out.append(files)
    write_atomic(path, json.dumps({"key": [head, limit], "commits": out}))
    return out


class Weights:
    def __init__(self, root: str, cfg: dict, g: Graph, cogs: Dict[str, Cognate], own: Ownership):
        self.cfg, self.g, self.cogs, self.own = cfg, g, cogs, own
        self.sessions = closed_sessions(root)
        self.commits = commits(root, cfg["cochange_commits"])
        self.file_links = g.file_weights()
        self.links: Dict[Tuple[str, str], float] = defaultdict(float)
        for (a, b), w in self.file_links.items():
            for ca in own.of.get(a, []):
                for cb in own.of.get(b, []):
                    if ca != cb and not {ca, cb} <= set(own.of[a]) & set(own.of[b]):
                        self.links[(ca, cb)] += w
        self.together: Counter = Counter()
        self.touched: Counter = Counter()
        for files in self.commits:
            names = {n for f in files for n in own.primary(f)}
            self.touched.update(names)
            self.together.update((a, b) for a in names for b in names if a != b)
        self.cross: Counter = Counter()
        for (a, b), w in self.links.items():
            self.cross[a] += w
            self.cross[b] += w
        self.tag_df = Counter(t for c in cogs.values() for t in set(c.items("tags")))
        self.seen, self.used = self._replay()
        self.file_seen, self.file_used = self._replay_files()

    # -- priors ------------------------------------------------------------
    def parts(self, a: str, b: str) -> Dict[str, float]:
        """The prior's ingredients, each 0..1."""
        ca, cb = self.cogs[a], self.cogs[b]
        out: Dict[str, float] = {}
        both = self.links.get((a, b), 0) + self.links.get((b, a), 0)
        if both:
            out["code"] = 1 - math.exp(-3 * both / self.cross[a])
        fa, fb = set(self.own.files[a]), set(self.own.files[b])
        if fa & fb:
            out["shared files"] = len(fa & fb) / len(fa)
        n = self.touched[a]
        if self.together[(a, b)]:
            out["co-change"] = self.together[(a, b)] / (n + 3)
        ta, tb = set(ca.items("tags")), set(cb.items("tags"))
        if ta & tb:  # a tag on everything links nothing
            idf = {t: 1 / self.tag_df[t] for t in ta | tb}
            out["tags"] = sum(idf[t] for t in ta & tb) / sum(idf.values())
        declared = {resolve_name(self.cogs, r) for r in ca.items("related")}
        back = {resolve_name(self.cogs, r) for r in cb.items("related")}
        if b in declared or a in back:
            out["declared"] = 1.0
        if a.startswith(b + "/") or b.startswith(a + "/"):
            out["part of"] = 1.0
        return out

    MIX = {"code": 0.7, "shared files": 0.6, "co-change": 0.6, "tags": 0.3, "declared": 0.5, "part of": 0.4}

    def prior(self, a: str, b: str) -> float:
        miss = 1.0
        for k, v in self.parts(a, b).items():
            miss *= 1 - self.MIX[k] * min(v, 1.0)
        return round((1 - miss) * 20) / 20  # coarse on purpose: avoids churn in committed files

    # -- evidence ----------------------------------------------------------
    def _decayed(self):
        half, n = self.cfg["half_life_sessions"], len(self.sessions)
        return [(s, 0.5 ** ((n - 1 - i) / half)) for i, s in enumerate(self.sessions)]

    def _names(self, names) -> Set[str]:
        return {r for r in (resolve_name(self.cogs, n) for n in names) if r}

    def _replay(self):
        seen: Dict[Tuple[str, str], float] = defaultdict(float)
        used: Dict[Tuple[str, str], float] = defaultdict(float)
        for s, w in self._decayed():
            needed = self._names(s["needed"])
            # A seed nobody ended up needing was a bad guess about the task. It
            # says nothing about that cognate's neighbours.
            for a in self._names(s["seeds"] + s.get("added", [])) & needed:
                for b in (self._names(s["predicted"] + s["considered"]) | needed) - {a}:
                    seen[(a, b)] += w
                    used[(a, b)] += w * (b in needed)
        return seen, used

    def _replay_files(self):
        seen: Dict[Tuple[str, str], float] = defaultdict(float)
        used: Dict[Tuple[str, str], float] = defaultdict(float)
        for s, w in self._decayed():
            changed = set(s.get("changed_files", []))
            if len(changed) > BULK:
                continue
            for a in changed:
                for b in (set(s.get("predicted_files", [])) | changed) - {a}:
                    seen[(a, b)] += w
                    used[(a, b)] += w * (b in changed)
        return seen, used

    def weight(self, a: str, b: str) -> float:
        k = self.cfg["prior_strength"]
        return (k * self.prior(a, b) + self.used[(a, b)]) / (k + self.seen[(a, b)])

    def neighbours(self, a: str) -> List[Tuple[str, float]]:
        rows = [(b, round(self.weight(a, b), 2)) for b in self.cogs if b != a]
        return sorted((r for r in rows if r[1] >= 0.05), key=lambda r: (-r[1], r[0]))

    def verdict(self, w: float) -> str:
        return "pull" if w >= self.cfg["pull_threshold"] else \
            "consider" if w >= self.cfg["consider_threshold"] else "skip"

    def evidence(self, a: str, b: str) -> str:
        bits = []
        n = sum(1 for s in self.sessions if a in self._names(s["seeds"] + s.get("added", [])) & self._names(s["needed"])
                and b in self._names(s["predicted"] + s["considered"] + s["needed"]))
        if n:
            u = sum(1 for s in self.sessions if a in self._names(s["seeds"] + s.get("added", [])) & self._names(s["needed"])
                    and b in self._names(s["needed"]))
            bits.append(f"needed in {u}/{n} sessions")
        bits += [k if v >= 0.995 else f"{k} {v:.0%}" for k, v in self.parts(a, b).items() if v >= 0.01]
        return ", ".join(bits)

    def file_neighbours(self, path: str) -> List[Tuple[str, float, str]]:
        """Files most likely to matter alongside this one."""
        struct = {}
        for (a, b), w in self.file_links.items():
            if path in (a, b):
                other = b if a == path else a
                struct[other] = struct.get(other, 0) + w
        co: Counter = Counter()
        n = 0
        for files in self.commits:
            if path in files:
                n += 1
                co.update(f for f in files if f != path)
        learned = {b for a, b in self.file_seen if a == path}
        total, k, out = sum(struct.values()) or 1, self.cfg["prior_strength"], []
        for o in set(struct) | set(co) | learned:
            s, c = 1 - math.exp(-3 * struct.get(o, 0) / total), co[o] / (n + 3)
            prior = 1 - (1 - 0.7 * s) * (1 - 0.6 * c)
            seen, used = self.file_seen[(path, o)], self.file_used[(path, o)]
            why = [t for t, on in (("code", struct.get(o)), (f"{co[o]} commits", co[o]),
                                   ("sessions", seen)) if on]
            out.append((o, round((k * prior + used) / (k + seen), 2), ", ".join(why)))
        return sorted(out, key=lambda r: (-r[1], r[0]))

    def export(self) -> dict:
        """The graph as data. One edge per line keeps diffs readable."""
        cog = {}
        for a in sorted(self.cogs):
            row = {b: w for b, w in self.neighbours(a) if w >= 0.1}
            if row:
                cog[a] = dict(sorted(row.items()))
        k = self.cfg["prior_strength"]
        files: Dict[str, Dict[str, float]] = defaultdict(dict)
        for (a, b), n in sorted(self.file_seen.items()):
            rate = self.file_used[(a, b)] / (k + n)
            if rate >= 0.1:
                files[a][b] = round(rate, 2)
        return {"note": "Generated by agentcontext refresh. Do not edit; replayed from sessions/.",
                "cognates": cog, "files": files}
