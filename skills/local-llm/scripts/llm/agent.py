"""Point OpenCode at the local backend, and tell other harnesses how to reach it."""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import common, server


def config_dir() -> Path:
    return common.user_home() / ".config" / "opencode"


def config_path() -> Path:
    jsonc = config_dir() / "opencode.jsonc"
    return jsonc if jsonc.exists() else config_dir() / "opencode.json"


def runtime_dir() -> Path:
    return common.state_home() / "runtime"


GUARD_MARK = "// local-llm auto mode."


def guard_path() -> Path:
    return config_dir() / "plugins" / "local-llm-guard.js"


def guard_source(state: Dict[str, Any]) -> str:
    """The auto-mode plugin with this setup's model filled in."""
    provider = "llamacpp" if state.get("backend") == "llamacpp" else "lmstudio"
    settings = {"model": {"providerID": provider, "id": state["model"]["key"]}, "timeoutMs": 60000,
                "baseURL": f"http://127.0.0.1:{state.get('port', server.PORT)}/v1",
                "log": (common.state_home() / "guard.log").as_posix(),
                "allow": (common.state_home() / "guard-allow.json").as_posix()}
    text = (common.skill_dir() / "assets" / "guard.js").read_text(encoding="utf-8")
    return text.replace("__SETTINGS__", json.dumps(settings))


def synced_skills() -> List[str]:
    """Skills copied down from a claude.ai account. OpenCode finds them under ~/.claude/skills, but they drive
    tools that only Claude has, and their descriptions take up context."""
    return sorted({p.parent.name for p in (common.user_home() / ".claude" / "skills" / "synced").rglob("SKILL.md")})


def desired(state: Dict[str, Any]) -> Dict[str, Any]:
    key, port = state["model"]["key"], state.get("port", server.PORT)
    base = f"http://127.0.0.1:{port}/v1"
    if state.get("backend") == "llamacpp":
        name, provider = "llamacpp", {
            "name": "llama.cpp", "package": "@opencode/ai/providers/openai-compatible", "settings": {"baseURL": base},
            "models": {key: {"name": key, "limit": {"context": state["load"]["context"], "output": 8192}}}}
    else:
        name, provider = "lmstudio", {"settings": {"baseURL": base}}

    def rule(action: str, effect: str, resource: str = "*") -> Dict[str, str]:
        return {"action": action, "resource": resource, "effect": effect}

    return {
        "$schema": "https://opencode.ai/config.json",
        "model": f"{name}/{key}",
        "websearch": False,
        "instructions": [(common.state_home() / "agent-instructions.md").as_posix()],
        "providers": {name: provider},
        "mcp": {"servers": {"local-llm": {"type": "local", "codemode": False,
                                          # long enough for the person to answer and Claude to think
                                          "timeout": {"execution": 780000},
                                          "command": [sys.executable, str(runtime_dir() / "localllm.py"), "mcp"]}}},
        "permissions": [
            rule("edit", "ask"), rule("shell", "ask"), rule("shell", "deny", "claude *"),
            rule("shell", "deny", "*approve-claude*"),
            # `advice` would reach Claude around the approval rules; `tune` would unload the model doing the asking.
            rule("shell", "deny", "*localllm*advice*"), rule("shell", "deny", "*localllm*tune*"),
            *[rule("skill", "deny", name) for name in synced_skills()],
            rule("webfetch", "deny"), rule("websearch", "deny"),
            rule("execute", "deny"), rule("opencode_api", "deny"), rule("local-llm_*", "allow")],
    }


def merge(have: Dict[str, Any], want: Dict[str, Any], owned: Dict[str, Any]) \
        -> Tuple[Dict[str, Any], Dict[str, Any], List[str]]:
    """Add what is missing, update what we set before, and report what someone else set differently.
    Returns the new config, what is now ours (dotted path -> value) and the conflicts."""
    ours: Dict[str, Any] = {}
    conflicts: List[str] = []

    def walk(have_: Dict[str, Any], want_: Dict[str, Any], prefix: str) -> Dict[str, Any]:
        out = dict(have_)
        for k, v in want_.items():
            path = prefix + k
            if k == "permissions" and not prefix:
                rules = [r for r in out.get(k, []) if r not in owned.get(k, [])]
                added = [r for r in v if r not in rules]
                out[k] = rules + added  # last match wins, so ours go last
                ours[k] = added
            elif k == "instructions" and not prefix:
                items = [i for i in out.get(k, []) if i not in owned.get(k, [])]
                added = [i for i in v if i not in items]
                out[k] = items + added
                ours[k] = added
            elif path not in ("providers.lmstudio.settings.baseURL",) and isinstance(v, dict) \
                    and (k not in out or isinstance(out[k], dict)) and path not in ("mcp.servers.local-llm", "providers.llamacpp"):
                out[k] = walk(out.get(k, {}), v, path + ".")
            elif k not in out or out[k] == v or (path in owned and out[k] == owned[path]):
                if k not in out or path in owned:
                    ours[path] = v
                out[k] = v
            else:
                conflicts.append(f"{path} is already {json.dumps(out[k])}; left as it is (wanted {json.dumps(v)})")
        return out

    merged = walk(have, want, "")
    for gone in set(owned) - set(ours):  # e.g. the other backend's provider after a switch
        if gone.startswith("providers.") and gone.split(".")[1] not in want["providers"]:
            name = gone.split(".")[1]
            merged.get("providers", {}).pop(name, None)
    return merged, ours, conflicts


