"""Which models to consider, whether they fit, and getting them."""
from __future__ import annotations

import re
import shutil
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import common, detect, net, tidy

GIB = 2 ** 30
REPO = re.compile(r"^[\w.-]+/[\w.-]+$")
CONTEXT_COST = 3 * GIB  # KV cache and buffers at 64k, roughly; estimate and tune measure it properly
STALE_DAYS = 45


def models_dir() -> Path:
    return common.user_home() / ".lmstudio" / "models"


def downloaded() -> List[Dict[str, Any]]:
    root = models_dir()
    if not root.is_dir():
        return []
    out = []
    for it in tidy.scan_lmstudio(root, []):
        path = Path(it["path"])
        if "mmproj" in path.name.lower():
            continue
        rel = path.relative_to(root).as_posix()
        out.append({"path": str(path), "relative": rel, "repo": "/".join(rel.split("/")[:2]),
                    "bytes": it["bytes"], "complete": it["complete"]})
    return out


def keys() -> Dict[str, str]:
    """lms model key -> text naming its file, as far as `lms ls --json` says."""
    lms = common.tool("lms")
    got = common.run_json(lms + ["ls", "--json"]) if lms else None
    out = {}
    for m in got if isinstance(got, list) else []:
        key = m.get("modelKey") or m.get("key") or m.get("path")
        if key:
            out[str(key)] = " ".join(str(m.get(f, "")) for f in ("path", "indexedModelIdentifier", "selectedVariant"))
    return out


def find(key: str) -> Dict[str, Any]:
    """The downloaded file behind a key, a repo name or a path."""
    known, files = keys(), downloaded()
    named = known.get(key, "").replace("\\", "/").lower()
    wanted = key.lower().replace("\\", "/")
    for f in files:
        rel = f["relative"].lower()
        if rel in named or wanted in (rel, f["path"].lower().replace("\\", "/")) or f["repo"].lower() == wanted:
            return {**f, "key": key}
    for f in files:
        if named and f["repo"].lower() in named:
            return {**f, "key": key}
    return {"key": key}


def shortlist() -> Dict[str, Any]:
    data = common.read_json(common.skill_dir() / "references" / "shortlist.json") or \
        common.read_json(common.state_home() / "runtime" / "shortlist.json") or {"date": "", "models": []}
    advice = common.read_json(common.state_home() / "advice.json")
    if advice:
        have = {(m["repo"], m.get("file", "")) for m in data["models"]}
        data["models"] += [{**m, "from": "advice"} for m in advice.get("models", [])
                           if (m["repo"], m.get("file", "")) not in have]
        data["advice_date"] = advice.get("date", "")
    return data


def fit(bytes_: int, budget: Dict[str, Any]) -> str:
    need = bytes_ + CONTEXT_COST
    if need <= budget["vram_bytes"]:
        return "gpu"
    return "gpu+ram" if need <= budget["total_bytes"] else "too big"


def wanted_files(tree: List[Dict[str, Any]], quant: str) -> List[Dict[str, Any]]:
    """The weight files for one quantisation: every part, without draft or vision extras."""
    pattern = re.compile(r"(?<![A-Za-z0-9])" + re.escape(quant) + r"(?![A-Za-z0-9]|_[A-Za-z])", re.I)
    out = []
    for f in tree:
        path = f.get("path", "")
        name = path.rsplit("/", 1)[-1].lower()
        if not name.endswith(".gguf") or re.search(r"(^|[-_])(mmproj|mtp|dflash)([-_.]|$)", name) \
                or path.lower().startswith("mtp/"):
            continue
        if pattern.search(path):
            out.append(f)
    stems = {re.sub(r"-\d{5}-of-\d{5}", "", f["path"]) for f in out}
    if len(stems) > 1:
        raise common.Problem(f"'{quant}' matches several files: {', '.join(sorted(stems))}. Be more exact.")
    return out


def tree(repo: str) -> List[Dict[str, Any]]:
    if not REPO.match(repo) or ".." in repo:
        raise common.Problem(f"not a Hugging Face repository name: {repo!r}")
    got = net.get_json(f"{net.hf()}/api/models/{repo}/tree/main?recursive=true")
    if not isinstance(got, list):
        raise common.Problem(f"unexpected answer about {repo}")
    return got


def get(spec: str, abliterated: bool, apply: bool, result: common.Result) -> None:
    repo, _, quant = spec.partition(":")
    if not quant:
        raise common.Problem("say which quantisation, as REPO:QUANT, for example owner/name-GGUF:Q4_K_M")
    files = wanted_files(tree(repo), quant)
    if not files:
        raise common.Problem(f"{repo} has no GGUF file matching {quant}")
    folder = models_dir().joinpath(*repo.split("/"))
    todo, total = [], 0
    for f in sorted(files, key=lambda f: f["path"]):
        name = f["path"].rsplit("/", 1)[-1]
        if name in ("", ".", "..") or "\\" in name:
            raise common.Problem(f"unsafe file name in {repo}: {name!r}")
        dest = folder / name
        size = int((f.get("lfs") or {}).get("size") or f.get("size") or 0)
        if not (dest.exists() and dest.stat().st_size == size):
            url = f"{net.hf()}/{repo}/resolve/main/{urllib.parse.quote(f['path'])}"
            todo.append((url, dest, size, (f.get("lfs") or {}).get("oid")))
            total += size
            result.action(f"download {name}", path=str(dest), bytes_=size)
    probe = folder
    while not probe.exists():
        probe = probe.parent
    free = shutil.disk_usage(str(probe)).free
    result.data = {"repo": repo, "folder": str(folder), "bytes": total, "disk_free_bytes": free,
                   "abliterated": abliterated, "applied": apply}
    if total + 5 * GIB > free:
        raise common.Problem(f"not enough disk space: {common.gib(total)} GiB needed, {common.gib(free)} free")
    if apply:
        for url, dest, size, digest in todo:
            net.download(url, dest, size, digest)
        state = common.state()
        state.setdefault("downloads", {})[repo] = {"abliterated": abliterated}
        common.save_state(state)


def estimate(key: str, context: int, gpu: Optional[str] = None) -> Dict[str, Any]:
    lms = common.need("lms", "Install LM Studio first.")
    cmd = lms + ["load", "--estimate-only", key, "--context-length", str(context)]
    if gpu:
        cmd += ["--gpu", gpu]
    code, out, err = common.run(cmd, 120)
    text = common.plain(out + err)
    sizes = {}
    for label, name in (("GPU", "gpu_bytes"), ("Total", "total_bytes")):
        m = re.search(rf"Estimated {label} Memory:\s*([\d.]+)\s*(GB|GiB|MB|MiB)", text)
        if m:
            sizes[name] = int(float(m.group(1)) * (GIB if m.group(2)[0] == "G" else 2 ** 20))
    return {"ok": code == 0, **sizes, "output": text.strip()[-600:]}


def command(a, result: common.Result) -> None:
    if a.verb == "get":
        get(a.spec, a.abliterated, a.apply, result)
    elif a.verb == "estimate":
        result.data = estimate(a.key, a.context)
        result.ok = result.data["ok"]
    else:
        data, budget = shortlist(), detect.hardware()["budget"]
        for m in data["models"]:
            m["fit"] = fit(int(m.get("resident_bytes") or m.get("bytes") or 0), budget)
        result.data = {**data, "budget": budget, "downloaded": downloaded(), "lms_keys": sorted(keys())}
        result.warn(f"The shortlist is dated {data.get('date') or 'unknown'}. Run `advice` to recheck it.")
