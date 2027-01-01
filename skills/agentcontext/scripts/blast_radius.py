#!/usr/bin/env python3
"""Blast radius for C#, Rust, Python and TypeScript/JavaScript repositories.

Works on any repo with no setup and no dependencies beyond Python 3.9+.

  blast_radius.py impact OrderService.Submit     who is affected if this changes
  blast_radius.py impact --diff main             ... for everything changed since main
  blast_radius.py deps src/auth/token.ts:40      what the code there relies on
  blast_radius.py find Token                     locate symbols
  blast_radius.py stats                          graph size, and files parsed poorly
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from acx import blast
from acx.graph import find_root, load_graph


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="repository root (default: found from the current directory)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, text in (("impact", "code and tests affected by changing the targets"),
                       ("deps", "code the targets depend on")):
        p = sub.add_parser(name, help=text)
        blast.add_target_args(p)
        p.add_argument("--depth", type=int, default=4 if name == "impact" else 1)
        p.add_argument("--min-score", type=float, default=0.1)
        p.add_argument("--limit", type=int, default=40)
        p.add_argument("--json", action="store_true")
    p = sub.add_parser("find", help="locate symbols by name")
    p.add_argument("query")
    sub.add_parser("stats", help="graph size and parse warnings")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    root = find_root(a.root)
    g = load_graph(root)
    if a.cmd == "stats":
        print(json.dumps(g.stats, indent=2))
        for w in g.warnings:
            print("warning:", w)
        return 0
    if a.cmd == "find":
        hits = blast.find_symbols(g, a.query)
        low = a.query.lower()
        hits = hits or [i for i, n in g.nodes.items() if low in n["qual"].lower()]
        for h in hits[:60]:
            print(f"{h}:{g.nodes[h]['ranges'][0][0]}  [{g.nodes[h]['kind']}]")
        if not hits:
            print("no match")
        return 0 if hits else 1

    if not a.targets and not a.diff:
        ap.error("give at least one target, or --diff")
    ids, notes = blast.resolve_targets(g, root, a.targets, a.diff)
    for n in notes:
        print("note:", n, file=sys.stderr)
    if not ids:
        print("No known symbols matched.")
        return 1 if a.targets else 0
    if a.cmd == "impact":
        res = blast.blast(g, ids, a.depth, a.min_score)
        print(json.dumps(res, indent=2) if a.json else blast.render(g, res, a.limit))
        return 0
    rows = blast.walk(g, blast.expand(g, ids), a.depth, a.min_score, reverse=False)
    ranked = sorted(rows.items(), key=lambda kv: (-kv[1]["score"], kv[0]))
    if a.json:
        print(json.dumps(dict(ranked), indent=2))
    else:
        for nid, r in ranked[:a.limit]:
            print(f"{r['score']:.2f}  {blast.label(g, nid)}:{g.nodes[nid]['ranges'][0][0]}  ({r['kind']})")
        if len(ranked) > a.limit:
            print(f"... {len(ranked) - a.limit} more")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        os._exit(0)