def refresh_runtime() -> None:
    """A copy of the scripts for the harness to run, so the config survives the skill moving."""
    src, dst = common.skill_dir() / "scripts", runtime_dir()
    if src.resolve() != dst.resolve():
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy(common.skill_dir() / "references" / "shortlist.json", dst / "shortlist.json")
        common.write_text(common.state_home() / "agent-instructions.md",
                          (common.skill_dir() / "assets" / "agent-instructions.md").read_text(encoding="utf-8"))


def configure(apply: bool, result: common.Result, auto: Optional[bool] = None) -> None:
    state = common.state()
    if not state.get("model"):
        raise common.Problem("nothing is set up yet. Choose a model and run `tune` first.")
    path, want = config_path(), desired(state)
    owned = (state.get("agent") or {}).get("owned", {})
    have: Any = {}
    if path.exists():
        try:
            have = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError:
            have = None
        if not isinstance(have, dict):
            result.data = {"config": str(path), "applied": False, "snippet": want}
            result.fail(f"{path} has comments or is not plain JSON, so it was not touched. Merge the snippet by hand.")
            return
    merged, ours, conflicts = merge(have, want, owned)
    for c in conflicts:
        result.warn(c)
    if auto is None:  # no flag: stay as it was
        auto = bool((state.get("agent") or {}).get("auto"))
    guard = guard_path()
    theirs = guard.exists() and not guard.read_text(encoding="utf-8", errors="replace").startswith(GUARD_MARK)
    if auto and theirs:
        raise common.Problem(f"{guard} exists and is not ours, so it was not replaced. Move it and run this again.")
    result.data = {"config": str(path), "applied": apply, "changes": ours, "auto": auto}
    result.action("write the OpenCode configuration", path=str(path))
    result.action("copy the tool server and instructions", path=str(common.state_home()))
    if auto:
        result.action("write the auto-mode plugin", path=str(guard))
    elif guard.exists() and not theirs:
        result.action("remove the auto-mode plugin", path=str(guard))
    if not apply:
        return
    refresh_runtime()
    if path.exists() and merged != have:
        backup = path.with_name(f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}.bak")
        shutil.copy(path, backup)
        result.data["backup"] = str(backup)
    if merged != have:
        common.write_json(path, merged)
    kept = {k: v for k, v in owned.items()  # forget the other backend's provider after a switch
            if not k.startswith("providers.") or k.split(".")[1] in want["providers"]}
    if auto:
        common.write_text(guard, guard_source(state))
    elif guard.exists() and not theirs:
        guard.unlink()
    state["agent"] = {"config_path": str(path), "owned": {**kept, **ours}, "auto": auto}
    common.save_state(state)


def show(result: common.Result) -> None:
    state = common.state()
    if not state.get("model"):
        raise common.Problem("nothing is set up yet")
    port = state.get("port", server.PORT)
    result.data = {
        "openai_base_url": f"http://127.0.0.1:{port}/v1", "anthropic_base_url": f"http://127.0.0.1:{port}",
        "model": state["model"]["key"], "context": (state.get("load") or {}).get("context"), "api_key": "any text",
        "claude_code_env": {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}", "ANTHROPIC_AUTH_TOKEN": "lmstudio",
                            "CLAUDE_CODE_ATTRIBUTION_HEADER": "0", "ANTHROPIC_MODEL": state["model"]["key"]},
        "opencode_config": str(config_path())}
    result.warn("An opencode.json inside a project overrides the global one and can loosen its permissions. "
                "Check it before running the agent in a repository you do not trust.")


def command(a, result: common.Result) -> None:
    if a.verb == "configure":
        configure(a.apply, result, a.auto)
    else:
        show(result)
