"""Try the settings that could work, measure them, and keep the best."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from . import common, detect, models, server

CONTEXTS = (65536, 32768)
MIN_SPEED = 8.0  # generated tokens per second below which the model feels stuck
LLAMA_GAIN = 1.2
Q8_CACHE = ["--cache-type-k", "q8_0", "--cache-type-v", "q8_0"]
LLAMA_VARIANTS = (["--moe-cache-fit"], ["--n-cpu-moe", "999"], ["--moe-cache-fit"] + Q8_CACHE)
PROMPT = ("Write a Python function that merges overlapping intervals, with a docstring, "
          "then explain its complexity in two sentences.")
TOOL = {"type": "function", "function": {
    "name": "get_weather", "description": "Current weather for a city.",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}


def post(port: int, payload: Dict[str, Any], timeout: float = 600):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions",
                                 data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def measure(port: int, model: str, max_tokens: int = 256) -> Dict[str, float]:
    start = time.perf_counter()
    first: Optional[float] = None
    chunks, usage = 0, 0
    with post(port, {"model": model, "messages": [{"role": "user", "content": PROMPT}], "max_tokens": max_tokens,
                     "stream": True, "stream_options": {"include_usage": True}}) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line.endswith("[DONE]"):
                continue
            event = json.loads(line[5:])
            usage = (event.get("usage") or {}).get("completion_tokens", usage)
            delta = (event.get("choices") or [{}])[0].get("delta") or {}
            if delta.get("content") or delta.get("reasoning_content") or delta.get("reasoning"):
                chunks += 1
                first = first or time.perf_counter()
    end = time.perf_counter()
    if first is None:
        raise common.Problem("the model produced no text")
    tokens = usage or chunks
    return {"first_token_s": round(first - start, 2),
            "tokens_per_s": round(max(tokens - 1, 1) / max(end - first, 1e-6), 1)}


def tool_call_works(port: int, model: str) -> bool:
    with post(port, {"model": model, "tools": [TOOL], "max_tokens": 1024,
                     "messages": [{"role": "user", "content": "What is the weather in Leeds? Use the tool."}]}) as r:
        data = json.load(r)
    try:
        call = data["choices"][0]["message"]["tool_calls"][0]["function"]
        return call["name"] == "get_weather" and bool(json.loads(call["arguments"]).get("city"))
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return False


def trial(port: int, model: str, repeats: int = 1) -> Dict[str, Any]:
    try:
        measure(port, model, 32)  # warm-up
        runs = [measure(port, model) for _ in range(repeats)]
        return {"ok": True, **runs[-1], "runs": [r["tokens_per_s"] for r in runs],
                "tool_call": tool_call_works(port, model)}
    except (urllib.error.URLError, OSError, ValueError, common.Problem) as e:
        return {"ok": False, "error": str(e)[:300]}


def passing(trials: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [t for t in trials if t.get("ok") and t.get("tool_call")]


def best(trials: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The longest usable context that is fast enough; failing that, the fastest."""
    good = passing(trials)
    fast = [t for t in good if t["tokens_per_s"] >= MIN_SPEED]
    if fast:
        return max(fast, key=lambda t: (t["context"], t["tokens_per_s"]))
    return max(good, key=lambda t: t["tokens_per_s"], default=None)


def choose(trials: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """LM Studio, unless llama.cpp's own options beat it clearly at the same context."""
    lms = best([t for t in trials if t["backend"] == "lmstudio"])
    llama = best([t for t in trials if t["backend"] == "llamacpp"])
    if not llama or not lms:
        return llama or lms
    rival = best([t for t in trials if t["backend"] == "lmstudio" and t["context"] == llama["context"]])
    if llama["context"] > lms["context"] and llama["tokens_per_s"] >= MIN_SPEED:
        return llama
    if rival and llama["tokens_per_s"] >= rival["tokens_per_s"] * LLAMA_GAIN and llama["context"] >= lms["context"]:
        return llama
    return lms


def llama_supports_cache() -> bool:
    exe = common.tool("llama-server")
    if not exe:
        return False
    _, out, err = common.run(exe + ["--help"], 30)
    return "--moe-cache-mib" in out + err


def command(a, result: common.Result) -> None:
    lms = common.need("lms", "Install LM Studio and open it once.")
    state = common.state()
    model = models.find(a.key)
    port = state.get("port", server.PORT)
    limit = detect.hardware()["budget"]["total_bytes"]
    server.llama_stop(state)
    trials: List[Dict[str, Any]] = []
    server.lms_serve(lms, port)
    for context in CONTEXTS:
        for gpu in (None, "max"):
            t: Dict[str, Any] = {"backend": "lmstudio", "context": context, "gpu": gpu, "flags": []}
            est = models.estimate(a.key, context, gpu)
            if est.get("total_bytes", 0) > limit:
                trials.append({**t, "ok": False, "error": "estimated not to fit"})
                continue
            try:
                server.lms_load(lms, a.key, context, gpu)
            except common.Problem as e:
                trials.append({**t, "ok": False, "error": str(e)[:300]})
                continue
            trials.append({**t, **trial(port, a.key)})
    if model.get("path") and llama_supports_cache():
        common.run(lms + ["unload", "--all"], 120)
        common.run(lms + ["server", "stop"], 60)
        for context in CONTEXTS:
            for flags in LLAMA_VARIANTS:
                t = {"backend": "llamacpp", "context": context, "gpu": None, "flags": list(flags)}
                try:
                    pid = server.llama_start(model["path"], a.key, port, context, list(flags))
                except common.Problem as e:
                    trials.append({**t, "ok": False, "error": str(e)[:300]})
                    continue
                try:
                    trials.append({**t, **trial(port, a.key, repeats=3)})
                finally:
                    server.kill(pid)
                    for _ in range(40):
                        if not server.healthy(port, 1):
                            break
                        time.sleep(0.5)
    else:
        result.warn("llama.cpp's expert cache was not compared: no llama-server build with it is installed.")
    winner = choose(trials)
    result.data = {"trials": trials, "chosen": winner}
    if not winner:
        raise common.Problem("no configuration both ran and made a correct tool call. Try another model.")
    if winner["tokens_per_s"] < MIN_SPEED:
        result.warn(f"Only {winner['tokens_per_s']} tokens per second. A smaller model would be much pleasanter.")
    if winner["context"] < CONTEXTS[0]:
        result.warn(f"The context is {winner['context']}, below the {CONTEXTS[0]} aimed for.")
    version = common.lms_version(lms)
    info = (state.get("downloads") or {}).get(model.get("repo", ""), {})
    state.update({
        "skill_version": _version(), "backend": winner["backend"], "port": port,
        "model": {"key": a.key, "repo": model.get("repo"), "path": model.get("path"),
                  "abliterated": info.get("abliterated", False)},
        "load": {"context": winner["context"], "gpu": winner["gpu"], "flags": winner["flags"]},
        "bench": {k: winner[k] for k in ("tokens_per_s", "first_token_s")},
        "versions": {"lms": version}, "hardware": detect.hardware()})
    common.save_state(state)
    server.start(state, common.Result())  # leave the chosen configuration running


def _version() -> str:
    from . import VERSION
    return VERSION
