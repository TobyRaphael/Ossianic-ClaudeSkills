#!/usr/bin/env python3
"""Bookkeeping for workitems in .claude/workitems.

  workitem.py new rate-limiting --title "Rate-limit the public API"
  workitem.py list
  workitem.py check rate-limiting          is the plan complete enough to hand over?
  workitem.py approve rate-limiting --quote "yes, go with that"
  workitem.py drift rate-limiting          has the repo moved since the plan was approved?
  workitem.py status rate-limiting in-progress
  workitem.py archive rate-limiting --label token-bucket --reason "needs Redis, which ops ruled out"
  workitem.py visual rate-limiting request-flow

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Dict, List, Tuple

ASSETS = Path(__file__).resolve().parents[1] / "assets"
STATUSES = ("planning", "ready", "in-progress", "blocked", "done", "abandoned")
SECTIONS = ("Outcome", "Scope", "How it works today", "Affected files", "Decisions", "Steps",
            "Verification", "Risks", "Rejected directions", "Linked material")
ACTIONS = ("change", "new", "delete", "read")
VAGUE = re.compile(r"\b(as appropriate|as needed|if needed|where necessary|and so on|etc\.|somehow|"
                   r"should be straightforward|handle edge cases)", re.I)


def fail(msg: str) -> None:
    raise SystemExit(f"error: {msg}")


def git(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True,
                           encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8-sig")


def write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def digest(p: Path) -> str:
    """Content hash that ignores line endings; 'absent' if there is no file."""
    if p.is_dir():
        return "folder"
    try:
        return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]
    except OSError:
        return "absent"


class Item:
    def __init__(self, root: Path, slug: str):
        self.root, self.slug = root, slug
        self.dir = root / ".claude" / "workitems" / slug
        self.plan, self.state = self.dir / "PLAN.md", self.dir / "STATE.md"
        self.baseline = self.dir / "baseline.json"

    def must_exist(self) -> "Item":
        for p in (self.plan, self.state):
            if not p.is_file():
                fail(f"{p} is missing" if self.dir.is_dir() else
                     f"no workitem called {self.slug!r}. `list` shows what there is.")
        return self

    # STATE.md frontmatter is flat `key: value`.
    def meta(self) -> Dict[str, str]:
        m = re.match(r"---\s*\n(.*?)\n---", read(self.state), re.S)
        pairs = (ln.partition(":") for ln in (m.group(1).splitlines() if m else []))
        return {k.strip(): v.strip() for k, _, v in pairs if k.strip()}

    def set_meta(self, **kv: str) -> None:
        text = read(self.state)
        meta = {**self.meta(), **kv, "updated": date.today().isoformat()}
        head = "---\n" + "\n".join(f"{k}: {v}".rstrip() for k, v in meta.items()) + "\n---"
        write(self.state, re.sub(r"\A---\s*\n.*?\n---", lambda _: head, text, count=1, flags=re.S))

    def log(self, line: str) -> None:
        text = read(self.state).rstrip()
        if "\n## Log" not in text:
            text += "\n\n## Log\n"
        write(self.state, f"{text}\n- {date.today().isoformat()}: {line}\n")


def sections(text: str) -> Dict[str, str]:
    """Level-two sections with comments removed; headings in code blocks are not headings."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    out: Dict[str, List[str]] = {}
    key, fenced = "", False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        m = None if fenced else re.match(r"## (.+?)\s*$", line)
        if m:
            key = m.group(1)
            out[key] = []
        elif key:
            out[key].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def affected(plan: str) -> Tuple[List[Tuple[str, str]], List[str]]:
    """Parse '- `path` (action): what' lines. Returns entries and complaints."""
    rows, bad = [], []
    for line in sections(plan).get("Affected files", "").splitlines():
        if not re.match(r"[-*] ", line):
            continue
        m = re.match(r"[-*] `([^`]+)`\s*\((\w+)\)", line)
        if not m or m.group(2) not in ACTIONS:
            bad.append(f"Affected files: want '- `path` ({'|'.join(ACTIONS)}): what', got {line.strip()!r}")
        else:
            rows.append((m.group(1).replace("\\", "/"), m.group(2)))
    return rows, bad


