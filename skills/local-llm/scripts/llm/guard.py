"""Review what the person approved in auto mode, and keep their additions to the allow-list.

The guard plugin writes every decision and every answer to guard.log. Additions are word patterns in
guard-allow.json: `*` is one word that is not an option, and a final `**` is any remaining words. They only satisfy
"I do not recognise this"; the fixed dangerous, secret and outside-the-project checks still come first.
"""
from __future__ import annotations

import datetime
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import common

# Programs that run whatever they are handed, so a pattern must say what that is.
RUNNERS = re.compile(r"^(python[0-9.]*|py|node|ruby|perl|php|lua|java|deno|bun|bash|sh|zsh|fish|cmd|powershell|pwsh|env|"
                     r"xargs|time|timeout|nohup|watch|start|make|just|npm|pnpm|yarn|npx|cargo|go|dotnet|git)(\.exe|\.cmd)?$", re.I)
WORD = re.compile(r""""[^"]*"|'[^']*'|\S+""")
DUE_COUNT, DUE_DAYS = 10, 7


def log_path() -> Path:
    return common.state_home() / "guard.log"


def allow_path() -> Path:
    return common.state_home() / "guard-allow.json"


def entries() -> List[Dict[str, Any]]:
    try:
        lines = log_path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def additions() -> List[Dict[str, Any]]:
    have = common.read_json(allow_path())
    return have if isinstance(have, list) else []


def approved(since: str) -> List[Dict[str, Any]]:
    """Prompts the person said yes to after `since`, once each however many plugin copies saw the answer."""
    seen, out = set(), []
    for e in entries():
        if e.get("reply") in ("once", "always") and e.get("time", "") > since and e.get("id") not in seen:
            seen.add(e.get("id"))
            out.append(e)
    return out


def suggest(command: str) -> Optional[str]:
    """The class a command belongs to: its program, subcommand and options, with the values left open."""
    if re.search(r"[;&|<>\n`$(){}#^]", command):
        return None
    words = WORD.findall(command)
    if not words or "*" in words[0]:
        return None
    out = [words[0]]
    for i, word in enumerate(words[1:], 1):
        script = i == 1 and RUNNERS.match(words[0]) and re.fullmatch(r"[\w.\\/-]+", word)
        if word.startswith("-"):
            out.append(word.split("=")[0] + "=*" if "=" in word else word)
        elif script or (i == 1 and re.fullmatch(r"[A-Za-z][\w-]*", word)):
            out.append(word)
        else:
            out.append("*")
    return " ".join(out)


def too_broad(pattern: str) -> Optional[str]:
    words = pattern.split()
    if not words or "*" in words[0]:
        return "the program must be named"
    if "**" in words[:-1] or any("**" in w and w != "**" for w in words):
        return "`**` can only be the last word"
    literal = [w for w in words if "*" not in w]
    if words[-1] == "**" and len(literal) < 2:
        return "name more than the program before `**`"
    if RUNNERS.match(words[0]) and len(words) > 1 and "*" in words[1]:
        return f"`{words[0]}` runs what it is given, so say what that is (the second word)"
    if RUNNERS.match(words[0]) and len(words) == 1:
        return f"`{words[0]}` alone can do anything"
    return None


def saved_approvals() -> Optional[List[Dict[str, Any]]]:
    """OpenCode's own "allow always" rules, or None when it cannot be asked."""
    opencode = common.tool("opencode")
    reply = common.run_json(opencode + ["api", "GET", "/api/permission/saved"], 60) if opencode else None
    return reply.get("data") if isinstance(reply, dict) else None


def is_broad_saved(rule: Dict[str, Any]) -> bool:
    resource = str(rule.get("resource", ""))
    return rule.get("action") == "shell" and bool(too_broad(re.sub(r"(?<=\s)\*$", "**", resource.strip())))


def due(state: Dict[str, Any]) -> Optional[str]:
    """A reminder to review, when there is enough to look at or it has waited long enough."""
    waiting = approved((state.get("guard") or {}).get("reviewed", ""))
    if not waiting:
        return None
    oldest = datetime.datetime.strptime(waiting[0]["time"][:10], "%Y-%m-%d").date()
    if len(waiting) < DUE_COUNT and (datetime.date.today() - oldest).days < DUE_DAYS:
        return None
    return (f"{len(waiting)} approvals have not been reviewed for the auto-mode allow-list. "
            "Ask Claude to run the local-llm guard review.")


def review(state: Dict[str, Any], everything: bool, result: common.Result) -> None:
    since = "" if everything else (state.get("guard") or {}).get("reviewed", "")
    reasons = {e.get("resource"): e.get("why") for e in entries() if e.get("now") == "ask"}
    groups: Dict[str, Dict[str, Any]] = {}
    for e in approved(since):
        if e.get("action") != "shell":
            continue
        for command in e.get("resources", []):
            if command not in reasons:
                continue  # part of the same prompt, but not what made it ask
            pattern = suggest(command)
            g = groups.setdefault(pattern or command, {"suggested": pattern, "once": 0, "always": 0, "examples": [],
                                                       "asked_because": reasons[command],
                                                       "project": e.get("project")})
            g[e["reply"]] += 1
            if command not in g["examples"] and len(g["examples"]) < 5:
                g["examples"].append(command)
    for g in groups.values():
        problem = too_broad(g["suggested"]) if g["suggested"] else "not a single plain command"
        if problem:
            g["suggested"], g["no_suggestion"] = None, problem
    saved = saved_approvals()
    if saved is None:
        result.warn("could not ask OpenCode for its saved approvals")
    result.data = {"groups": sorted(groups.values(), key=lambda g: -(g["once"] + g["always"])),
                   "additions": additions(),
                   "saved_in_opencode": [{**r, "too_broad": is_broad_saved(r)} for r in saved or []]}


def command(a, result: common.Result) -> None:
    state = common.state()
    if a.verb == "review":
        review(state, a.all, result)
        return
    if a.verb == "reviewed":
        state.setdefault("guard", {})["reviewed"] = datetime.datetime.utcnow().isoformat(timespec="milliseconds") + "Z"
        common.save_state(state)
        return
    have = additions()
    if a.verb == "allow":
        pattern = " ".join(a.pattern.split())
        problem = too_broad(pattern)
        if problem:
            raise common.Problem(f"`{pattern}` is too broad: {problem}")
        project = None if a.everywhere else Path(a.project).resolve().as_posix() if a.project else None
        if not a.everywhere and not project:
            raise common.Problem("say --project DIR, or --everywhere")
        have.append({"pattern": pattern, "project": project, "added": datetime.date.today().isoformat()})
        result.action(f"allow `{pattern}` in {project or 'every project'}", path=str(allow_path()))
    elif a.verb == "remove":
        kept = [e for e in have if e.get("pattern") != a.pattern]
        if len(kept) == len(have):
            raise common.Problem(f"no addition has the pattern `{a.pattern}`")
        have = kept
        result.action(f"stop allowing `{a.pattern}`", path=str(allow_path()))
    else:  # forget
        opencode = common.tool("opencode")
        if not opencode or not re.fullmatch(r"[\w-]+", a.id):
            raise common.Problem("OpenCode is not available, or that is not a saved approval id")
        result.action(f"delete OpenCode's saved approval {a.id}")
        if a.apply and common.run(opencode + ["api", "DELETE", "/api/permission/saved/" + a.id], 60)[0] != 0:
            result.fail("OpenCode did not delete it")
        result.data = {"applied": a.apply}
        return
    result.data = {"applied": a.apply, "file": str(allow_path())}
    if a.apply:
        common.write_json(allow_path(), have)
