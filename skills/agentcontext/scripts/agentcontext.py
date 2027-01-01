#!/usr/bin/env python3
"""Maintain a cognate map: what a repository's concerns are, where they live in
the code, how strongly they relate, and how they are tested.

Setting up     init, suggest, new, split, rename
Doing a task   lookup, parts, show, start, extend, use, files, conclude, abandon, sessions
Keeping true   update, refresh, check, verify

See blast_radius.py for symbol-level queries. Run any command with -h.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import List, Optional

from acx import blast, cognates, fold, learn, sessions, upkeep
from acx.graph import HOME, find_root, git, list_files, load_config, load_graph, write_atomic
from acx.model import is_test_path

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "cognate.md")


class State:
    """Everything loaded for one command."""

    def __init__(self, root: str):
        self.root, self.cfg = root, load_config(root)
        self.g = load_graph(root, self.cfg)
        self.all_files = list_files(root)
        self.cogs = cognates.load(root)
        self.own = cognates.Ownership(self.cogs, [f for f in self.all_files if not f.startswith(HOME)])
        self.w = learn.Weights(root, self.cfg, self.g, self.cogs, self.own)
        self.tested = None

    def is_test(self, path: str) -> bool:
        return is_test_path(path)

    def name(self, n: str) -> Optional[str]:
        return cognates.resolve_name(self.cogs, n.strip().strip("/"))

    def names(self, given: List[str]) -> List[str]:
        """Resolve names from repeated and/or comma-separated flags."""
        out = []
        for raw in (x for g in given for x in g.split(",") if x.strip()):
            n = self.name(raw)
            if not n:
                raise SystemExit(f"error: no cognate called {raw.strip()!r}. Known: {', '.join(self.cogs) or 'none'}")
            if n not in out:
                out.append(n)
        return out


def need_init(root: str) -> None:
    if not os.path.isdir(cognates.cognate_dir(root)):
        raise SystemExit(f"error: {root} has no cognate map yet. Run `agentcontext.py init` first.")


def home(root: str, *parts: str) -> str:
    return os.path.join(root, *HOME.split("/"), *parts)


def cmd_init(root: str, a) -> int:
    fresh = not os.path.isdir(cognates.cognate_dir(root))
    os.makedirs(cognates.cognate_dir(root), exist_ok=True)
    os.makedirs(home(root, "sessions"), exist_ok=True)
    if not os.path.exists(home(root, "config.json")):
        write_atomic(home(root, "config.json"), json.dumps({"exclude": [], "max_rows": 200}, indent=2) + "\n")
    print(("Created " if fresh else "Already present: ") + HOME)
    if git(root, "check-ignore", "--no-index", f"{HOME}/INDEX.md").strip():
        print(f"warning: git ignores {HOME}, so the map will not be shared. Add '!.claude/' style exceptions.")
    g = load_graph(root)
    print(f"Modelled {g.stats['files']} files, {g.stats['symbols']} symbols, {g.stats['edges']} relationships "
          f"({', '.join(f'{k} {v}' for k, v in g.stats['languages'].items()) or 'no supported languages found'})")
    for w in g.warnings[:10]:
        print("warning:", w)
    print("Next: `suggest`, then `new` for each concern.")
    return 0


def cmd_suggest(root: str, a) -> int:
    st = State(root)
    rows = fold.suggest(st, a.max, a.within)
    docs = [] if a.within else fold.documents(st)
    areas = [] if a.within else fold.test_areas(st)
    marks = fold.landmarks(st, a.within)
    total = sum(r["files"] for r in rows)
    low, high = fold.expected(total)
    if a.json:
        print(json.dumps({"files": total, "expect": [low, high], "documents": docs, "test_areas": areas, **marks, "clusters": rows}, indent=2))
        return 0
    print(f"{total} source files. Code of this size usually holds something like {low} to {high} concerns, counting parts.\n")
    if docs:
        print("DOCUMENTS: what the authors say this does. Match each feature to a cognate; it may be out of date.\n")
        for d in docs:
            print(d["path"] + (f" ({d['omitted']} more lines; read it)" if d["omitted"] else ""))
            for key in ("topics", "headings", "points"):
                if d[key]:
                    print(f"   {key}: " + " | ".join(d[key]))
        print()
    if areas:
        print("TEST AREAS: " + ", ".join(f"{d} ({n})" for d, n in areas) + "\n")
    for key, text in (("largest", "LARGEST FILES"), ("most_changed", "MOST CHANGED FILES")):
        if marks[key]:
            print(f"{text}: " + ", ".join(marks[key]) + "\n")
    print("CLUSTERS by code coupling and shared commits. They are raw material: name them by concern, and\n"
          "merge, split or ignore them as the meaning of the code requires. `suggest --within 'GLOB'` looks closer.\n")
    # A folder that hangs together on its own needs only its name; the ones that
    # mix or span folders are where judgement is needed.
    plain = [r for r in rows if r["files"] <= 25 and len(r["globs"]) == 1 and not a.within]
    for i, r in enumerate([r for r in rows if r not in plain], 1):
        print(f"{i}. around {r['around']} ({r['files']} files)")
        short = [g[len(r["around"]) + 1:] if g.startswith(r["around"] + "/") else g for g in r["globs"]]
        print(f"   files: {', '.join(short[:12])}" + (f" and {len(short) - 12} more" if len(short) > 12 else ""))
        if r["made_of"]:
            print(f"   made of: {', '.join(r['made_of'])}")
        for key, text in (("symbols", "most used"), ("shared_hubs", "used widely")):
            if r[key]:
                print(f"   {text}: {', '.join(r[key][:6])}")
    if plain:
        print("\nWhole folders that hang together: " + ", ".join(f"{r['around']} ({r['files']})" for r in plain))
    return 0


def _create(root: str, name: str, summary: str, tags: List[str], files: List[str], related: List[str],
            terms: List[str] = ()) -> str:
    if not cognates.NAME.match(name):
        raise SystemExit(f"error: {name!r} should be lower-case words joined by hyphens (parent/child for parts)")
    path = os.path.join(cognates.cognate_dir(root), *name.split("/")) + ".md"
    if os.path.exists(path) or os.path.exists(path[:-3] + "/index.md"):
        raise SystemExit(f"error: cognate {name} already exists")
    with open(TEMPLATE, encoding="utf-8") as f:
        text = f.read()
    block = "\n".join(f"  - {f}" for f in files)
    for k, v in {"NAME": name, "SUMMARY": json.dumps(summary, ensure_ascii=False) if re.search(r": |#|^[\[\"'&*!|>%@`{-]", summary)
                 else summary, "TAGS": ", ".join(tags), "FILES": block, "RELATED": ", ".join(related),
                 "TERMS": ", ".join(terms)}.items():
        text = text.replace("{{" + k + "}}", v)
    write_atomic(path, text)
    return os.path.relpath(path, root).replace(os.sep, "/")


def split_csv(values: List[str]) -> List[str]:
    return list(dict.fromkeys(x.strip() for v in values for x in v.split(",") if x.strip()))


def make_folder(root: str, name: str) -> None:
    """Turn a cognate's file into a folder that can hold parts."""
    base = os.path.join(cognates.cognate_dir(root), *name.split("/"))
    if os.path.exists(os.path.join(base, "index.md")):
        return
    if not os.path.exists(base + ".md"):
        raise SystemExit(f"error: there is no cognate {name} to be part of. Create it first.")
    os.makedirs(base, exist_ok=True)
    os.replace(base + ".md", os.path.join(base, "index.md"))
    print(f"Moved {name}.md -> {name}/index.md")


