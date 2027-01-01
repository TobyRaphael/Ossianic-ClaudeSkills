"""Compare the machine with what was set up, which may have been changed in the UI or by hand."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import VERSION, agent, common, guard, models, server


def listening(port: int) -> List[str]:
    """Local addresses with something listening on the port."""
    if common.env("LISTENING"):
        text = common.env("LISTENING")
    elif not common.probing():
        return []
    elif common.system() == "Windows":
        text = common.run(["netstat", "-ano", "-p", "tcp"])[1] + common.run(["netstat", "-ano", "-p", "tcpv6"])[1]
    elif common.system() == "Linux":
        text = common.run(["ss", "-ltn"])[1]
    else:
        text = common.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"])[1]
    found = []
    for line in text.splitlines():
        if "LISTEN" in line:
            m = re.search(rf"(\S+):{port}(?!\d)", line)
            if m:
                found.append(m.group(1))
    return sorted(set(found))


def context_of(entry: Dict[str, Any]) -> Optional[int]:
    for k, v in entry.items():
        if re.fullmatch(r"context(_?length)?|contextLength", k, re.I) and isinstance(v, int):
            return v
    return None


def check(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []

    def differs(what: str, recorded: Any, actual: Any) -> None:
        items.append({"what": what, "recorded": recorded, "actual": actual})

    runtime = agent.runtime_dir() / "llm" / "__init__.py"
    if state.get("agent"):
        m = re.search(r'VERSION = "([^"]+)"', runtime.read_text(encoding="utf-8")) if runtime.is_file() else None
        if not m or m.group(1) != VERSION:
            differs("tool server copy", VERSION, m.group(1) if m else None)
    model = state.get("model") or {}
    if model.get("path") and not Path(model["path"]).exists():
        differs("model file", model["path"], None)
    lms = common.tool("lms")
    if lms and server.lms_processes():
        recorded = (state.get("versions") or {}).get("lms")
        actual = common.lms_version(lms)
        if recorded and actual and recorded != actual:
            differs("lms version", recorded, actual)
        status = common.run_json(lms + ["server", "status", "--json", "--quiet"]) or {}
        if status.get("running") and state.get("backend") == "lmstudio" and status.get("port") != state.get("port"):
            differs("server port", state.get("port"), status.get("port"))
        loaded = common.run_json(lms + ["ps", "--json"])
        for entry in loaded if isinstance(loaded, list) else []:
            names = [str(entry.get(k)) for k in ("identifier", "modelKey", "path") if entry.get(k)]
            if model.get("key") not in names:
                differs("loaded model", model.get("key"), names[0] if names else entry)
                continue
            context = context_of(entry)
            wanted = (state.get("load") or {}).get("context")
            if context and context != wanted:
                differs("context length", wanted, context)
    for address in listening(state.get("port", server.PORT)):
        if address not in ("127.0.0.1", "[::1]", "::1", "localhost"):
            differs("bind address (reachable from the network)", "127.0.0.1", address)
    if (state.get("agent") or {}).get("auto"):
        guard = agent.guard_path()
        if not guard.is_file() or guard.read_text(encoding="utf-8", errors="replace") != agent.guard_source(state):
            differs("auto mode plugin", "as written by this skill", "changed" if guard.is_file() else "missing")
    owned = (state.get("agent") or {}).get("owned") or {}
    if owned:
        config = common.read_json(agent.config_path())
        if not isinstance(config, dict):
            differs("OpenCode config", "written by this skill", "missing or not plain JSON")
        else:
            for path, value in owned.items():
                if path in ("permissions", "instructions"):
                    missing = [v for v in value if v not in config.get(path, [])]
                    if missing:
                        differs(f"OpenCode {path}", missing, "removed")
                    continue
                node: Any = config
                for part in path.split("."):
                    node = node.get(part) if isinstance(node, dict) else None
                if node != value:
                    differs(f"OpenCode {path}", value, node)
    return items


def adopt(state: Dict[str, Any], items: List[Dict[str, Any]]) -> None:
    for d in items:
        what, actual = d["what"], d["actual"]
        if what == "context length":
            state["load"]["context"] = actual
        elif what == "server port":
            state["port"] = actual
        elif what == "lms version":
            state["versions"]["lms"] = actual
        elif what == "loaded model" and isinstance(actual, str):
            state["model"] = {"key": actual, **{k: v for k, v in models.find(actual).items() if k in ("repo", "path")}}
        elif what == "auto mode plugin":
            state["agent"]["auto"] = False  # it is the user's now, or gone
        elif what.startswith("OpenCode "):
            path = what[len("OpenCode "):]
            if path in ("permissions", "instructions"):
                state["agent"]["owned"][path] = [v for v in state["agent"]["owned"][path] if v not in d["recorded"]]
            elif path in state["agent"]["owned"]:
                del state["agent"]["owned"][path]  # it is the user's now


def command(a, result: common.Result) -> None:
    state = common.state()
    if not state.get("model"):
        result.data = {"set_up": False, "differences": []}
        return
    items = check(state)
    reminder = guard.due(state)
    if reminder:
        result.warn(reminder)
    result.data = {"set_up": True, "differences": items}
    if a.adopt:
        adopt(state, items)
        common.save_state(state)
        result.data["adopted"] = True
    elif a.restore:
        result.action("start the server and load the recorded model and context")
        if state.get("agent"):
            result.action("rewrite our OpenCode settings", path=str(agent.config_path()))
        result.data["applied"] = a.apply
        if a.apply:
            server.start(state, common.Result())
            if state.get("agent"):
                # Forget edits to our own keys, so that configure puts them back.
                config = common.read_json(agent.config_path())
                if isinstance(config, dict):
                    for path in state["agent"]["owned"]:
                        if path not in ("permissions", "instructions"):
                            node = config
                            *parents, leaf = path.split(".")
                            for part in parents:
                                node = node.get(part, {})
                            node.pop(leaf, None)
                    common.write_json(agent.config_path(), config)
                agent.configure(True, result)
