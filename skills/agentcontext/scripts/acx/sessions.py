"""Sessions: predict which cognates a task needs, then record which it did."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Dict, List, Optional

from . import blast
from .graph import cache_dir, git, glob_match, read_json, write_atomic
from .learn import session_dir


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def open_dir(root: str) -> str:
    return os.path.join(cache_dir(root), "open")


def open_sessions(root: str) -> List[dict]:
    paths = glob.glob(os.path.join(glob.escape(open_dir(root)), "*.json"))
    return sorted((read_json(p, {}) for p in paths), key=lambda s: s["started"])


def pick(root: str, sid: Optional[str]) -> dict:
    found = open_sessions(root)
    if sid:
        found = [s for s in found if s["id"] == sid or s["id"].endswith(sid)]
    if len(found) == 1:
        return found[0]
    if not found:
        raise SystemExit("error: no matching open session. `start` one, or see `sessions`.")
    raise SystemExit("error: several sessions are open; name one: " + ", ".join(s["id"] for s in found))


def _dirty(root: str) -> Dict[str, str]:
    """Uncommitted files and their content hashes."""
    paths = set(git(root, "diff", "--name-only", "--no-renames", "-z", "HEAD").split("\0"))
    paths |= set(git(root, "ls-files", "-o", "--exclude-standard", "-z").split("\0"))
    return {p: _hash(root, p) for p in sorted(paths) if p and not p.startswith(".claude/")}


def _hash(root: str, path: str) -> str:
    try:
        with open(os.path.join(root, path), "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:12]
    except OSError:
        return "absent"


def changed_since(root: str, s: dict) -> List[str]:
    """Files this session changed, committed or not. Files that were already
    dirty when it started count only if their content moved since."""
    head = s.get("head") or ""
    base = git(root, "merge-base", head, "HEAD").strip() if head else ""
    paths = set()
    if base:
        paths |= set(git(root, "diff", "--name-only", "--no-renames", "-z", "HEAD", "--").split("\0"))
        # Commits made here since the start. Ones that arrived by pull, merge or
        # rebase are other people's work, or older work, and are not evidence.
        me = git(root, "config", "user.email").strip()
        mine = git(root, "log", "--no-merges", "--no-renames", "--name-only", "--format=", "-z", "-F", f"--author={me}",
                   f"--since={s['started']}", f"{base}..HEAD").replace("\n", "\0").split("\0")
        paths |= set(mine) & set(git(root, "diff", "--name-only", "--no-renames", "-z", base, "--").split("\0"))
    elif not head:  # repo had no commits when the session began
        paths |= set(git(root, "ls-files", "-z").split("\0"))
    paths |= set(git(root, "ls-files", "-o", "--exclude-standard", "-z").split("\0"))
    paths |= set(s["dirty"])
    return sorted(p for p in paths if p and not p.startswith(".claude/")
                  and s["dirty"].get(p) != _hash(root, p)
                  and not (p in s["dirty"] and _hash(root, p) == "absent" and s["dirty"][p] == "absent"))


def predict(root: str, seeds: List[str], targets: List[str], st) -> dict:
    """What a task about these cognates and symbols is likely to need, most
    likely first. Only as much as someone would really read: a prediction that
    names half the map says nothing."""
    ids, notes = blast.resolve_targets(st.g, root, targets, None) if targets else ([], [])
    reach = blast.blast(st.g, ids) if ids else {"files": {}, "tests": [], "seed_files": [], "impacted": []}
    seeds = list(seeds)
    reasons: Dict[str, List[str]] = {s: ["you named it"] for s in seeds}
    for f in reach["seed_files"]:
        for n in st.own.primary(f):
            if n not in seeds:
                seeds.append(n)
                reasons[n] = [f"owns {f}"]
    pull: Dict[str, float] = {}
    maybe: Dict[str, float] = {}
    for s in seeds:
        for other, w in st.w.neighbours(s):
            if other in seeds or st.w.verdict(w) == "skip":
                continue
            maybe[other] = max(maybe.get(other, 0), w)
            if st.w.verdict(w) == "pull":
                pull[other] = max(pull.get(other, 0), w)
                reasons.setdefault(other, []).append(f"{w:.2f} from {s}")
    for f, score in reach["files"].items():
        if score < 0.25 or st.is_test(f):
            continue
        for n in st.own.primary(f):
            if n not in seeds and not any(r.startswith("blast") for r in reasons.get(n, [])):
                pull[n] = max(pull.get(n, 0), score)
                reasons.setdefault(n, []).append(f"blast radius {score:.2f} via {f}")
    order = sorted(pull, key=lambda n: (-pull[n], n))
    keep = order[: st.cfg["max_predicted"]]
    rest = sorted(set(maybe) | set(order) - set(keep), key=lambda n: (-max(maybe.get(n, 0), pull.get(n, 0)), n))
    return {"seeds": seeds, "predicted": keep, "considered": [n for n in rest if n not in keep][: st.cfg["max_considered"]],
            "predicted_files": sorted(set(reach["seed_files"]) | {f for f, s in reach["files"].items() if s >= 0.25}),
            "reasons": reasons, "notes": notes, "blast": reach}


def begin(root: str, task: str, seeds: List[str], targets: List[str], st, prose: Dict[str, str]) -> dict:
    """st is the loaded State (graph, cognates, ownership, weights)."""
    p = predict(root, seeds, targets, st)
    if not p["seeds"]:
        raise LookupError("nothing to start from")
    slug = re.sub(r"[^a-z0-9]+", "-", task.lower()).strip("-")[:40].strip("-") or "session"
    sid = f"{now()[:10].replace('-', '')}-{slug}-{secrets.token_hex(2)}"
    rec = {"id": sid, "task": task, "started": now(), "head": git(root, "rev-parse", "HEAD").strip(), "dirty": _dirty(root)}
    rec.update({k: p[k] for k in ("seeds", "predicted", "considered", "predicted_files")})
    rec.update(added=[], used=[], prose=prose)
    save(root, rec)
    return dict(p, rec=rec)


def save(root: str, rec: dict) -> None:
    write_atomic(os.path.join(open_dir(root), rec["id"] + ".json"), json.dumps(rec, indent=1))


def extend(root: str, rec: dict, seeds: List[str], targets: List[str], st) -> dict:
    """The task turned out to involve more. Returns the prediction for the new
    part, holding only what the session has not been told yet."""
    p = predict(root, seeds, targets, st)
    known = set(rec["seeds"]) | set(rec["added"])
    told = known | set(rec["predicted"])
    # Kept apart from seeds: they were not foreseen, and accuracy should say so.
    rec["added"] += [n for n in p["seeds"] if n not in known]
    p["seeds"] = [n for n in p["seeds"] if n not in known]
    p["predicted"] = [n for n in p["predicted"] if n not in told and n not in p["seeds"]]
    rec["predicted"] += p["predicted"]
    p["considered"] = [n for n in p["considered"] if n not in told and n not in rec["considered"] + rec["added"]]
    rec["considered"] = [n for n in rec["considered"] + p["considered"] if n not in rec["predicted"] + rec["added"]]
    rec["predicted_files"] = sorted(set(rec["predicted_files"]) | set(p["predicted_files"]))
    save(root, rec)
    return dict(p, rec=rec)


def my_changes(root: str, s: dict, only: List[str]) -> List[str]:
    return [f for f in changed_since(root, s) if not only or any(glob_match(f, g) for g in only)]


def finish(root: str, s: dict, st, needed: List[str], unneeded: List[str], gaps: List[str],
           fixed: List[str], note: str, changed: List[str], updated: List[str]) -> dict:
    needed = list(needed) + [n for n in s["used"] if n not in unneeded]
    touched = {n for f in changed for n in st.own.primary(f)}
    # Having to rewrite a cognate is the plainest evidence that it was involved.
    touched |= set(updated)
    clash = touched & set(unneeded)
    actual = (touched | set(needed)) - (set(unneeded) - touched)
    rec = {k: s[k] for k in ("id", "task", "started", "head", "seeds", "added", "predicted", "considered", "predicted_files")}
    rec.update(closed=now(), needed=sorted(actual), updated=sorted(updated), changed_files=changed)
    if gaps:
        rec["test_gaps"] = [{"id": hashlib.sha1((s["id"] + g).encode()).hexdigest()[:6],
                             "cognate": g.partition(":")[0].strip(), "text": g.partition(":")[2].strip()}
                            for g in gaps]
    if fixed:
        rec["gaps_fixed"] = fixed
    if note:
        rec["note"] = note
    write_atomic(os.path.join(session_dir(root), s["id"] + ".json"), json.dumps(rec, indent=1) + "\n")
    os.remove(os.path.join(open_dir(root), s["id"] + ".json"))
    return {"rec": rec, "touched": sorted(touched), "clash": sorted(clash),
            "uncovered": [f for f in changed if not st.own.of.get(f) and f in st.g.by_file]}


def open_gaps(sessions: List[dict]) -> List[dict]:
    fixed = {i for s in sessions for i in s.get("gaps_fixed", [])}
    return [dict(g, date=s["closed"][:10]) for s in sessions for g in s.get("test_gaps", []) if g["id"] not in fixed]


def accuracy(sessions: List[dict]) -> str:
    """How good predictions have been, so drift in the weights is visible."""
    tp = fp = fn = 0
    for s in sessions:
        guess, needed = set(s["seeds"]) | set(s["predicted"]), set(s["needed"])
        tp, fp, fn = tp + len(guess & needed), fp + len(guess - needed), fn + len(needed - guess)
    if not sessions:
        return "no closed sessions yet"
    return (f"{len(sessions)} closed; of cognates predicted, {tp / max(tp + fp, 1):.0%} were needed; "
            f"of cognates needed, {tp / max(tp + fn, 1):.0%} were predicted")
