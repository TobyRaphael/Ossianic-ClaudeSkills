#!/usr/bin/env python3
"""Install the skills in this repository into a Claude environment.

  install.py list                              what is here, and its state at the destination
  install.py install workitem                  install or update for this user (~/.claude/skills)
  install.py install --all --project ../app    into another repository's .claude/skills
  install.py install --all --link              link instead of copy, for working on the skills
  install.py update                            refresh whatever is already installed and out of date
  install.py uninstall workitem
  install.py validate                          check every skill in this repository

Standard library only, Python 3.9+. Never overwrites something it did not
install, or local edits to something it did, unless given --force, and then it
keeps a backup.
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
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

REPO = Path(__file__).resolve().parents[4]
SOURCE = REPO / "skills"
MARKER = ".skill-install.json"
IGNORED = {"__pycache__", ".DS_Store", "Thumbs.db", ".pytest_cache", MARKER}


def fail(msg: str) -> None:
    raise SystemExit(f"error: {msg}")


# -- the repository's skills --------------------------------------------------
def skills() -> Dict[str, Path]:
    return {p.parent.name: p.parent for p in sorted(SOURCE.glob("*/SKILL.md"))}


def frontmatter(path: Path) -> Dict[str, str]:
    m = re.match(r"---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(\r?\n|$)", path.read_text(encoding="utf-8-sig"), re.S)
    out: Dict[str, str] = {}
    key = ""
    for line in (m.group(1).splitlines() if m else []):
        kv = re.match(r"([A-Za-z][\w-]*):\s*(.*)", line)
        if kv:
            key, val = kv.group(1), kv.group(2).strip()
            out[key] = "" if val in (">", ">-", "|", "|-") else val.strip("\"'")
        elif key and line.startswith((" ", "\t")):
            out[key] = f"{out[key]} {line.strip()}".strip()
    return out


def problems(path: Path) -> List[str]:
    text = (path / "SKILL.md").read_text(encoding="utf-8-sig")
    meta, out = frontmatter(path / "SKILL.md"), []
    if not meta:
        return ["SKILL.md has no frontmatter"]
    if meta.get("name") != path.name:
        out.append(f"name is {meta.get('name')!r}, but the folder is {path.name!r}")
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", path.name) or len(path.name) > 64:
        out.append("folder name should be lower-case words joined by hyphens, 64 characters at most")
    desc = meta.get("description", "")
    if not desc:
        out.append("no description, so nothing will ever trigger it")
    elif len(desc) > 1024:
        out.append(f"description is {len(desc)} characters; the limit is 1024")
    if "<" in desc or ">" in desc:
        out.append("description contains angle brackets")
    if len(text.splitlines()) > 500:
        out.append("SKILL.md is over 500 lines; move detail into references/")
    for ref in set(re.findall(r"(?:\]\(|`|\$\{CLAUDE_SKILL_DIR\}/)((?:scripts|references|assets)/[\w./-]+)", text)):
        if not (path / ref.rstrip(".")).exists():
            out.append(f"SKILL.md mentions {ref}, which does not exist")
    return out


def contents(root: Path) -> Dict[str, str]:
    """Relative path -> content hash. Line endings are normalised so that a
    checkout's autocrlf setting does not look like an edit."""
    out = {}
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED)
        for n in sorted(names):
            if n in IGNORED or n.endswith((".pyc", ".pyo")):
                continue
            p = Path(base, n)
            out[p.relative_to(root).as_posix()] = hashlib.sha256(
                p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]
    return out


def commit() -> str:
    def git(*args: str) -> str:
        try:
            return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True).stdout.strip()
        except OSError:
            return ""
    head = git("rev-parse", "--short", "HEAD")
    return head + ("+uncommitted" if head and git("status", "--porcelain", "--", "skills") else "")


# -- the destination ----------------------------------------------------------
def destination(a) -> Path:
    if a.target:
        return Path(a.target).expanduser().resolve()
    if a.project:
        root = Path(a.project).expanduser().resolve()
        if not root.is_dir():
            fail(f"{root} is not a folder")
        return root / ".claude" / "skills"
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser() / "skills"


