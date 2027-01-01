"""Calls out to Claude, and when the person has to agree to them first."""
from __future__ import annotations

import secrets
import sys
import tempfile
import time
import json
from typing import Any, Dict, Optional

from . import common, web

CALLS = 10
HOUR = 3600
BUSY_SECONDS = 720  # 20% of an hour


def path():
    return common.state_home() / "callouts.json"


def load(now: Optional[float] = None) -> Dict[str, Any]:
    data = common.read_json(path(), {})
    now = now or time.time()
    data.setdefault("sessions", {})
    data.setdefault("pending", {})
    data["history"] = [h for h in data.get("history", []) if h["end"] > now - HOUR]
    return data


def used(data: Dict[str, Any]) -> float:
    return sum(h["seconds"] for h in data["history"])


def reason(data: Dict[str, Any], session: str) -> str:
    """Why this session must be asked before its next call, or '' if it need not."""
    s = data["sessions"].get(session)
    if not s:
        return "this is the first call to Claude in this session"
    if s["calls_since_confirm"] >= CALLS:
        return f"{CALLS} calls have been made since you last agreed"
    busy, then = used(data), s["seconds_at_confirm"]
    if busy >= BUSY_SECONDS and (then < BUSY_SECONDS or busy - then >= BUSY_SECONDS):
        return f"Claude has been working for {busy / 60:.0f} of the last 60 minutes"
    return ""


def confirm(data: Dict[str, Any], session: str) -> None:
    data["sessions"][session] = {"calls_since_confirm": 0, "confirmed_at": time.time(), "seconds_at_confirm": used(data)}
    data["pending"] = {c: s for c, s in data["pending"].items() if s != session}


def pend(session: str) -> str:
    data = load()
    code = next((c for c, s in data["pending"].items() if s == session), None) or secrets.token_hex(3)
    data["pending"][code] = session
    common.write_json(path(), data)
    return code


def approve(code: str) -> str:
    data = load()
    session = data["pending"].get(code)
    if not session:
        raise common.Problem(f"no call is waiting under the code {code!r}")
    confirm(data, session)
    common.write_json(path(), data)
    return session


def call(prompt: str, session: str) -> str:
    """Run Claude with no tools at all. The caller has already dealt with confirmation."""
    claude = common.tool("claude")
    if not claude:
        raise common.Problem("Claude Code is not installed on this machine")
    settings = common.state().get("claude", {})
    cmd = claude + ["-p", "--model", settings.get("model", "sonnet"), "--effort", settings.get("effort", "medium"),
                    "--tools", "", "--strict-mcp-config", "--safe-mode", "--no-session-persistence",
                    "--output-format", "json"]
    started = time.time()
    with tempfile.TemporaryDirectory() as empty:
        code, out, err = common.run(cmd, 600, text=prompt, cwd=empty)
    try:
        reply = json.loads(out)
    except ValueError:
        reply = {}
    data = load()
    data["history"].append({"end": time.time(), "seconds": reply.get("duration_ms", 0) / 1000
                            or time.time() - started})
    if session in data["sessions"]:
        data["sessions"][session]["calls_since_confirm"] += 1
    common.write_json(path(), data)
    if code != 0 or reply.get("is_error") or "result" not in reply:
        raise common.Problem(f"Claude did not answer: {str(reply.get('result') or err or out).strip()[:500]}")
    return web.envelope(str(reply["result"]), "claude")


def command(a, result: common.Result) -> None:
    # The agent's shell is not a terminal, so a model cannot approve its own call this way.
    if not sys.stdin.isatty():
        raise common.Problem("approval has to be typed by a person in a terminal")
    approve(a.code)
    result.data = {"approved": a.code}
