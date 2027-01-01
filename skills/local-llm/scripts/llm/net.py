"""Downloads from Hugging Face and GitHub, with resume and checksums."""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from . import common

AGENT = "local-llm-skill/1"


def hf() -> str:
    return common.env("HF_URL") or "https://huggingface.co"


def github() -> str:
    return common.env("GITHUB_URL") or "https://api.github.com"


def get_json(url: str, timeout: float = 30) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except (urllib.error.URLError, ValueError) as e:
        raise common.Problem(f"could not read {url}: {e}")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(url: str, dest: Path, size: int, digest: Optional[str]) -> None:
    """Fetch into dest.part, resuming, and rename only once size and checksum agree."""
    if dest.exists():
        if dest.stat().st_size == size:
            return
        raise common.Problem(f"{dest} exists with a different size; move it aside first")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if have < size:
        headers = {"User-Agent": AGENT}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                mode = "ab" if have and r.status == 206 else "wb"
                with part.open(mode) as f:
                    for block in iter(lambda: r.read(1 << 20), b""):
                        f.write(block)
        except urllib.error.URLError as e:
            raise common.Problem(f"download of {url} stopped: {e}. Run the command again to resume.")
    if part.stat().st_size != size:
        raise common.Problem(f"{part} is {part.stat().st_size} bytes, expected {size}. Run again to resume.")
    if digest and sha256(part) != digest:
        part.unlink()
        raise common.Problem(f"checksum of {dest.name} did not match; the partial file was removed")
    part.replace(dest)