def questions(state: str) -> List[Dict[str, str]]:
    out = []
    body = sections(state).get("Questions", "")
    for chunk in re.split(r"^### ", body, flags=re.M)[1:]:
        head, _, rest = chunk.partition("\n")
        q = {"id": head.split(":")[0].strip(), "title": head.partition(":")[2].strip()}
        for m in re.finditer(r"^- ([A-Z][\w ]*):[ \t]*(.*(?:\n[ \t]+\S.*)*)", rest, re.M):
            q[m.group(1).lower()] = " ".join(m.group(2).split())
        out.append(q)
    return out


def review(item: Item, implementing: bool = False) -> Tuple[List[str], List[str]]:
    """What stops this plan being handed over, and what merely looks weak."""
    plan, state = read(item.plan), read(item.state)
    stop, weak = [], []
    secs = sections(plan)
    for name in SECTIONS:
        if name not in secs:
            stop.append(f"PLAN.md has no '## {name}' section")
        elif not secs[name]:
            stop.append(f"'{name}' is empty. If there is nothing to say, say that and why.")
    prose = re.sub(r"```.*?```", "", "\n".join(secs.values()), flags=re.S)
    for word in sorted(set(re.findall(r"\bTODO\b|\bTBD\b|\?\?\?|\{\{\w+\}\}", prose))):
        stop.append(f"PLAN.md still contains {word}")
    for m in sorted({m.group(1).lower() for m in VAGUE.finditer(prose)}):
        weak.append(f"PLAN.md says '{m}', which leaves the implementer to decide")

    qs = questions(state)
    if not qs:
        weak.append("No questions were recorded. Is the request really free of gaps?")
    for q in qs:
        s = q.get("status", "").lower()
        if s in ("open", "proposed"):
            stop.append(f"{q['id']} is {s}: {q['title']}")
        elif s == "confirmed":
            if not q.get("user said", "").strip("\"' "):
                stop.append(f"{q['id']} is marked confirmed without the user's words")
        elif s != "withdrawn":
            stop.append(f"{q['id']} has status {s or '(none)'!r}; use open, proposed, confirmed or withdrawn")

    rows, bad = affected(plan)
    stop += bad
    if not rows and not bad:
        stop.append("'Affected files' lists no files")
    for path, action in rows:
        exists = (item.root / path).exists()
        if implementing:
            continue
        if action == "new" and exists:
            stop.append(f"`{path}` is listed as new but already exists")
        elif action != "new" and not exists:
            stop.append(f"`{path}` ({action}) does not exist")

    steps = re.split(r"^### ", secs.get("Steps", ""), flags=re.M)[1:]
    if secs.get("Steps") and not steps:
        stop.append("'Steps' has no '### ' steps")
    for s in steps:
        if not re.search(r"^\**Verify:?\**:?", s, re.M):
            stop.append(f"Step '{s.splitlines()[0].strip()}' does not say how to verify it")

    for doc in [item.plan] + sorted(p for p in item.dir.rglob("*.md")
                                    if p not in (item.plan, item.state) and "archive" not in p.parts):
        text = re.sub(r"```.*?```|<!--.*?-->", "", read(doc), flags=re.S)
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if re.match(r"[a-z]+:|#", target):
                continue
            if not (doc.parent / target.split("#")[0]).exists():
                stop.append(f"{doc.relative_to(item.dir).as_posix()} links to {target}, which does not exist")
    for page in item.dir.rglob("*.html"):
        if "archive" in page.parts:
            continue
        remote = re.search(r"(?:src|href)\s*=\s*[\"']?https?://|@import|url\(\s*[\"']?https?://", read(page), re.I)
        if remote:
            stop.append(f"{page.name} loads something from the network; designs must be self-contained")
    return stop, weak


def drift(item: Item) -> List[str]:
    """Differences between the repo as planned against and as it is."""
    base = json.loads(read(item.baseline))
    out = []
    for path, was in base["files"].items():
        now = digest(item.root / path)
        if now == was:
            continue
        what = "has appeared" if was == "absent" else "has gone" if now == "absent" else "has changed"
        since = git(item.root, "log", "--format=%h %s", "-n3", f"{base['commit']}..HEAD", "--", path) \
            if base["commit"] else ""
        out.append(f"`{path}` {what}" + (": " + "; ".join(since.splitlines()) if since else ""))
    return out


def plan_moved(item: Item) -> bool:
    return item.baseline.exists() and json.loads(read(item.baseline))["plan"] != digest(item.plan)


