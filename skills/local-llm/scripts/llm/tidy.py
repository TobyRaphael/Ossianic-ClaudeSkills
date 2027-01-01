"""Find model files left by this and earlier setups, say who may use them, and delete on request."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import common

PARTIAL = (".part", ".partial", ".incomplete", ".downloading", ".crdownload")
SPLIT = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", re.I)
SKIP = ("appdata", "node_modules", ".git", "library", "$recycle.bin", "windows", "program files")
CONFIG_SUFFIXES = (".bat", ".cmd", ".ps1", ".sh", ".json", ".jsonc", ".yaml", ".yml", ".toml")
DEPTH = 4


def roots() -> Dict[str, List[Path]]:
    home, e = common.user_home(), os.environ
    probe = common.probing()
    ollama = [Path(e["OLLAMA_MODELS"])] if probe and e.get("OLLAMA_MODELS") else [home / ".ollama" / "models"]
    hf = [Path(e["HF_HOME"])] if probe and e.get("HF_HOME") else [home / ".cache" / "huggingface"]
    llama = [home / ".cache" / "llama.cpp", home / "Library" / "Caches" / "llama.cpp",
             home / "AppData" / "Local" / "llama.cpp"]
    if probe and e.get("LLAMA_CACHE"):
        llama.append(Path(e["LLAMA_CACHE"]))
    return {"lmstudio": [home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models"],
            "ollama": ollama, "huggingface": [p / "hub" for p in hf], "llamacpp": llama}


def is_link(p: str) -> bool:
    """Symlinks and junctions. OneDrive placeholders are reparse points too, and are not links."""
    try:
        s = os.lstat(p)
    except OSError:
        return False
    if stat.S_ISLNK(s.st_mode):
        return True
    return getattr(s, "st_reparse_tag", 0) in (0xA0000003, 0xA000000C)


def walk(root: Path, depth: int = 99, skip: Tuple[str, ...] = (), links: Optional[List[str]] = None,
         skip_names: Tuple[str, ...] = ()):
    """Files under root, never following links. Link paths are collected in `links`.

    Skipping by name is only for the sweep of the home folder: inside a model store every folder
    counts (Ollama keeps its manifests in one called `library`)."""
    stack = [(str(root), 0)]
    while stack:
        base, level = stack.pop()
        try:
            entries = list(os.scandir(base))
        except OSError:
            continue
        for e in entries:
            if is_link(e.path):
                if links is not None:
                    links.append(e.path)
            elif e.is_dir(follow_symlinks=False):
                if level < depth and e.name.lower() not in skip_names and os.path.normcase(e.path) not in skip:
                    stack.append((e.path, level + 1))
            else:
                yield Path(e.path)


def size(p: Path) -> int:
    try:
        return os.lstat(str(p)).st_size
    except OSError:
        return 0


def item(store: str, name: str, path: Path, parts: List[Path], bytes_: int, complete: bool = True,
         **extra: Any) -> Dict[str, Any]:
    stamp = 0.0
    for p in parts or [path]:
        try:
            stamp = max(stamp, os.lstat(str(p)).st_mtime)
        except OSError:
            pass
    ident = hashlib.sha256(f"{store}|{path}|{bytes_}|{stamp}".encode("utf-8", "surrogateescape")).hexdigest()[:10]
    return {"id": ident, "store": store, "name": name, "path": str(path), "bytes": bytes_, "complete": complete,
            "parts": [str(p) for p in parts], "used_by": [], "usage": "no-user-found", **extra}


def gguf_items(store: str, files: List[Path]) -> List[Dict[str, Any]]:
    """One item per model: the parts of a split file count as one."""
    groups: Dict[Tuple[str, str], List[Path]] = {}
    totals: Dict[Tuple[str, str], int] = {}
    for f in files:
        m = SPLIT.match(f.name)
        key = (str(f.parent), m.group(1) + ".gguf" if m else f.name)
        groups.setdefault(key, []).append(f)
        if m:
            totals[key] = int(m.group(3))
    out = []
    for (folder, name), parts in sorted(groups.items()):
        parts.sort()
        partial = any(p.name.lower().endswith(PARTIAL) for p in parts)
        out.append(item(store, name, parts[0], parts, sum(map(size, parts)),
                        not partial and len(parts) >= totals.get((folder, name), 1)))
    return out


def model_file(p: Path) -> bool:
    n = p.name.lower()
    for suffix in PARTIAL:
        if n.endswith(suffix):
            n = n[:-len(suffix)]
            break
    return n.endswith(".gguf")


def scan_lmstudio(root: Path, links: List[str]) -> List[Dict[str, Any]]:
    files = list(walk(root, links=links))
    ggufs = [f for f in files if model_file(f)]
    out = gguf_items("lmstudio", ggufs)
    gguf_dirs = {f.parent for f in ggufs}
    weights: Dict[Path, List[Path]] = {}
    for f in files:  # MLX and other folder-shaped models
        if ".safetensors" in f.name and f.parent not in gguf_dirs:
            weights.setdefault(f.parent, [])
    for folder, _ in sorted(weights.items()):
        parts = [f for f in files if f.parent == folder]
        out.append(item("lmstudio", folder.name, folder, parts, sum(map(size, parts)),
                        not any(p.name.lower().endswith(PARTIAL) for p in parts), folder=True))
    return out


def scan_ollama(root: Path) -> List[Dict[str, Any]]:
    blobs = root / "blobs"
    used: set = set()
    out = []
    unreadable = []
    for m in sorted(walk(root / "manifests")):
        data = common.read_json(m)
        if not isinstance(data, dict):
            unreadable.append(m)
            continue
        layers = list(data.get("layers") or []) + [data.get("config") or {}]
        parts = [blobs / layer["digest"].replace(":", "-") for layer in layers if layer.get("digest")]
        used.update(parts)
        bits = m.relative_to(root / "manifests").parts[1:]  # drop the registry host
        if bits[:1] == ("library",):
            bits = bits[1:]
        name = "/".join(bits[:-1]) + ":" + bits[-1] if len(bits) > 1 else m.name
        model = next((blobs / layer["digest"].replace(":", "-") for layer in data.get("layers") or []
                      if str(layer.get("mediaType", "")).endswith("model")), None)
        out.append(item("ollama", name, m, [], sum(map(size, parts)), all(p.exists() for p in parts),
                        blobs=[str(model)] if model else []))
    for b in sorted(walk(blobs)):
        if b not in used:
            orphan = item("ollama-orphan", b.name[:19], b, [b], size(b), "partial" not in b.name)
            if unreadable:  # it may belong to a manifest that could not be read
                orphan["used_by"] = [f"possibly {unreadable[0]}, which could not be read"]
            out.append(orphan)
    return out


def scan_hf(root: Path) -> List[Dict[str, Any]]:
    out = []
    for repo in sorted(root.glob("models--*")):
        if not repo.is_dir() or is_link(str(repo)):
            continue
        files = list(walk(repo))  # snapshots are links into blobs, so nothing is counted twice
        links: List[str] = []
        list(walk(repo, links=links))
        names = [os.path.basename(p).lower() for p in links] + [f.name.lower() for f in files]
        what = "gguf" if any(n.endswith(".gguf") for n in names) else \
            "safetensors" if any(".safetensors" in n for n in names) else "other"
        out.append(item("huggingface", repo.name[len("models--"):].replace("--", "/"), repo, [],
                        sum(map(size, files)), not any(f.name.endswith(".incomplete") for f in files),
                        folder=True, contents=what))
    return out


def scan(also: List[str], links: List[str], result: common.Result) -> List[Dict[str, Any]]:
    stores = roots()
    items: List[Dict[str, Any]] = []
    for root in stores["lmstudio"]:
        if root.is_dir():
            items += scan_lmstudio(root, links)
    for root in stores["ollama"]:
        if root.is_dir():
            items += scan_ollama(root)
    for root in stores["huggingface"]:
        if root.is_dir():
            items += scan_hf(root)
    for root in stores["llamacpp"]:
        if root.is_dir():
            items += gguf_items("llamacpp", [f for f in walk(root, links=links) if model_file(f)])
    skip = tuple(os.path.normcase(str(p)) for ps in stores.values() for p in ps)
    stray: Dict[str, Path] = {}
    home = common.user_home()
    for root, depth in [(home, DEPTH)] + [(Path(d).expanduser().resolve(), 99) for d in also]:
        if not root.is_dir():
            result.warn(f"{root} is not a folder")
            continue
        for f in walk(root, depth, skip, links, SKIP if root == home else ()):
            if model_file(f):
                stray[os.path.normcase(str(f))] = f
    return items + gguf_items("stray", list(stray.values()))


# -- who uses what ----------------------------------------------------------------
def needles(it: Dict[str, Any]) -> List[str]:
    """Strings that, found in a command line or config file, point at this item."""
    if it["store"] == "ollama":
        return [it["name"]] + [os.path.basename(b) for b in it.get("blobs", [])]
    if it["store"] == "huggingface":
        return [it["name"], os.path.basename(it["path"])]
    if it["store"] == "ollama-orphan":
        return [os.path.basename(it["path"])]
    return [it["path"], it["name"]] + [os.path.basename(p) for p in it["parts"]]


def mentions(text: str, needle: str) -> bool:
    text, needle = text.replace("\\\\", "\\").replace("\\", "/").lower(), needle.replace("\\", "/").lower()
    return bool(re.search(r"(?<![\w.-])" + re.escape(needle) + r"(?![\w-]|\.\w)", text))


def strings(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    return [s for v in value for s in strings(v)] if isinstance(value, list) else []


def loaded() -> List[Tuple[str, str]]:
    """(source, text) for models that LM Studio or Ollama report as loaded."""
    procs = common.processes()
    out = []
    lms = common.tool("lms")
    if lms and any(re.search(r"lm.?studio|llmster", p["name"], re.I) for p in procs):
        for s in strings(common.run_json(lms + ["ps", "--json"]) or []):
            out.append(("loaded in LM Studio", s))
    ollama = common.tool("ollama")
    if ollama and any(p["name"].lower().startswith("ollama") for p in procs):
        code, text, _ = common.run(ollama + ["ps"])
        for line in text.splitlines()[1:] if code == 0 else []:
            if line.split():
                out.append(("loaded in Ollama", line.split()[0]))
    return out + [(f"process {p['pid']} ({p['name']})", p["cmdline"]) for p in procs]


def config_files(items: List[Dict[str, Any]]) -> List[Path]:
    home = common.user_home()
    found = set()
    for folder in (home / ".config" / "opencode", home / ".continue", home / ".lmstudio"):
        if folder.is_dir():
            found.update(f for f in walk(folder, 1) if f.suffix.lower() in CONFIG_SUFFIXES)
    for it in items:
        if it["store"] in ("stray", "llamacpp"):
            folder = Path(it["path"]).parent
            found.update(f for f in walk(folder, 0) if f.suffix.lower() in CONFIG_SUFFIXES)
    return sorted(f for f in found if size(f) < 2 * 1024 * 1024)


def find_users(items: List[Dict[str, Any]], links: List[str]) -> None:
    running = loaded()
    configs = []
    for f in config_files(items):
        try:
            configs.append((f, f.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            pass
    targets = []
    for link in links:
        try:
            targets.append((link, os.path.normcase(os.path.realpath(link))))
        except OSError:
            pass
    for it in items:
        wanted = needles(it)
        for source, text in running:
            if any(mentions(text, n) for n in wanted):
                it["used_by"].append(source)
                it["usage"] = "in-use"
        for f, text in configs:
            # A file's own name in its own folder's metadata is not a user of it.
            if any(mentions(text, n) for n in wanted):
                it["used_by"].append(f"named in {f}")
        mine = os.path.normcase(os.path.realpath(it["path"]))
        for link, target in targets:
            if target == mine or (it.get("folder") and target.startswith(mine + os.sep)
                                  and not os.path.normcase(link).startswith(mine + os.sep)):
                it["used_by"].append(f"linked from {link}")
        for p in it["parts"]:
            try:
                if os.stat(p).st_nlink > 1:
                    it["used_by"].append("has another hard link, so deleting may free no space")
                    break
            except OSError:
                pass
        it["used_by"] = list(dict.fromkeys(it["used_by"]))[:10]
        if it["used_by"] and it["usage"] != "in-use":
            it["usage"] = "referenced"


def inventory(also: List[str], result: common.Result) -> List[Dict[str, Any]]:
    links: List[str] = []
    items = scan(also, links, result)
    find_users(items, links)
    return sorted(items, key=lambda i: -i["bytes"])


# -- deleting ------------------------------------------------------------------------
def remove(it: Dict[str, Any]) -> None:
    if it["store"] == "ollama":
        ollama = common.need("ollama", "Its models are deleted through it; reinstall it or delete the folder yourself.")
        code, out, err = common.run(ollama + ["rm", it["name"]], 120)
        if code != 0:
            raise common.Problem(f"ollama rm {it['name']} failed: {(err or out).strip()}")
        return
    if it["store"] == "huggingface":
        shutil.rmtree(it["path"])
        return
    for p in it["parts"]:
        os.unlink(p)
    stops = {os.path.normcase(str(p)) for ps in roots().values() for p in ps}
    folder = Path(it["path"] if it.get("folder") else os.path.dirname(it["path"]))
    inside = any(os.path.normcase(str(folder)).startswith(s + os.sep) for s in stops)
    while inside and os.path.normcase(str(folder)) not in stops:
        try:
            folder.rmdir()  # only when empty
        except OSError:
            break
        folder = folder.parent


def command(a, result: common.Result) -> None:
    items = inventory(a.also, result)
    if a.verb == "scan":
        result.data = {"items": items, "total_bytes": sum(i["bytes"] for i in items),
                       "roots": {k: [str(p) for p in v if p.is_dir()] for k, v in roots().items()}}
        return
    by_id = {i["id"]: i for i in items}
    unknown = [i for i in a.ids if i not in by_id]
    if unknown:
        raise common.Problem(f"no item with id {', '.join(unknown)}. Ids change when files do; scan again.")
    chosen = [by_id[i] for i in dict.fromkeys(a.ids)]
    busy = [i for i in chosen if i["usage"] == "in-use"]
    if busy and not a.even_if_in_use:
        raise common.Problem("in use, so nothing was deleted: " + "; ".join(
            f"{i['name']} ({', '.join(i['used_by'][:3])})" for i in busy) + ". --even-if-in-use overrides.")
    for it in chosen:
        result.action(f"delete {it['store']} model {it['name']} permanently", path=it["path"], bytes_=it["bytes"])
        if it["used_by"]:
            result.warn(f"{it['name']} may be used: {', '.join(it['used_by'][:3])}")
    result.data = {"applied": a.apply, "deleted": []}
    if not a.apply:
        return
    for it in chosen:
        try:
            remove(it)
            result.data["deleted"].append(it["id"])
        except (OSError, common.Problem) as e:
            result.fail(f"{it['name']}: {e}")
