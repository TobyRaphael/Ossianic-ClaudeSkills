"""Paths, processes, the state file and the shape of every command's output."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class Problem(Exception):
    """Something the user can act on. The message is shown as it is."""


class Result:
    def __init__(self) -> None:
        self.ok = True
        self.data: Any = {}
        self.warnings: List[str] = []
        self.actions: List[Dict[str, Any]] = []

    def warn(self, text: str) -> None:
        self.warnings.append(text)

    def fail(self, text: str) -> None:
        self.ok = False
        self.warnings.append(text)

    def action(self, what: str, command: Optional[List[str]] = None, path: Optional[str] = None,
               bytes_: Optional[int] = None) -> None:
        a: Dict[str, Any] = {"what": what}
        if command:
            a["command"] = " ".join(f'"{c}"' if " " in c else c for c in command)
        if path:
            a["path"] = path
        if bytes_ is not None:
            a["bytes"] = bytes_
        self.actions.append(a)

    def emit(self) -> int:
        print(json.dumps({"ok": self.ok, "data": self.data, "warnings": self.warnings, "actions": self.actions},
                         indent=1))
        return 0 if self.ok else 1


def system() -> str:
    return platform.system()  # "Windows", "Darwin" or "Linux"


def env(name: str) -> str:
    return os.environ.get("LOCAL_LLM_" + name, "")


def probing() -> bool:
    """False in tests, so that the real machine's GPUs and processes stay out of the results."""
    return not env("NO_SYSTEM_PROBE")


def user_home() -> Path:
    return Path(env("USER_HOME") or Path.home()).expanduser()


def state_home() -> Path:
    return Path(env("HOME") or user_home() / ".local-llm").expanduser()


# -- running things -------------------------------------------------------------
def run(cmd: List[str], timeout: float = 60, text: Optional[str] = None,
        cwd: Optional[str] = None) -> Tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, input=text, capture_output=True, encoding="utf-8", errors="replace",
                           timeout=timeout, cwd=cwd, stdin=subprocess.DEVNULL if text is None else None)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:.0f} s"
    except OSError as e:
        return 127, "", str(e)
    return r.returncode, r.stdout or "", r.stderr or ""


def tool(name: str) -> Optional[List[str]]:
    """The command that runs a tool, or None. LOCAL_LLM_<NAME> overrides the search."""
    override = env(name.upper().replace("-", "_"))
    if override:
        if override.endswith(".py"):
            return [sys.executable, "-B", override] if Path(override).is_file() else None
        return [override] if Path(override).is_file() else None
    if not probing():
        return None
    found = shutil.which(name)
    if not found and system() == "Windows" and name in ("node", "npm", "opencode"):
        # Installed a moment ago: this process still has the old PATH.
        exe = {"node": "node.exe", "npm": "npm.cmd", "opencode": "opencode.cmd"}[name]
        for folder in (Path(os.environ.get("ProgramFiles", "")) / "nodejs", Path(os.environ.get("APPDATA", "")) / "npm"):
            if (folder / exe).is_file():
                found = str(folder / exe)
                break
    if not found and name == "lms":
        p = user_home() / ".lmstudio" / "bin" / ("lms.exe" if system() == "Windows" else "lms")
        found = str(p) if p.is_file() else None
    if not found and name == "llama-server":
        exe = "llama-server.exe" if system() == "Windows" else "llama-server"
        hits = sorted((state_home() / "llama.cpp").rglob(exe))
        found = str(hits[-1]) if hits else None
    return [found] if found else None


def need(name: str, hint: str) -> List[str]:
    found = tool(name)
    if not found:
        raise Problem(f"{name} was not found. {hint}")
    return found


def run_json(cmd: List[str], timeout: float = 60) -> Any:
    code, out, _ = run(cmd, timeout)
    if code != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


# -- files ----------------------------------------------------------------------
def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def write_text(path: Path, text: str) -> None:
    """Write beside the target and swap in, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(text.encode("utf-8"))
    os.replace(tmp, str(path))


def write_json(path: Path, value: Any) -> None:
    write_text(path, json.dumps(value, indent=1) + "\n")


def state() -> Dict[str, Any]:
    p = state_home() / "state.json"
    if p.exists():
        got = read_json(p)
        if not isinstance(got, dict):
            raise Problem(f"{p} is not readable JSON. Fix or delete it.")
        return got
    return {}


def save_state(value: Dict[str, Any]) -> None:
    write_json(state_home() / "state.json", {**value, "schema": 1})


def skill_dir() -> Path:
    return Path(__file__).resolve().parents[2]


# -- processes -------------------------------------------------------------------
def processes() -> List[Dict[str, Any]]:
    """[{pid, ppid, name, cmdline}] for everything running. LOCAL_LLM_PROCESSES names a JSON file to use instead."""
    if env("PROCESSES"):
        return read_json(Path(env("PROCESSES")), [])
    if not probing():
        return []
    out: List[Dict[str, Any]] = []
    if system() == "Windows":
        got = run_json(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
                        "ConvertTo-Json -Compress"], 60)
        for p in got if isinstance(got, list) else [got] if got else []:
            out.append({"pid": p.get("ProcessId"), "ppid": p.get("ParentProcessId"), "name": p.get("Name") or "",
                        "cmdline": p.get("CommandLine") or ""})
    else:
        code, text, _ = run(["ps", "-axo", "pid=,ppid=,comm=,args="])
        for line in text.splitlines() if code == 0 else []:
            parts = line.split(None, 3)
            if len(parts) >= 3:
                out.append({"pid": int(parts[0]), "ppid": int(parts[1]), "name": os.path.basename(parts[2]),
                            "cmdline": parts[3] if len(parts) > 3 else parts[2]})
    return others(out, os.getpid())


def plain(text: str) -> str:
    """Without terminal colours, spinners and progress lines."""
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    return "\n".join(ln for ln in text.splitlines() if ln.strip() and not re.match(r"\s*Loading .*%", ln))


def lms_version(lms: List[str]) -> str:
    """`lms version` prints a banner; the commit is the part that identifies a build."""
    text = plain(run(lms + ["version"], 30)[1])
    m = re.search(r"(?:CLI commit:|^lms)\s*(\S+)", text, re.M)
    return m.group(1) if m else ""


def others(found: List[Dict[str, Any]], me: int) -> List[Dict[str, Any]]:
    """Leave out this process and whatever launched it: a command that names a model is not using it."""
    parents = {p["pid"]: p.get("ppid") for p in found}
    mine: set = set()
    while me and me not in mine:
        mine.add(me)
        me = parents.get(me)
    return [p for p in found if p["pid"] not in mine]


def gib(n: float) -> float:
    return round(n / 2 ** 30, 1)