# -- commands -----------------------------------------------------------------
def cmd_new(item: Item, a) -> int:
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", item.slug):
        fail("use lower-case words joined by hyphens for the workitem name")
    if item.dir.exists():
        fail(f"{item.dir} already exists")
    title = a.title or item.slug.replace("-", " ").capitalize()
    for name in ("PLAN.md", "STATE.md"):
        text = read(ASSETS / name)
        for k, v in {"SLUG": item.slug, "TITLE": title, "DATE": date.today().isoformat()}.items():
            text = text.replace("{{" + k + "}}", v)
        write(item.dir / name, text)
    print(f"Created {item.dir.relative_to(item.root).as_posix()} with PLAN.md and STATE.md")
    if git(item.root, "check-ignore", "--no-index", str(item.plan)):
        print("warning: git ignores this folder, so the workitem will not reach other machines or worktrees")
    return 0


def cmd_list(item: Item, a) -> int:
    base = item.root / ".claude" / "workitems"
    found = [Item(item.root, p.parent.name) for p in sorted(base.glob("*/STATE.md"))]
    for it in found:
        m = it.meta()
        waiting = sum(q.get("status", "").lower() in ("open", "proposed") for q in questions(read(it.state)))
        print(f"{m.get('status', '?'):<12} {it.slug:<28} {m.get('title', '')}"
              + (f"  [{waiting} unanswered]" if waiting else ""))
    if not found:
        print("No workitems yet.")
    return 0


def cmd_check(item: Item, a) -> int:
    item.must_exist()
    status = item.meta().get("status")
    stop, weak = review(item, implementing=status in ("in-progress", "blocked", "done"))
    if plan_moved(item):
        stop.append("PLAN.md has changed since the user approved it. Show them the change and `approve` again.")
    for s in stop:
        print("must fix:", s)
    for w in weak:
        print("consider:", w)
    if not stop:
        approved = item.meta().get("approved")
        print("Complete." + ("" if approved else " Ask the user to review the plan, then record their approval."))
    return 1 if stop else 0


def cmd_approve(item: Item, a) -> int:
    item.must_exist()
    if not a.quote.strip():
        fail("--quote needs the user's own words of approval")
    status = item.meta().get("status")
    if status in ("done", "abandoned"):
        fail(f"this workitem is {status}")
    stop, _ = review(item, implementing=status in ("in-progress", "blocked"))
    if stop:
        print("\n".join(f"must fix: {s}" for s in stop))
        fail("not approved: the plan is incomplete")
    rows, _ = affected(read(item.plan))
    old = json.loads(read(item.baseline)) if item.baseline.exists() and status in ("in-progress", "blocked") else None
    files = {p: (old["files"].get(p) if old else None) or digest(item.root / p) for p, _ in rows}
    write(item.baseline, json.dumps({"commit": old["commit"] if old else git(item.root, "rev-parse", "HEAD"),
                                     "plan": digest(item.plan), "files": files}, indent=1) + "\n")
    quote = " ".join(a.quote.split())
    item.set_meta(status=status if old else "ready", approved=f'{date.today().isoformat()} "{quote}"')
    item.log(f'Plan approved by the user: "{quote}"')
    print(f"Approved, with {len(files)} file(s) fingerprinted. The workitem is ready to implement.")
    return 0


def cmd_drift(item: Item, a) -> int:
    item.must_exist()
    if not item.baseline.exists():
        fail("the plan has not been approved, so there is nothing to compare with")
    moved = drift(item)
    commit = json.loads(read(item.baseline))["commit"]
    n = git(item.root, "rev-list", "--count", f"{commit}..HEAD") if commit else ""
    print(f"Planned at {commit[:9] or 'no commit'}; {n or 'an unknown number of'} commit(s) since.")
    for m in moved:
        print("moved:", m)
    if not moved:
        print("Every file the plan names is as it was. Go ahead.")
        return 0
    print("Read what moved. If the plan's facts still hold, log that and go ahead; if not, return to planning.")
    return 1


def cmd_status(item: Item, a) -> int:
    item.must_exist()
    was = item.meta().get("status")
    if a.status == "ready":
        fail("a workitem becomes ready through `approve`, with the user's words")
    if a.status in ("in-progress", "done"):
        if not item.meta().get("approved") or not item.baseline.exists():
            fail("the user has not approved this plan yet")
        if plan_moved(item):
            fail("PLAN.md has changed since it was approved. Get the change approved first.")
        if a.status == "in-progress" and was == "ready" and drift(item) and not a.note:
            fail("the repo has moved since planning. Run `drift`, then pass --note saying why the plan still holds.")
    item.set_meta(status=a.status)
    item.log(f"{was} -> {a.status}" + (f": {a.note}" if a.note else ""))
    print(f"{item.slug}: {was} -> {a.status}")
    return 0


