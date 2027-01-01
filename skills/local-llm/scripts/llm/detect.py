"""GPUs, memory and installed tools."""
from __future__ import annotations

import ctypes
import glob
import platform
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import common

GIB = 2 ** 30
TOOLS = ("claude", "git", "docker", "node", "npm", "ollama", "lms", "llama-server", "opencode")
UNIFIED_APU = re.compile(r"Radeon\s*(\(TM\))?\s*80[56]0S|GB10|Tegra|Jetson", re.I)  # Strix Halo, DGX Spark, Jetson


def kind(name: str) -> str:
    if UNIFIED_APU.search(name):
        return "unified"
    if re.search(r"intel", name, re.I):
        return "discrete" if re.search(r"\bArc\b.*\b[AB]\d{3}\b", name, re.I) else "integrated"
    if re.search(r"amd|radeon", name, re.I) and re.search(r"Graphics$|\b\d{3}M\b", name.strip(), re.I):
        return "integrated"
    return "discrete"


def nvidia() -> List[Dict[str, Any]]:
    smi = common.tool("nvidia-smi")
    if not smi:
        return []
    code, out, _ = common.run(smi + ["--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    gpus = []
    for line in out.splitlines() if code == 0 else []:
        name, _, mib = line.rpartition(",")
        if not name:
            continue
        mib = mib.strip()
        if mib.isdigit():
            gpus.append({"name": name.strip(), "dedicated_bytes": int(mib) * 2 ** 20, "kind": "discrete"})
        else:  # "[N/A]": the GPU shares system memory
            gpus.append({"name": name.strip(), "dedicated_bytes": 0, "kind": "unified"})
    return gpus


def windows_registry() -> List[Dict[str, Any]]:
    import winreg
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    gpus = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return []
    for i in range(64):
        try:
            key = winreg.OpenKey(root, f"{i:04d}")
            name = winreg.QueryValueEx(key, "DriverDesc")[0]
        except OSError:
            continue
        size = 0
        for value in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
            try:
                raw = winreg.QueryValueEx(key, value)[0]
            except OSError:
                continue
            size = int.from_bytes(raw, "little") if isinstance(raw, bytes) else int(raw)
            break
        if re.search(r"virtual|remote|basic display|mirror", name, re.I):
            continue
        gpus.append({"name": name, "dedicated_bytes": size, "kind": kind(name)})
    return gpus


def linux_sysfs() -> List[Dict[str, Any]]:
    gpus = []
    for dev in glob.glob("/sys/class/drm/card[0-9]*/device"):
        try:
            vendor = Path(dev, "vendor").read_text().strip()
        except OSError:
            continue
        try:
            size = int(Path(dev, "mem_info_vram_total").read_text())
        except (OSError, ValueError):
            size = 0
        label = {"0x1002": "AMD GPU", "0x8086": "Intel integrated GPU", "0x10de": "NVIDIA GPU"}.get(vendor)
        if label:
            # A small VRAM carve-out means the AMD GPU is part of the processor.
            k = "integrated" if vendor == "0x8086" or (vendor == "0x1002" and size < 3 * GIB) else "discrete"
            gpus.append({"name": label, "dedicated_bytes": size, "kind": k})
    return gpus


def ram_bytes() -> int:
    if common.env("RAM_BYTES"):
        return int(common.env("RAM_BYTES"))
    sysname = common.system()
    if sysname == "Windows":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
                (n, ctypes.c_uint64) for n in ("total", "avail", "tp", "ap", "tv", "av", "ave")]
        s = Status()
        s.length = ctypes.sizeof(s)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))  # type: ignore[attr-defined]
        return s.total
    if sysname == "Darwin":
        code, out, _ = common.run(["sysctl", "-n", "hw.memsize"])
        return int(out) if code == 0 else 0
    m = re.search(r"MemTotal:\s+(\d+) kB", Path("/proc/meminfo").read_text())
    return int(m.group(1)) * 1024 if m else 0


def gpus() -> List[Dict[str, Any]]:
    found = nvidia()
    if not common.probing():
        return found
    sysname = common.system()
    if sysname == "Darwin" and platform.machine() == "arm64":
        return [{"name": "Apple silicon", "dedicated_bytes": 0, "kind": "unified"}]
    others = windows_registry() if sysname == "Windows" else linux_sysfs() if sysname == "Linux" else []
    have_nvidia = bool(found)
    return found + [g for g in others if not (have_nvidia and "nvidia" in g["name"].lower())]


def budget(cards: List[Dict[str, Any]], ram: int) -> Dict[str, Any]:
    """What a model may use. Integrated memory is part of RAM, so it is never added."""
    rest = max(0, ram - 8 * GIB)
    if any(g["kind"] == "unified" for g in cards):
        return {"unified": True, "vram_bytes": 0, "ram_bytes": rest, "total_bytes": rest}
    vram = sum(max(0, g["dedicated_bytes"] - GIB) for g in cards if g["kind"] == "discrete")
    return {"unified": False, "vram_bytes": vram, "ram_bytes": rest, "total_bytes": vram + rest}


def capabilities() -> Dict[str, Optional[Dict[str, str]]]:
    out: Dict[str, Optional[Dict[str, str]]] = {}
    for name in TOOLS:
        cmd = common.tool(name)
        if not cmd:
            out[name] = None
            continue
        version = ""
        if name != "lms":  # asking lms anything can wake LM Studio
            _, text, err = common.run(cmd + ["--version"], 15)
            version = ((text or err).strip().splitlines() or [""])[0][:100]
        out[name] = {"path": cmd[-1], "version": version}
    return out


def hardware() -> Dict[str, Any]:
    cards, ram = gpus(), ram_bytes()
    disk = shutil.disk_usage(str(common.user_home()))
    return {"os": common.system(), "arch": platform.machine(), "ram_bytes": ram, "gpus": cards,
            "shared_memory_gpu": any(g["kind"] != "discrete" for g in cards),
            "budget": budget(cards, ram), "disk_free_bytes": disk.free}


def command(a, result: common.Result) -> None:
    hw = hardware()
    result.data = {**hw, "capabilities": capabilities()}
    if not hw["gpus"]:
        result.warn("No GPU was found; models will run on the processor alone.")
    elif any(g["kind"] == "integrated" for g in hw["gpus"]) and any(g["kind"] == "discrete" for g in hw["gpus"]):
        result.warn("The integrated GPU borrows system memory and is not counted towards the budget.")
