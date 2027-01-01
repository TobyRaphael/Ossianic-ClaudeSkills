"""Install or verify LM Studio, OpenCode, llama.cpp and SearXNG. Nothing happens without --apply."""
from __future__ import annotations

import os
import re
import secrets
import shutil
import tarfile
import zipfile
from pathlib import Path
from typing import List, Optional

from . import common, detect, net

SEARXNG_PORT = 8888


def app_path() -> Optional[Path]:
    if not common.probing():
        return None
    if common.system() == "Windows":
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        candidates = [local / "Programs" / "LM Studio" / "LM Studio.exe",
                      Path(os.environ.get("ProgramFiles", "")) / "LM Studio" / "LM Studio.exe"]
    else:
        candidates = [Path("/Applications/LM Studio.app")]
    return next((c for c in candidates if c.exists()), None)


def elevated(cmd: List[str]) -> List[str]:
    """Run cmd in a visible administrator window. Asked for by a background process, the Windows
    permission prompt can otherwise stay hidden and count as refused."""
    def quote(text: str) -> str:
        return "'" + text.replace("'", "''") + "'"

    args = ",".join(quote(f'"{c}"' if " " in c else c) for c in cmd[1:])
    return ["powershell", "-NoProfile", "-Command",
            f"$p = Start-Process -FilePath {quote(cmd[0])} -ArgumentList {args} -Verb RunAs -Wait -PassThru "
            "-ErrorAction Stop; exit $p.ExitCode"]


def perform(result: common.Result, what: str, cmd: List[str], apply: bool, timeout: float = 1800,
            admin: bool = False) -> bool:
    result.action(what + (" (a Windows permission prompt will appear)" if admin else ""), command=cmd)
    if not apply:
        return False
    code, out, err = common.run(elevated(cmd) if admin else cmd, timeout)
    if code != 0:
        raise common.Problem(f"{what} failed: {(err or out).strip()[-600:]}")
    return True


def package(result: common.Result, what: str, winget: str, brew: List[str], apply: bool, manual: str,
            admin: bool = False) -> None:
    """Install through the platform's package manager, after checking it knows the package."""
    if common.system() == "Windows":
        tool = common.need("winget", manual)
        if common.run(tool + ["show", "--id", winget, "-e", "--accept-source-agreements"], 120)[0] != 0:
            raise common.Problem(f"winget does not offer {winget}. {manual}")
        perform(result, what, tool + ["install", "--id", winget, "-e", "--accept-source-agreements",
                                      "--accept-package-agreements"], apply, admin=admin)
    elif common.system() == "Darwin":
        tool = common.need("brew", manual)
        if common.run(tool + ["info"] + brew, 120)[0] != 0:
            raise common.Problem(f"brew does not offer {' '.join(brew)}. {manual}")
        perform(result, what, tool + ["install"] + brew, apply)
    else:
        raise common.Problem(manual)


def lmstudio(apply: bool, result: common.Result) -> None:
    lms, app = common.tool("lms"), app_path()
    if lms or app:
        result.data = {"installed": True, "app": str(app) if app else None, "lms": lms[-1] if lms else None}
        if lms:
            result.data["runtimes"] = common.plain(common.run(lms + ["runtime", "ls"], 120)[1])
        else:
            result.warn("LM Studio is installed but `lms` is missing. Open LM Studio once, then run this again.")
        return
    result.data = {"installed": False}
    package(result, "install LM Studio (desktop app with lms)", "ElementLabs.LMStudio", ["--cask", "lm-studio"],
            apply, "Download it from https://lmstudio.ai/download and run it once.")
    if apply:
        result.data = {"installed": True}
        result.warn("Open LM Studio once so that it sets up `lms`, then run `install lmstudio` again to verify.")


def opencode(apply: bool, result: common.Result) -> None:
    have = common.tool("opencode")
    if have:
        version = common.run(have + ["--version"], 30)[1].strip()
        result.data = {"installed": True, "path": have[-1], "version": version}
        if re.match(r"v?1\.", version):
            result.warn("This is OpenCode 1, whose configuration differs. Upgrade with: npm install -g @opencode/cli")
        return
    result.data = {"installed": False}
    npm = common.tool("npm")
    if not npm:
        package(result, "install Node.js, which OpenCode is installed with", "OpenJS.NodeJS.LTS", ["node"], apply,
                "Install Node.js from https://nodejs.org and run this again.", admin=True)
        npm = common.tool("npm")
        if apply and not npm:
            raise common.Problem("Node.js is installed but npm is not visible yet. Open a new terminal and run again.")
    perform(result, "install OpenCode", (npm or ["npm"]) + ["install", "-g", "@opencode/cli"], apply)
    if apply:
        result.data = {"installed": True}