def new_from(root: str, path: str) -> int:
    """Create every cognate in a list, so that related names resolve and
    several people can then fill them in at once."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            rows = json.load(f)
        rows = sorted(rows, key=lambda r: r["name"].count("/"))
        [(r["name"], r["summary"]) for r in rows]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise SystemExit(f"error: {path} should be a JSON list of objects with name, summary, and optionally tags, terms, "
                         f"files and related as lists: {e!r}")
    have = cognates.load(root)
    for r in rows:
        if r["name"] in have:
            print("kept", r["name"], "(already exists)")
            continue
        if "/" in r["name"]:
            make_folder(root, r["name"].rsplit("/", 1)[0])
        _create(root, r["name"], r["summary"], r.get("tags", []), r.get("files", []), r.get("related", []), r.get("terms", []))
    st = State(root)
    dead = [f"{n}: {g}" for n, gs in st.own.dead.items() for g in gs]
    code = [f for f in st.g.by_file if not st.is_test(f)]
    loose = [f for f in code if not st.own.of.get(f)]
    shared = [f for f in code if len(st.own.primary(f)) > 1]
    lost = [f"{c.name}: {x}" for c in st.cogs.values() for x in c.items("related") if not st.name(x)]
    print(f"{len(st.cogs)} cognates. Prose is still to be written.")
    for title, group in (("Patterns that match nothing", dead), ("Source files nobody owns", loose),
                         ("Files with more than one equally specific owner", shared), ("Related names that do not exist", lost)):
        if group:
            print(f"{title} ({len(group)}): " + ", ".join(group[:15]) + (" ..." if len(group) > 15 else ""))
    return 0


def cmd_new(root: str, a) -> int:
    if a.source:
        return new_from(root, a.source)
    if not a.name or not a.summary:
        raise SystemExit("error: pass a name and --summary, or --from FILE")
    if "/" in a.name:
        make_folder(root, a.name.rsplit("/", 1)[0])
    print("Wrote", _create(root, a.name, a.summary, split_csv(a.tags), split_csv(a.files), split_csv(a.related),
                           split_csv(a.terms)))
    print("Fill in its prose, then `refresh`.")
    return 0


def cmd_split(root: str, a) -> int:
    cogs = cognates.load(root)
    if a.name not in cogs:
        raise SystemExit(f"error: no cognate called {a.name!r}")
    c, parts = cogs[a.name], split_csv(a.into)
    bad = [p for p in parts if not cognates.NAME.match(p) or "/" in p or p == "index"]
    if bad or not parts:
        raise SystemExit(f"error: not usable as part names: {', '.join(bad) or '(none given)'}")
    make_folder(root, a.name)
    for p in parts:
        print("Wrote", _create(root, f"{a.name}/{p}", "", c.items("tags"), [], []))
    print(f"Now move the detail out of {a.name}/index.md into the parts, give each its own files globs and summary,\n"
          "and leave the index as an overview that says which part covers what. Then `refresh` and `check`.")
    return 0


def cmd_rename(root: str, a) -> int:
    cogs = cognates.load(root)
    if a.old not in cogs:
        raise SystemExit(f"error: no cognate called {a.old!r}")
    if a.new in cogs or not cognates.NAME.match(a.new):
        raise SystemExit(f"error: {a.new!r} is taken or not a valid name")
    base = cognates.cognate_dir(root)
    src = cogs[a.old].path
    whole = src.endswith("index.md")
    src = os.path.dirname(src) if whole else src
    dst = os.path.join(base, *a.new.split("/")) + ("" if whole else ".md")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.replace(src, dst)
    for c in cognates.load(root).values():
        was = a.old + c.name[len(a.new):]
        if c.name != a.new and not c.name.startswith(a.new + "/"):
            continue
        with open(c.path, encoding="utf-8-sig") as f:
            head, sep, tail = f.read()[3:].partition("\n---")
        lines = [ln for ln in head.split("\n") if not ln.startswith(("name:", "aliases:"))]
        aliases = ", ".join(dict.fromkeys(c.items("aliases") + [was]))
        text = "---\n" + "\n".join([f"name: {c.name}"] + [ln for ln in lines if ln.strip()] + [f"aliases: [{aliases}]"])
        write_atomic(c.path, text + sep + tail)
        print(f"{was} -> {c.name}")
    print("History is kept through the alias. Run `refresh`.")
    return 0


def cmd_lookup(root: str, a) -> int:
    st = State(root)
    hits = cognates.search(st.cogs, st.own, st.g, " ".join(a.task))[: a.limit]
    if not hits:
        print("No cognate mentions these terms. Read INDEX.md; if nothing fits, this concern is unmapped.")
        return 1
    show_hits(st, hits)
    return 0


def show_hits(st: State, hits) -> None:
    top = hits[0][1]
    for name, score, terms in hits:
        if score < top * 0.2:
            break
        c = st.cogs[name]
        print(f"{score:5.1f}  {name}: {cognates.gist(c)} [{', '.join(c.items('tags'))}]")


def cmd_parts(root: str, a) -> int:
    st = State(root)
    for name in st.names(a.names):
        kids = fold.parts_of(st, name)
        print(f"{name}: " + (f"{len(kids)} part(s)" if kids else "no parts; `show` it"))
        for k in kids:
            print(f"  {k.name.rsplit('/', 1)[1]}: {cognates.gist(k)}")
    return 0


def cmd_show(root: str, a) -> int:
    """The written text only: no frontmatter, no generated tables."""
    st = State(root)
    for name in st.names(a.names):
        c = st.cogs[name]
        text = cognates.sections(c, ("Where it lives", "Rules that must hold")) if a.brief else cognates.prose(c)
        print(f"===== {name} ({c.rel}) =====\n{text}\n")
    return 0


def brief(st: State, seeds: List[str], predicted: List[str], considered: List[str], reasons: dict) -> None:
    """What to know before touching anything: the full prose of what the task
    is about, one line for the rest."""
    for i, n in enumerate(seeds):
        c = st.cogs[n]
        print(f"\n===== {n} ({c.rel}; because {'; '.join(reasons[n][:3])}) =====")
        if i < 3:
            print(cognates.prose(c))
        else:
            print(f"{c.summary}\n(read the file)")
    if predicted:
        print("\n===== Probably involved: read the ones your change touches =====")
        for n in predicted:
            print(f"- {n}: {cognates.gist(st.cogs[n])} ({'; '.join(reasons[n][:2])})")
    if considered:
        print("\nOnly if the task turns that way: " + ", ".join(considered))


def show_blast(st: State, b: dict) -> None:
    if not b["files"]:
        return
    code = [f for f in b["files"] if not st.is_test(f)]
    print(f"\nBlast radius: {len(b['impacted'])} symbols in {len(code)} files; {len(b['tests'])} tests.")
    for f in code[:12]:
        print(f"  {blast.tier(b['files'][f]):<8} {f}")
    if len(code) > 12:
        print(f"  ... {len(code) - 12} more (blast_radius.py impact)")
    tests = [f for f in b["files"] if st.is_test(f)]
    if tests:
        print("Tests to run: " + ", ".join(tests[:10]) + (f" and {len(tests) - 10} more" if len(tests) > 10 else ""))


def cmd_start(root: str, a) -> int:
    st = State(root)
    try:
        r = sessions.begin(root, a.task, st.names(a.seed), split_csv(a.target), st, upkeep.prose_hashes(st))
    except LookupError:
        hits = cognates.search(st.cogs, st.own, st.g, a.task)[:6]
        print("error: name the cognates this is about with --seed, or a symbol or file one of them owns with --target.")
        if hits:
            print("Closest by wording (INDEX.md lists them all):")
            show_hits(st, hits)
        return 1
    rec = r["rec"]
    print(f"Session {rec['id']}")
    behind = sum(map(len, upkeep.pending(root)))
    if behind:
        print(f"note: {behind} commit(s) or merges have not been taken into the map, so parts may be stale. `update` shows which.")
    for n in r["notes"]:
        print("note:", n)
    brief(st, rec["seeds"], rec["predicted"], rec["considered"], r["reasons"])
    show_blast(st, r["blast"])
    for g in sessions.open_gaps(st.w.sessions):
        if st.name(g["cognate"]) in rec["seeds"] + rec["predicted"]:
            print(f"Known test gap {g['id']} in {g['cognate']}: {g['text']}")
    print("\nNext: say which rules above bind this change. `extend --target SYMBOL` once you know what will change;\n"
          "`use NAME` when a cognate you did not edit proved useful; `conclude` before committing.")
    return 0


def cmd_extend(root: str, a) -> int:
    st = State(root)
    rec = sessions.pick(root, a.id)
    if not a.seed and not a.target:
        raise SystemExit("error: pass --target SYMBOL or --seed COGNATE")
    r = sessions.extend(root, rec, st.names(a.seed), split_csv(a.target), st)
    for n in r["notes"]:
        print("note:", n)
    if not (r["seeds"] or r["predicted"]):
        print("No cognates beyond the ones already named.")
    brief(st, r["seeds"], r["predicted"], r["considered"], r["reasons"])
    show_blast(st, r["blast"])
    return 0


def cmd_use(root: str, a) -> int:
    st = State(root)
    rec = sessions.pick(root, a.id)
    rec["used"] = list(dict.fromkeys(rec["used"] + st.names(a.names)))
    sessions.save(root, rec)
    print("Needed so far:", ", ".join(rec["used"]))
    return 0


def say_owed(st: State, rows: dict, title: str) -> None:
    if rows:
        print(f"\n{title}")
    for n in rows:
        print(f"  {n} ({st.cogs[n].rel})")
        for w in rows[n]["why"]:
            print(f"      {w}")


def say_loose(st: State, files: List[str]) -> None:
    if not files:
        return
    print("\nCode no cognate covers. Extend a `files` list if it belongs to an existing concern; `new` if it is one of its own:")
    for f, near in upkeep.homes(st, files[:15]):
        print(f"  {f}" + (f"  (closest: {near})" if near else ""))
    if len(files) > 15:
        print(f"  ... {len(files) - 15} more")


def cmd_conclude(root: str, a) -> int:
    st = State(root)
    s = sessions.pick(root, a.id)
    needed, unneeded, unchanged = st.names(a.needed), st.names(a.not_needed), st.names(a.unchanged)
    both = set(needed) & set(unneeded)
    if both:
        raise SystemExit(f"error: marked both needed and not needed: {', '.join(sorted(both))}")
    for g in a.test_gap:
        if not st.name(g.partition(":")[0]) or not g.partition(":")[2].strip():
            raise SystemExit(f"error: --test-gap wants 'cognate: what is untested', got {g!r}")
    known = {g["id"] for g in sessions.open_gaps(st.w.sessions)}
    fixed = split_csv(a.fixed_gap)
    if set(fixed) - known:
        raise SystemExit(f"error: no open test gap {', '.join(sorted(set(fixed) - known))}")
    changed = sessions.my_changes(root, s, split_csv(a.only))
    others = [o for o in sessions.open_sessions(root) if o["id"] != s["id"]]
    if others and not a.only and changed:
        print("warning: other sessions are open in this checkout, and their edits are counted here too. "
              "Use --only GLOB to say which files were yours.")
    base = git(root, "merge-base", s["head"], "HEAD").strip() if s["head"] else ""
    rows = upkeep.assess(st, changed, upkeep.changed_symbols(st, [base], set(changed)) if base and changed else set())
    updated = [n for n, h in upkeep.prose_hashes(st).items() if s["prose"].get(n) != h]
    owed = {n: r for n, r in rows.items() if r["why"]}
    left = {n: owed[n] for n in upkeep.outstanding(st, owed, s["prose"], unchanged)}
    loose = [f for f in changed if f in st.g.by_file and not st.own.of.get(f) and not st.is_test(f)]

    foreseen = set(s["seeds"]) | set(s["predicted"])
    touched = {n for f in changed for n in st.own.primary(f)}
    used = (touched | set(needed) | set(s["used"]) | set(updated)) - (set(unneeded) - touched - set(updated))
    print(f"{s['id']}: {s['task']}\n{len(changed)} files changed\n\nEstimated against actual:")
    for title, group in (("expected, and involved", foreseen & used), ("involved, but not expected", used - foreseen),
                         ("expected, but not involved", foreseen - used)):
        marks = [n + (" [code" + ("+text" if n in updated else "") + "]" if n in touched else " [text]" if n in updated
                      else " [relied on]" if n in used else "") for n in sorted(group)]
        print(f"  {title}: {', '.join(marks) or 'none'}")
    clash = (touched | set(updated)) & set(unneeded)
    if clash:
        print(f"  kept as involved, because they were changed: {', '.join(sorted(clash))}")
    missed = [f for f in changed if f not in s["predicted_files"] and f in st.g.by_file]
    if missed and s["predicted_files"]:
        print(f"  files changed that the blast radius did not foresee: {', '.join(missed[:8])}"
              + (f" and {len(missed) - 8} more" if len(missed) > 8 else ""))
    say_owed(st, left, "Reread and correct these, since this work changed what they describe:")
    say_loose(st, loose)
    if left or not a.done:
        print("\nThen: conclude --done" + (" --unchanged NAME (for any you reread and found still true)" if left else "")
              + ". Before that, add anything this work taught you that the code does not say, `use` what you relied on "
                "without editing, and note missing tests with --test-gap.")
        if a.done:
            print("error: not concluded; the cognates above are still to be settled")
        return 1 if a.done else 0

    r = sessions.finish(root, s, st, needed, unneeded, a.test_gap, fixed, a.note, changed, updated)
    upkeep.mark(st, {n: r["files"] for n, r in rows.items()})
    new = State(root)
    fold.fold(new)
    print("\nConcluded." + ("" if r["rec"]["needed"] else " Nothing was needed, so there was nothing to learn from."))
    if updated:
        print("Text updated: " + ", ".join(updated))
    moves = []
    for x in set(r["rec"]["seeds"] + r["rec"]["added"]) & set(r["rec"]["needed"]):
        for y in new.cogs:
            if y != x and x in st.cogs and y in st.cogs:
                w0, w1 = st.w.weight(x, y), new.w.weight(x, y)
                if abs(w1 - w0) >= 0.03:
                    v0, v1 = st.w.verdict(w0), new.w.verdict(w1)
                    moves.append((abs(w1 - w0), f"  {x} -> {y}: {w0:.2f} to {w1:.2f}" + (f" ({v0}, now {v1})" if v0 != v1 else "")))
    if moves:
        print("Weights moved:")
        print("\n".join(text for _, text in sorted(moves, key=lambda m: (-m[0], m[1]))[:10]))
    print("Commit the map together with the work.")
    return 0


def cmd_update(root: str, a) -> int:
    fixed = upkeep.repair_generated(root)
    st = State(root)
    if a.done:
        plan = upkeep.settle(st, st.names(a.unchanged))
        changed = fold.fold(State(root))
        print(f"Updated to {', '.join(h[:10] for h in plan['heads'])}; {len(changed)} map file(s) rewritten. Commit them"
              + (" as part of the merge." if len(plan["heads"]) > 1 else "."))
        return 0
    r = upkeep.survey(st)
    for f in fixed:
        print(f"note: {f} was in conflict. Kept what both sides agree on; `update --done` rebuilds the rest.")
    if not (r["commits"] or r["merges"] or r["garbled"]):
        print("Up to date: every commit is covered by a session or an earlier update.")
        return 0
    print(f"{len(r['commits'])} commit(s) and {len(r['merges'])} merge(s) the map has not taken in.")
    for c in r["commits"][:30]:
        names = sorted({n for f in c["files"] for n in st.own.primary(f)})
        print(f"  {c['sha'][:9]} {c['subject'][:90]}" + (f"  [{', '.join(names[:5])}]" if names else ""))
    if len(r["commits"]) > 30:
        print(f"  ... {len(r['commits']) - 30} more")
    if r["garbled"]:
        print("\nDamaged files. Put these right first:")
        for n, why in r["garbled"].items():
            print(f"  {st.cogs[n].rel}: {'; '.join(why)}")
    say_owed(st, {n: x for n, x in r["rows"].items() if x["must"]}, "Reread and correct these against the code as it is now:")
    glance = [n for n, x in r["rows"].items() if not x["must"]]
    if glance:
        print("\nOnly the insides of their code changed. Worth a glance if a commit above changes behaviour: " + ", ".join(glance))
    for m, found in r["merges"]:
        if not found:
            continue
        a_, b_ = (p[:9] for p in m["parents"][:2])
        print(f"\nMerge {m['sha'][:9] or '(in progress)'}: {m['subject'][:90]}\n  A = {a_} (the branch merged into), B = {b_} (merged in)")
        for n, x in found.items():
            print(f"\n  {n} ({st.cogs[n].rel})" + ("" if x["must"] else "  [edited since; check only]" if x["since"] else "  [check only]"))
            for w in x["why"]:
                print(f"      {w}")
            for i, side in enumerate("AB"):
                if x["intent"][i]:
                    print(f"      what {side} was doing: " + " | ".join(x["intent"][i][:5]))
            took = [f"{p}: {w}" for p, w in x["won"].items() if w != "same on both"]
            if took:
                print("      code taken from: " + "; ".join(took[:8]) + (f"; {len(took) - 8} more" if len(took) > 8 else ""))
            for i, side in enumerate("AB"):
                for title, group in ((f"{side} wrote, kept", x["kept"][i]), (f"{side} wrote, lost", x["lost"][i]),
                                     (f"{side} deleted, but it is back", x["back"][i])):
                    for ln in group[:6]:
                        print(f"      {title}: {ln[:160]}")
                    if len(group) > 6:
                        print(f"      {title}: ... {len(group) - 6} more lines")
    say_loose(st, r["loose"])
    print("\nFor a merge, work out which side's intent the code ended up with, and make the text say that. Then: update --done"
          + (" (--unchanged NAME for ones you reread and found still true)" if r["plan"]["owed"] else ""))
    return 0


def cmd_abandon(root: str, a) -> int:
    s = sessions.pick(root, a.id)
    os.remove(os.path.join(sessions.open_dir(root), s["id"] + ".json"))
    print("Discarded", s["id"], "without learning from it")
    return 0


def cmd_sessions(root: str, a) -> int:
    for s in sessions.open_sessions(root):
        print(f"open  {s['id']}  seeds: {', '.join(s['seeds'])}  ({s['task']})")
    print("Predictions:", sessions.accuracy(learn.closed_sessions(root)))
    return 0


def cmd_files(root: str, a) -> int:
    st = State(root)
    path = a.path.replace("\\", "/")
    path = path[2:] if path.startswith("./") else path
    if path not in st.all_files:
        raise SystemExit(f"error: {path} is not a file in this repository")
    print("Cognates:", ", ".join(st.own.of.get(path, [])) or "none (uncovered)")
    for other, w, why in st.w.file_neighbours(path)[: a.limit]:
        print(f"  {w:.2f}  {other}  ({why})")
    return 0


def cmd_refresh(root: str, a) -> int:
    st = State(root)
    changed = fold.fold(st)
    print(f"{len(st.cogs)} cognates, {len(st.w.sessions)} sessions replayed; "
          f"{len(changed)} file(s) updated" + (": " + ", ".join(changed[:12]) if changed else ""))
    return report(State(root), strict=False)


def report(st: State, strict: bool) -> int:
    errors, warnings = [], []
    exists = lambda p: os.path.exists(os.path.join(st.root, p))  # noqa: E731
    limit = st.cfg["max_rows"]
    aliases = {}
    for c in st.cogs.values():
        errors += [f"{c.rel}: {p}" for p in c.problems]
        if not c.summary:
            errors.append(f"{c.rel}: no summary, so lookups and the index cannot describe it")
        if "TODO" in c.body:
            errors.append(f"{c.rel}: template TODOs left in place")
        if c.rows > limit:
            errors.append(f"{c.rel}: {c.rows} rows, over the limit of {limit}. Split it: "
                          f"`split {c.name} --into part-a,part-b`")
        if not c.items("tags"):
            warnings.append(f"{c.rel}: no tags, so it cannot be linked by theme")
        if not c.items("files") and not any(n.startswith(c.name + "/") for n in st.cogs):
            warnings.append(f"{c.rel}: claims no files")
        code = [f for f in st.own.files[c.name] if f in st.g.by_file and not st.is_test(f)]
        whole = not any(n.startswith(c.name + "/") for n in st.cogs)
        if whole and len(code) > st.cfg["broad_files"]:
            warnings.append(f"{c.rel}: covers {len(code)} source files with no parts. Unless they are many of one kind, "
                            "it hides several concerns; `suggest --within` shows what it is made of")
        anchors = len(set(cognates.ANCHOR.findall(c.body)))
        if whole and "TODO" not in c.body and anchors < min(3, len(code)):
            warnings.append(f"{c.rel}: names {anchors} place(s) in the code (`path::Symbol`), so a reader still has to search")
        for g in st.own.dead.get(c.name, []):
            errors.append(f"{c.rel}: files pattern matches nothing: {g}")
        for r in c.items("related"):
            if not st.name(r):
                errors.append(f"{c.rel}: related cognate does not exist: {r}")
        for al in c.items("aliases"):
            if al in st.cogs or aliases.setdefault(al, c.name) != c.name:
                errors.append(f"{c.rel}: alias {al} is ambiguous")
        for ref in cognates.stale_references(c, st.g, exists):
            errors.append(f"{c.rel}: refers to `{ref}`, which no longer exists")
        moved = fold.drift(st, c.name)
        if moved:
            warnings.append(f"{c.rel}: code moved since last verified: {'; '.join(moved[:4])}"
                            + (f" and {len(moved) - 4} more" if len(moved) > 4 else ""))
    if st.cogs:
        loose = [f for f in st.g.by_file if not st.own.of.get(f) and not st.is_test(f) and st.g.substantial(f)]
        if loose:
            warnings.append(f"{len(loose)} of {len(st.g.by_file)} source files belong to no cognate: "
                            + ", ".join(sorted(loose)[:6]) + (" ..." if len(loose) > 6 else ""))
    for e in errors:
        print("error:", e)
    for w in warnings:
        print("warning:", w)
    if not errors and not warnings:
        print("The map is consistent with the code.")
    return 1 if errors or (strict and warnings) else 0


def cmd_check(root: str, a) -> int:
    return report(State(root), a.strict)


def cmd_verify(root: str, a) -> int:
    st = State(root)
    names = list(st.cogs) if a.all else st.names(a.names)
    if not names:
        raise SystemExit("error: name the cognates you have checked, or pass --all")
    seen = fold.read_json(fold.verified_path(root), {})
    for n in names:
        seen[n] = fold.marks(st, n)
    write_atomic(fold.verified_path(root), json.dumps(seen, indent=1, sort_keys=True) + "\n")
    print("Marked as matching the current code:", ", ".join(names))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="repository root (default: found from the current directory)")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    def cmd(name: str, fn, text: str):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(fn=fn)
        return p

    cmd("init", cmd_init, "create the map's folders and index the code")
    p = cmd("suggest", cmd_suggest, "propose clusters of files to turn into cognates")
    p.add_argument("--max", type=int, default=0, help="merge clusters until this few are left (default: do not)")
    p.add_argument("--within", default="", metavar="GLOB", help="cluster only these files, to divide a broad concern")
    p.add_argument("--json", action="store_true")
    p = cmd("new", cmd_new, "write a cognate file from the template, or many from a list")
    p.add_argument("name", nargs="?", help="use parent/part for part of another")
    p.add_argument("--from", dest="source", metavar="FILE", help="JSON list of cognates: name, summary, tags, terms, files, related")
    p.add_argument("--summary", default="")
    for flag in ("tags", "terms", "files", "related"):
        p.add_argument(f"--{flag}", action="append", default=[], help="comma-separated, repeatable")
    p = cmd("split", cmd_split, "turn an oversized cognate into a folder of parts")
    p.add_argument("name")
    p.add_argument("--into", action="append", default=[], required=True, help="comma-separated part names")
    p = cmd("rename", cmd_rename, "rename a cognate, keeping its history")
    p.add_argument("old")
    p.add_argument("new")
    p = cmd("lookup", cmd_lookup, "find the cognates a task is about")
    p.add_argument("task", nargs="+")
    p.add_argument("--limit", type=int, default=6)
    p = cmd("parts", cmd_parts, "one line on each part of a concern")
    p.add_argument("names", nargs="+")
    p = cmd("show", cmd_show, "print what cognates say, without their metadata")
    p.add_argument("names", nargs="+")
    p.add_argument("--brief", action="store_true", help="only where it lives and the rules")
    p = cmd("start", cmd_start, "open a session: predict what the task needs")
    p.add_argument("--task", required=True)
    p.add_argument("--seed", action="append", default=[], help="cognates the task is about")
    p.add_argument("--target", action="append", default=[], help="symbols or files you expect to change")
    p = cmd("extend", cmd_extend, "tell the open session about more symbols or cognates, and see what they add")
    p.add_argument("id", nargs="?")
    p.add_argument("--seed", action="append", default=[], help="cognates the task turned out to be about")
    p.add_argument("--target", action="append", default=[], help="symbols or files you now expect to change")
    p = cmd("use", cmd_use, "note, while working, that a cognate proved useful")
    p.add_argument("names", nargs="+")
    p.add_argument("--id")
    p = cmd("conclude", cmd_conclude, "end a session: compare estimate with outcome, settle the cognates it affected, learn")
    p.add_argument("id", nargs="?")
    p.add_argument("--done", action="store_true", help="record it; without this, only report what is owed")
    p.add_argument("--unchanged", action="append", default=[], help="cognates reread and found still true")
    p.add_argument("--needed", action="append", default=[], help="relied on, though no file of theirs changed")
    p.add_argument("--not-needed", action="append", default=[], help="changed nothing and contributed nothing")
    p.add_argument("--test-gap", action="append", default=[], metavar="'COGNATE: TEXT'")
    p.add_argument("--fixed-gap", action="append", default=[], metavar="ID")
    p.add_argument("--note", default="")
    p.add_argument("--only", action="append", default=[], metavar="GLOB", help="count only these changed files")
    p = cmd("abandon", cmd_abandon, "drop an open session without learning from it")
    p.add_argument("id", nargs="?")
    cmd("sessions", cmd_sessions, "list open sessions and prediction accuracy")
    p = cmd("files", cmd_files, "files most likely to matter alongside a file")
    p.add_argument("path")
    p.add_argument("--limit", type=int, default=15)
    cmd("refresh", cmd_refresh, "recompute weights, fold them into the cognates, rebuild the index")
    p = cmd("update", cmd_update, "bring the map up to date with commits and merges made since the last time")
    p.add_argument("--done", action="store_true", help="record that what was owed has been settled")
    p.add_argument("--unchanged", action="append", default=[], help="cognates reread and found still true")
    p = cmd("check", cmd_check, "report where the map and the code disagree")
    p.add_argument("--strict", action="store_true", help="fail on warnings too")
    p = cmd("verify", cmd_verify, "record that a cognate's prose matches the code as it is now")
    p.add_argument("names", nargs="*")
    p.add_argument("--all", action="store_true")

    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    root = find_root(a.root)
    if a.cmd not in ("init", "suggest"):
        need_init(root)
    return a.fn(root, a)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        os._exit(0)
