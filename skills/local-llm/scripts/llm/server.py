"""Start, stop and inspect whichever backend was set up."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from . import common, guard

PORT = 1234
IDLE = 3600
LMS_PROCESS = re.compile(r"^(lm studio( helper.*)?|lm-studio|llmster)(\.exe|\.appimage)?$", re.I)


def lms_processes() -> List[Dict[str, Any]]:
    return [p for p in common.processes() if LMS_PROCESS.match(p["name"])
            or re.search(r"[\\/]\.lmstudio[\\/].*llmster", p["cmdline"], re.I)]


def llama_processes() -> List[Dict[str, Any]]:
    return [p for p in common.processes() if p["name"].lower().startswith("llama-server")]


def lms_load(lms: List[str], key: str, context: int, gpu: Optional[str]) -> None:
    common.run(lms + ["unload", "--all"], 120)
    cmd = lms + ["load", key, "--context-length", str(context), "--ttl", str(IDLE), "--identifier", key,
                 "--parallel", "1", "-y"]  # one slot: one user, less memory
    if gpu:
        cmd += ["--gpu", gpu]
    code, out, err = common.run(cmd, 900)
    # `lms load` has been seen to hang after the model is in, so ask what is loaded before calling it a failure.
    if code != 0 and not is_loaded(lms, key, context):
        raise common.Problem(f"loading {key} failed: {common.plain(err or out)[-500:]}")


def is_loaded(lms: List[str], key: str, context: int) -> bool:
    got = common.run_json(lms + ["ps", "--json"])
    return any(m.get("identifier") == key and m.get("contextLength") == context
               for m in (got if isinstance(got, list) else []))


def lms_serve(lms: List[str], port: int) -> None:
    code, out, err = common.run(lms + ["server", "start", "--port", str(port), "--bind", "127.0.0.1"], 180)
    if code != 0:
        raise common.Problem(f"the LM Studio server did not start: {common.plain(err or out)[-500:]}")


def healthy(port: int, timeout: float = 3) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=timeout) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


def llama_start(path: str, alias: str, port: int, context: int, flags: List[str], wait: float = 900) -> int:
    exe = common.need("llama-server", "Run `install llamacpp`.")
    log = common.state_home() / "llama-server.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    cmd = exe + ["-m", path, "--alias", alias, "--host", "127.0.0.1", "--port", str(port), "-c", str(context),
                 "--jinja", "--parallel", "1", "--sleep-idle-seconds", str(IDLE)] + flags  # one slot: one user, less memory
    if healthy(port):
        raise common.Problem(f"something is already serving on port {port}")
    with log.open("ab") as out:
        kwargs: Dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": out, "stderr": out}
        if os.name == "nt":
            kwargs["creationflags"] = 0x00000200 | 0x08000000  # new process group, no window
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            raise common.Problem(f"llama-server exited with {proc.returncode}; see {log}")
        if healthy(port):
            return proc.pid
        time.sleep(1)
    proc.kill()
    raise common.Problem(f"llama-server was not ready after {wait:.0f} s; see {log}")


def kill(pid: int) -> None:
    if os.name == "nt":
        common.run(["taskkill", "/PID", str(pid), "/F"])
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def llama_stop(state: Dict[str, Any]) -> bool:
    """Kill the server we started, having checked that the id is still a llama-server."""
    pid = (state.get("pids") or {}).pop("llama-server", None)
    if pid and any(p["pid"] == pid for p in llama_processes()):
        kill(pid)
        return True
    return False


def close_app(force: bool) -> None:
    sysname = common.system()
    if sysname == "Windows":
        common.run(["taskkill", "/IM", "LM Studio.exe"] + (["/F", "/T"] if force else []))
    elif sysname == "Darwin" and not force:
        common.run(["osascript", "-e", 'quit app "LM Studio"'])
    else:
        for p in lms_processes():
            try:
                os.kill(p["pid"], signal.SIGKILL if force else signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass


def gone(seconds: float) -> bool:
    deadline = time.time() + seconds
    while lms_processes():
        if time.time() >= deadline:
            return False
        time.sleep(0.5)
    return True


def start(state: Dict[str, Any], result: common.Result) -> None:
    model, load = state.get("model"), state.get("load") or {}
    if not model:
        raise common.Problem("nothing is set up yet. Choose a model and run `tune` first.")
    port = state.get("port", PORT)
    if state.get("backend") == "llamacpp":
        if not model.get("path"):
            raise common.Problem("the model file is not recorded; run `tune` again")
        llama_stop(state)
        state.setdefault("pids", {})["llama-server"] = llama_start(
            model["path"], model["key"], port, load["context"], load.get("flags", []))
        common.save_state(state)
    else:
        lms = common.need("lms", "Install LM Studio and open it once.")
        lms_serve(lms, port)
        lms_load(lms, model["key"], load["context"], load.get("gpu"))
    result.data = {"url": f"http://127.0.0.1:{port}/v1", "model": model["key"], "context": load.get("context")}


def stop(state: Dict[str, Any], keep_app: bool, result: common.Result) -> None:
    done = []
    lms = common.tool("lms")
    if lms and lms_processes():  # calling lms when nothing runs would start it
        for args, label in ((["unload", "--all"], "unloaded models"), (["server", "stop"], "stopped the server"),
                            (["daemon", "down"], "stopped the daemon")):
            if common.run(lms + args, 120)[0] == 0:
                done.append(label)
    if llama_stop(state):
        done.append("stopped llama-server")
        common.save_state(state)
    opencode = common.tool("opencode")
    if opencode and any(p["name"].lower().startswith("opencode") for p in common.processes()):
        # Its background service keeps our tool server alive after the window is closed.
        if common.run(opencode + ["service", "stop"], 60)[0] == 0:
            done.append("stopped the OpenCode background service")
    docker = common.tool("docker")
    if (state.get("search") or {}).get("searxng") and docker:
        if common.run(docker + ["stop", "local-llm-searxng"], 60)[0] == 0:
            done.append("stopped SearXNG")
    if not keep_app and lms_processes():
        close_app(False)
        if not gone(10):
            # On Windows, closing only sends it to the tray. The models are out and the server stopped by now.
            close_app(True)
            gone(10)
        done.append("closed LM Studio")
    left = llama_processes() + ([] if keep_app else lms_processes())
    result.data = {"done": done, "still_running": [{"pid": p["pid"], "name": p["name"]} for p in left]}
    if left:
        result.fail("Some processes are still running. Quit LM Studio from its tray icon. "
                    "A llama-server this skill did not start is left alone.")


def status(state: Dict[str, Any], result: common.Result) -> None:
    lms, running = common.tool("lms"), lms_processes()
    data: Dict[str, Any] = {"lm_studio_running": bool(running), "llama_server_running": bool(llama_processes()),
                            "backend": state.get("backend"), "port": state.get("port", PORT),
                            "server": {"running": False}, "loaded": []}
    if lms and running:
        data["server"] = common.run_json(lms + ["server", "status", "--json", "--quiet"]) or {"running": False}
        data["loaded"] = common.run_json(lms + ["ps", "--json"]) or []
    if state.get("backend") == "llamacpp" and data["llama_server_running"]:
        data["server"] = {"running": healthy(data["port"]), "port": data["port"]}
    result.data = data


def command(a, result: common.Result) -> None:
    state = common.state()
    if a.verb == "start":
        start(state, result)
        reminder = guard.due(state)
        if reminder:
            result.warn(reminder)
    elif a.verb == "stop":
        stop(state, a.keep_app, result)
    else:
        status(state, result)