def wanted_assets(system: str, arch: str, gpu_names: str) -> List[str]:
    """Regexes for the release files to fetch."""
    arm = arch.lower() in ("arm64", "aarch64")
    cpu = "arm64" if arm else "x64"
    if system == "Darwin":
        return [rf"^llama-b\d+-bin-macos-{cpu}\.(zip|tar\.gz)$"]
    nvidia = "nvidia" in gpu_names.lower()
    if system == "Windows":
        if nvidia:
            return [rf"^llama-b\d+-bin-win-cuda-13[\d.]*-{cpu}\.zip$",
                    rf"^cudart-llama-bin-win-cuda-13[\d.]*-{cpu}\.zip$"]
        return [rf"^llama-b\d+-bin-win-{'vulkan' if gpu_names else 'cpu'}-{cpu}\.zip$"]
    if nvidia:
        return [rf"^llama-b\d+-bin-ubuntu-cuda-13[\d.]*-{cpu}\.tar\.gz$",
                rf"^cudart-llama-b\d+-bin-ubuntu-cuda-13[\d.]*-{cpu}\.tar\.gz$"]
    return [rf"^llama-b\d+-bin-ubuntu-{'vulkan-' if gpu_names else ''}{cpu}\.tar\.gz$"]


def extract(archive: Path, into: Path) -> None:
    """Unpack, refusing anything that would land outside the folder."""
    root = os.path.realpath(into)

    def check(name: str) -> None:
        target = os.path.realpath(os.path.join(root, name))
        if target != root and not target.startswith(root + os.sep):
            raise common.Problem(f"{archive.name} tries to write outside its folder: {name}")

    into.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for n in z.namelist():
                check(n)
            z.extractall(into)
    else:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                check(m.name)
                if m.issym() or m.islnk():
                    base = os.path.dirname(m.name) if m.issym() else ""
                    check(os.path.join(base, m.linkname))
                elif not (m.isfile() or m.isdir()):
                    raise common.Problem(f"{archive.name} holds a special file: {m.name}")
                t.extract(m, into)


def llamacpp(apply: bool, result: common.Result) -> None:
    hw = detect.hardware()
    names = " ".join(g["name"] for g in hw["gpus"])
    patterns = wanted_assets(hw["os"], hw["arch"], names)
    releases = net.get_json(f"{net.github()}/repos/ggml-org/llama.cpp/releases?per_page=10")
    chosen, tag = [], ""
    for rel in releases:
        found = [next((a for a in rel.get("assets", []) if re.match(p, a["name"])), None) for p in patterns]
        if rel.get("tag_name", "").startswith("b") and all(found):
            chosen, tag = found, rel["tag_name"]
            break
    if not chosen or not re.fullmatch(r"b\d+", tag):
        raise common.Problem("no recent llama.cpp release has a build for this machine")
    folder = common.state_home() / "llama.cpp" / tag
    result.data = {"tag": tag, "folder": str(folder), "installed": folder.is_dir()}
    if folder.is_dir():
        return
    for a in chosen:
        result.action(f"download {a['name']}", path=str(folder), bytes_=a["size"])
    if not apply:
        return
    part = folder.with_name(tag + ".new")
    shutil.rmtree(part, ignore_errors=True)
    for a in chosen:
        digest = str(a.get("digest") or "")
        if not digest.startswith("sha256:"):
            raise common.Problem(f"{a['name']} has no published checksum, so it was not installed")
        dest = common.state_home() / "downloads" / a["name"]
        net.download(a["browser_download_url"], dest, a["size"], digest[7:])
        extract(dest, part)
        dest.unlink()
    part.rename(folder)
    result.data["installed"] = True


def searxng(apply: bool, result: common.Result) -> None:
    docker = common.tool("docker")
    if not docker:
        result.data = {"installed": False}
        package(result, "install Docker Desktop", "Docker.DockerDesktop", ["--cask", "docker"], apply,
                "Install Docker from https://docs.docker.com/get-docker/ and run this again.", admin=True)
        result.warn("Start Docker once, then run `install searxng` again.")
        return
    folder = common.state_home() / "searxng"
    settings = folder / "settings.yml"
    url = f"http://127.0.0.1:{SEARXNG_PORT}"
    result.data = {"url": url}
    if common.run(docker + ["inspect", "local-llm-searxng"], 60)[0] == 0:
        perform(result, "start the SearXNG container", docker + ["start", "local-llm-searxng"], apply)
    else:
        perform(result, "run SearXNG in Docker, reachable from this machine only", docker + [
            "run", "-d", "--name", "local-llm-searxng", "-p", f"127.0.0.1:{SEARXNG_PORT}:8080",
            "-v", f"{folder}:/etc/searxng", "searxng/searxng"], False)
        if apply:
            if not settings.exists():
                common.write_text(settings, "use_default_settings: true\nserver:\n"
                                            f"  secret_key: \"{secrets.token_hex(32)}\"\n"
                                            "  limiter: false\nsearch:\n  formats:\n    - html\n    - json\n")
            code, out, err = common.run(docker + ["run", "-d", "--name", "local-llm-searxng", "-p",
                                                  f"127.0.0.1:{SEARXNG_PORT}:8080", "-v",
                                                  f"{folder}:/etc/searxng", "searxng/searxng"], 1800)
            if code != 0:
                raise common.Problem(f"docker run failed: {(err or out).strip()[-600:]}")
    if apply:
        state = common.state()
        state["search"] = {"searxng": url}
        common.save_state(state)


def command(a, result: common.Result) -> None:
    {"lmstudio": lmstudio, "opencode": opencode, "llamacpp": llamacpp, "searxng": searxng}[a.what](a.apply, result)
    result.data["applied"] = a.apply
