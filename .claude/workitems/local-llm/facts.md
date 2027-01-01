# Facts checked on 2027-01-01

Read from official pages or measured. "Unchecked" items must be confirmed while building.

## This machine
- Windows 11, Python 3.9.0, `claude` 2.1.358, Ollama 0.40.26, winget present. No Node, Docker, LM Studio or OpenCode.
- RTX 5070 Laptop: `nvidia-smi --query-gpu=name,memory.total --format=csv` says 8151 MiB. Intel UHD iGPU also present.
- `Win32_VideoController.AdapterRAM` says 4 GB for the same card: it is capped, never use it.
- RAM `TotalPhysicalMemory` 34070192128. Ollama holds `gpt-oss:20b` (13 GB) and `deepseek-r1:8b`; `~/.cache/huggingface` is 15 GB.

## LM Studio  (https://lmstudio.ai/docs/<page>.md gives Markdown)
- winget id `ElementLabs.LMStudio` (0.4.32+3). The desktop app includes `lms`. Models live in `~/.lmstudio/models/publisher/model/file.gguf`.
- `lms load KEY --context-length N --gpu 0..1|off|max --ttl SECONDS --identifier ID`; `--estimate-only` prints estimated GPU and total memory.
- `lms unload --all`; `lms ls --json`; `lms get NAME@q4_k_m --gguf`; `lms import PATH`.
- `lms server start --port N --bind 127.0.0.1`; `lms server stop`; `lms server status --json --quiet` gives `{"running": true, "port": 1234}`.
- `lms daemon up --json` gives `{"status","pid","isDaemon","version"}`. `lms runtime ls|get|select|update`.
- Models loaded with `lms load` have no idle unload unless `--ttl` is given. Just-in-time loading is on by default (TTL 60 min).
- API authentication is off by default. Anthropic-compatible `/v1/messages`: Claude Code needs `ANTHROPIC_BASE_URL=http://localhost:1234`, `ANTHROPIC_AUTH_TOKEN=lmstudio`, `CLAUDE_CODE_ATTRIBUTION_HEADER=0`, and more than about 25k context.
- Unchecked (not installed here): JSON shapes of `lms ls`, `lms ps`, `lms runtime ls`; whether `lms` can set MoE offload or an expert cache; where `lms` lands on PATH (expected `~/.lmstudio/bin`).

## Observed once installed (2027-01-01)
- `lms` runtime: llama.cpp 2.89.0, CUDA selected. `lms ps --json` entries have `identifier`, `modelKey`, `path`, `contextLength`, `parallel`, `ttlMs`. `lms ls --json` has `modelKey`, `path`, `sizeBytes`.
- `lms load` has `-y`, `--parallel`, and `--engine-config-file` (not yet explored: may pass llama.cpp options). One first load hung at 99% after the model was in.
- Closing the LM Studio window only sends it to the tray; `stop` has to force it.
- OpenCode 2.7.0 via npm; Node 26.15.1 needed a visible elevated window. llama.cpp build b13880 sees 8123 MiB and has `--moe-cache-mib`, `--moe-cache-fit`, `--moe-cache-host-mib`.
- Large duplicate `.safetensors` under `Documents\ComfyUI\models` and the Hugging Face cache: 21.7 GB, which `tidy` does not see (ComfyUI is not a store it knows).

## Tuning result, Qwen3.6-35B-A3B UD-Q4_K_M (tokens/s, 256-token replies)
- LM Studio: 13.8 at 64k, 12.7 at 32k; with `--gpu max` 2.5 (spills into shared memory).
- llama.cpp b13880: `--n-cpu-moe 999` 38.2 at 64k (runs 22.5, 31.1, 38.2); `--moe-cache-fit` 23.0 at 64k; q8 KV cache 21.5. The expert cache was slower here than keeping all experts in RAM.
- About 0.4 GB RAM was free while loaded, with a download running.
- OpenCode end to end: search and edit worked; `ask_claude` under `opencode run` waited 120 s and fell back to a code. `opencode mcp list` shows no servers although they are connected.