def is_link(p: Path) -> bool:
    """True for symlinks and for Windows junctions, which os.path.islink misses."""
    if p.is_symlink():
        return True
    try:
        return bool(os.lstat(p).st_file_attributes & 0x400)  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        return False


def marker(dst: Path) -> Optional[dict]:
    try:
        return json.loads((dst / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def state(name: str, dest: Path) -> str:
    dst, src = dest / name, SOURCE / name
    if is_link(dst):
        try:
            return "linked" if dst.resolve() == src.resolve() else "foreign"
        except OSError:
            return "foreign"
    if not dst.exists():
        return "absent"
    m = marker(dst)
    if m is None:
        return "foreign"
    now = contents(dst)
    if now == contents(src):
        return "current"
    return "outdated" if now == m["files"] else "edited"


DESCRIBE = {"linked": "linked to this repository", "foreign": "present, but not installed from here",
            "absent": "not installed", "current": "installed, up to date",
            "outdated": "installed, update available", "edited": "installed, then edited in place"}


def set_aside(dst: Path) -> Path:
    """Move an installed copy out of the skills folder, where it would still load."""
    vault = dst.parent.parent / "skill-backups"
    vault.mkdir(parents=True, exist_ok=True)
    out = vault / f"{dst.name}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    shutil.move(str(dst), str(out))
    return out


def unlink(dst: Path) -> None:
    os.unlink(dst) if dst.is_symlink() else os.rmdir(dst)  # rmdir drops a junction, not its target


def link(src: Path, dst: Path) -> None:
    try:
        os.symlink(src, dst, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import _winapi  # junctions need no special privilege on Windows
        _winapi.CreateJunction(str(src), str(dst))


def copy(src: Path, dst: Path) -> None:
    """Build the copy beside its destination, then swap it in, so a failure
    part-way never leaves a half-installed skill."""
    tmp, old = dst.parent / f".{dst.name}.new", dst.parent / f".{dst.name}.old"
    for p in (tmp, old):
        if p.exists():
            shutil.rmtree(p)
    shutil.copytree(src, tmp, ignore=lambda d, names: [n for n in names if n in IGNORED or n.endswith(".pyc")])
    info = {"from": str(REPO), "commit": commit(), "files": contents(tmp),
            "installed": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    (tmp / MARKER).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
    if dst.exists():
        os.rename(dst, old)
    try:
        os.rename(tmp, dst)
    except OSError:
        if old.exists():
            os.rename(old, dst)
        raise
    shutil.rmtree(old, ignore_errors=True)


# -- commands -----------------------------------------------------------------
def chosen(a) -> List[str]:
    known = skills()
    names = list(known) if getattr(a, "all", False) else a.names
    unknown = [n for n in names if n not in known]
    if unknown:
        fail(f"no skill called {', '.join(unknown)} here. Available: {', '.join(known) or 'none'}")
    if not names:
        fail(f"name a skill, or pass --all. Available: {', '.join(known) or 'none'}")
    return list(dict.fromkeys(names))


def cmd_list(a) -> int:
    dest = destination(a)
    print(f"Destination: {dest}")
    for name, path in skills().items():
        desc = frontmatter(path / "SKILL.md").get("description", "")
        print(f"  {name:<16} {DESCRIBE[state(name, dest)]}\n{'':<19}{desc[:110]}{'...' if len(desc) > 110 else ''}")
    return 0


def cmd_install(a) -> int:
    dest, bad = destination(a), 0
    for name in chosen(a):
        src, dst, st = SOURCE / name, dest / name, state(name, dest)
        broken = problems(src)
        if broken:
            print(f"{name}: not installed, the skill is invalid: {'; '.join(broken)}")
            bad = 1
            continue
        if st == ("linked" if a.link else "current"):
            print(f"{name}: already {'linked' if a.link else 'up to date'}")
            continue
        if st in ("foreign", "edited") and not a.force:
            print(f"{name}: left alone, because it is {DESCRIBE[st]} ({dst}). --force replaces it and keeps a backup.")
            bad = 1
            continue
        how = "link" if a.link else "copy"
        if a.dry_run:
            print(f"{name}: would {how} to {dst} (now: {DESCRIBE[st]})")
            continue
        dest.mkdir(parents=True, exist_ok=True)
        if is_link(dst):
            unlink(dst)
        elif st in ("foreign", "edited"):
            print(f"{name}: previous version kept at {set_aside(dst)}")
        elif a.link and dst.exists():
            shutil.rmtree(dst)  # an unmodified copy of ours
        (link if a.link else copy)(src, dst)
        print(f"{name}: {'updated' if st == 'outdated' else 'linked' if a.link else 'installed'} at {dst}")
    return bad


def cmd_update(a) -> int:
    dest = destination(a)
    a.names = [n for n in skills() if state(n, dest) in ("outdated", "edited")]
    a.all = a.link = False
    if not a.names:
        print("Everything installed from here is up to date.")
        return 0
    return cmd_install(a)


def cmd_uninstall(a) -> int:
    dest, bad = destination(a), 0
    for name in list(dict.fromkeys(a.names)):
        if not re.fullmatch(r"[a-z0-9-]+", name):
            fail(f"not a skill name: {name!r}")
        dst = dest / name
        m = marker(dst)
        # Skills since removed from the repository can still be uninstalled.
        st = state(name, dest) if name in skills() or is_link(dst) or not dst.exists() else \
            ("foreign" if m is None else "outdated" if contents(dst) == m["files"] else "edited")
        if st == "absent":
            print(f"{name}: not installed")
        elif st in ("foreign", "edited") and not a.force:
            print(f"{name}: left alone, because it is {DESCRIBE[st]}. --force removes it and keeps a backup.")
            bad = 1
        elif a.dry_run:
            print(f"{name}: would remove {dst}")
        elif st == "linked" or is_link(dst):
            unlink(dst)
            print(f"{name}: link removed")
        elif st in ("foreign", "edited"):
            print(f"{name}: moved to {set_aside(dst)}")
        else:
            shutil.rmtree(dst)
            print(f"{name}: removed")
    return bad


def cmd_validate(a) -> int:
    bad = 0
    here = Path(__file__).resolve().parents[1]
    for name, path in {**skills(), here.name: here}.items():
        found = problems(path)
        bad |= bool(found)
        print(f"{name}: {'ok' if not found else ''}{'; '.join(found)}")
    for d in sorted(p for p in SOURCE.iterdir() if p.is_dir()):
        if not (d / "SKILL.md").exists():
            print(f"{d.name}: no SKILL.md")
            bad = 1
    return bad


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    where = argparse.ArgumentParser(add_help=False)
    g = where.add_mutually_exclusive_group()
    g.add_argument("--project", metavar="DIR", help="use DIR/.claude/skills")
    g.add_argument("--target", metavar="DIR", help="use this skills folder exactly (other tools, containers)")
    act = argparse.ArgumentParser(add_help=False)
    act.add_argument("--force", action="store_true", help="replace foreign or edited copies, keeping a backup")
    act.add_argument("--dry-run", action="store_true")

    sub.add_parser("list", parents=[where], help="show skills and their state").set_defaults(fn=cmd_list)
    p = sub.add_parser("install", parents=[where, act], help="install or update skills")
    p.add_argument("names", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--link", action="store_true", help="link to this repository instead of copying")
    p.set_defaults(fn=cmd_install)
    sub.add_parser("update", parents=[where, act], help="update what is installed").set_defaults(fn=cmd_update)
    p = sub.add_parser("uninstall", parents=[where, act], help="remove installed skills")
    p.add_argument("names", nargs="+")
    p.set_defaults(fn=cmd_uninstall)
    sub.add_parser("validate", help="check the skills in this repository").set_defaults(fn=cmd_validate)
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