def cmd_archive(item: Item, a) -> int:
    item.must_exist()
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", a.label):
        fail("--label should be lower-case words joined by hyphens")
    base = item.dir / "archive"
    nums = [int(p.name[:2]) for p in base.glob("[0-9][0-9]-*")] if base.exists() else []
    dst = base / f"{max(nums, default=0) + 1:02d}-{a.label}"
    dst.mkdir(parents=True)
    old = read(item.plan)
    keep = sections(old)
    for extra in a.move:
        src = (item.dir / extra).resolve()
        if item.dir.resolve() not in src.parents or not src.exists() or src in (item.plan.resolve(), item.state.resolve()):
            fail(f"cannot move {extra}: not a file in this workitem")
        shutil.move(str(src), str(dst / src.name))
    write(dst / "PLAN.md", f"> **Abandoned {date.today().isoformat()}.** {a.reason}\n>\n"
                           f"> Kept so nobody repeats it. Do not implement this.\n\n{old}")
    text = read(ASSETS / "PLAN.md").replace("{{TITLE}}", item.meta().get("title", item.slug))
    past = "" if "TODO" in keep.get("Rejected directions", "TODO") else keep["Rejected directions"] + "\n"
    if past.lower().startswith("none"):
        past = ""
    entry = f"- [{a.label}](archive/{dst.name}/PLAN.md): {a.reason}"
    text = re.sub(r"(## Rejected directions\n).*?(?=\n## )", lambda m: f"{m.group(1)}\n{past}{entry}\n", text, flags=re.S)
    write(item.plan, text)
    if item.baseline.exists():
        shutil.move(str(item.baseline), str(dst / "baseline.json"))
    item.set_meta(status="planning", approved="")
    item.log(f"Archived the '{a.label}' direction: {a.reason}")
    print(f"Archived to {dst.relative_to(item.root).as_posix()}. PLAN.md is a fresh template that records why.")
    print("Carry over what is still true, and recheck each question: a new direction can reopen settled ones.")
    return 0


def cmd_visual(item: Item, a) -> int:
    item.must_exist()
    dst = item.dir / "visuals" / f"{a.name}.html"
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", a.name) or dst.exists():
        fail(f"{a.name!r} is taken or is not lower-case words joined by hyphens")
    write(dst, read(ASSETS / "visual.html").replace("{{TITLE}}", a.title or a.name.replace("-", " ").capitalize()))
    print(f"Created {dst}\nReplace the example content, link it from PLAN.md, and ask the user to open it.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="repository root (default: found from the current directory)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def cmd(name: str, fn, text: str, slug: bool = True):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(fn=fn)
        if slug:
            p.add_argument("slug")
        return p

    cmd("new", cmd_new, "create a workitem from the templates").add_argument("--title")
    cmd("list", cmd_list, "list workitems and their status", slug=False)
    cmd("check", cmd_check, "report what stops the plan being handed over")
    cmd("approve", cmd_approve, "record the user's approval and fingerprint the repo").add_argument(
        "--quote", required=True, help="the user's own words")
    cmd("drift", cmd_drift, "compare the repo with how it was at approval")
    p = cmd("status", cmd_status, "move a workitem along")
    p.add_argument("status", choices=STATUSES)
    p.add_argument("--note", default="")
    p = cmd("archive", cmd_archive, "set the current direction aside and start a fresh plan")
    p.add_argument("--label", required=True, help="short name for the abandoned direction")
    p.add_argument("--reason", required=True)
    p.add_argument("--move", action="append", default=[], help="supporting file that belongs to the old direction")
    p = cmd("visual", cmd_visual, "create a self-contained HTML design from the template")
    p.add_argument("name")
    p.add_argument("--title")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    here = Path(a.root or os.getcwd()).resolve()
    root = Path(git(here, "rev-parse", "--show-toplevel") or here).resolve()
    return a.fn(Item(root, getattr(a, "slug", "")), a)


if __name__ == "__main__":
    sys.exit(main())