## llama.cpp
- Expert cache is merged (PR 29887, 2026-10-07): `--moe-cache-mib N`, `--moe-cache-cpu-share F`, `--moe-cache-fit`, used with experts kept in RAM (`--n-cpu-moe N`, `--cpu-moe`). An older PR 27861 is still open; ignore it.
- Also: `--load-mode auto|mmap|mlock|...`, `--lazy-mode`, `--fit` (on by default), `--fit-ctx`, `-ot`, `--jinja`, `--sleep-idle-seconds`, `--api-key`, `--cache-type-k/v`.
- winget `ggml.llamacpp` (b13849) and `ggml.llamacpp.cuda13` (b12600, older than the cache). GitHub releases ship `llama-b13880-bin-win-cuda-13.5-x64.zip` and similar.
- Unchecked: speed gain on 8 GB.

## OpenCode v2  (https://opencode.ai/docs/<page>.md; index https://opencode.ai/docs/llms.txt)
- Install: `npm install -g @opencode/cli`, or `curl -fsSL https://opencode.ai/v2/install | bash` (the script handles Git Bash). v1 config names differ (`permission`, `bash`); use v2.
- Global config `~/.config/opencode/opencode.json(c)`. Project configs override it.
- LM Studio is discovered at `127.0.0.1:1234`; other address: `providers.lmstudio.settings.baseURL`. Custom provider: `package: "@opencode/ai/providers/openai-compatible"`, `settings.baseURL`, `models.<id>.limit.context`.
- `permissions`: list of `{action, resource, effect: allow|ask|deny}`; last match wins; no match means ask. Shell action is `shell`. MCP tool action is `<server>_<tool>`, hyphens kept. `opencode_api` and `execute` (Code Mode) are actions; shell rules do not cover Code Mode calls.
- `"websearch": false` removes built-in search. `webfetch` is a separate tool, denied by permission.
- MCP: `mcp.servers.<name> = {type:"local", command:[...], codemode:false, environment:{}}`.
- MCP elicitation is documented ("Input requests"). A bug report (issue 51856) says it hung for remote servers: test it.
- The session id arrives in `tools/call` `params._meta["ai.opencode/sessionID"]`.
- Instructions: `instructions: [paths]`. Do NOT create `~/.config/opencode/AGENTS.md`: without one OpenCode reads `~/.claude/CLAUDE.md`, and creating it would hide that.

## Claude CLI
- Tested: `claude -p --model haiku --effort low --tools "" --strict-mcp-config --safe-mode --no-session-persistence --output-format json` with the prompt on stdin returns JSON with `result`, `duration_ms`, `is_error`.
- In `claude --help`, not yet run together: `--restricted`, `--json-schema`, `--permission-prompts none`, `--allowedTools`. `--bare` ignores the OAuth login, so do not use it.

- `--restricted --tools WebSearch,WebFetch --json-schema ...` combine: a real advice run succeeded with no permission denials (about 140 s).
- That run reported (web, unverified): Qwen4-35B-A3B's 11.5 GB second file holds per-layer embeddings that can be read from SSD (`--lazy-mode`, or `-ot per_layer_token_embd=CPU`); GLM-4.7-Flash is another MoE candidate.
- Python 3.9.0 here cannot verify some sites' certificates (example.com); `web_fetch` says so and does not skip verification.

## Search
- Tested with [experiments/ddg_lite.py](experiments/ddg_lite.py): `https://html.duckduckgo.com/html/` answers 202 with a bot challenge; `https://lite.duckduckgo.com/lite/?q=` answers 200 with 10 links of class `result-link`.

## Models on Hugging Face (seed only; recheck)
- `unsloth/Qwen3.6-35B-A3B-GGUF`: UD-Q3_K_M 16.6 GB, UD-Q4_K_M 22.1 GB.
- `unsloth/Qwen4-35B-A3B-GGUF`: split files; every quant has a second part of 11.5 GB (UD-Q3_K_XL 19.4+11.5, UD-Q4_K_M 23.7+11.5). Unchecked: what the second part is and whether it must be resident (perhaps per-layer embeddings read lazily).
- Abliterated: `huihui-ai/Huihui-Qwen3.6-35B-A3B-abliterated-MTP-GGUF`, `SC117/Qwen4-35B-A3B-abliterated-UD-GGUF`, `mradermacher/gpt-oss-20b-abliterated-GGUF`.
- Small dense fallback: `ornith-ai/Ornith-1.5-9B-GGUF`.
