# Local setup: llama.cpp + Qwen 3.6 + opencode, 32k window

## Model

Qwen 3.6 open weights come as **27B** (dense) and **35B-A3B** (mixture of experts). There is no 34B. At 4 bit they need about 18 GB and 23 GB of memory plus the context. The 35B-A3B generates much faster. The 27B is the one to try for engineers if orders come out vague.

## Server

```
llama-server -hf unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q4_K_XL --alias qwen3.6 \
  -c 32768 -np 1 --jinja --reasoning off \
  --cache-ram 12288 --ctx-checkpoints 8 --port 8080
```

- `-np 1`: one slot, so the running agent gets the **whole** 32k. With more slots the window may be divided between them.
- `--cache-ram`: where waiting agents are parked, in ordinary RAM (MiB). Each agent gets its own full window this way. It must hold three: secretary, engineer and grunt. If it is too small, the oldest is dropped and its prompt is recomputed on return. Lower it if RAM is short, but do not set 0.
- `--ctx-checkpoints 8`: Qwen 3.6 is a hybrid model, so its state can only be restored at checkpoints, and each one is large. The default of 32 per agent can fill the cache.
- `--reasoning off`: sets the default only. The installer turns thinking on for engineers, with a token budget per step. Without this flag opencode's hidden title request also thinks, and everything waits for it.

Use a recent llama.cpp build. Qwen 3.6 prompt caching had several bugs fixed during 2026, and [issue 24055](https://github.com/ggml-org/llama.cpp/issues/24055) was still open at the end of December.

## opencode

Merge [../assets/opencode/opencode.example.json](../assets/opencode/opencode.example.json) into the repo's `opencode.json`. The important part is `limit`: without it opencode does not know that the window is 32k. `limit.context` must equal `-c`. If you change `-c`, change both.

The installed plugin does the rest:

- allows secretary > engineer > grunt (opencode allows only one level by default)
- caps reads at 200 lines and any tool output at 10,000 characters. The opencode defaults of 2000 lines and 50 KB can fill half the window in one call
- shows engineers their step count and how full their window is
- tells them to hand over at 2 steps left or 70% full, blocks tools at the limit, and ends the session 3 steps later
- shortens the built-in `bash` and `task` tool descriptions, for every agent in this repo. Set `TRIM = false` in `agentflow.js` to undo it
- keeps AGENTS.md and CLAUDE.md out of grunts

Do not also set `steps` in the agent files. In opencode 1.19.6 that limit only asks the model to stop, and tools stay usable, so a model that ignores it runs on.

MCP servers are blocked for these agents. If you allow one, count its tool definitions: every agent pays for them on every launch.

## Where the 32k goes

Fixed cost per agent in opencode 1.19.6, counted with a Qwen 3.5 tokenizer and a one-line AGENTS.md:

| | Secretary | Engineer | Grunt |
| --- | --- | --- | --- |
| Prompt and tools | 1.3k | 2.7k | 1.9k |
| Same, without shortened tool descriptions | 2.8k | 4.2k | 3.0k |

4k is reserved for output, so an engineer has about 26k for the brief (up to 2k), reading, thinking and reports. AGENTS.md is added to the secretary and engineer in full, so keep it short.

## Check that swapping works

Watch the llama-server log while an engineer waits for a grunt and resumes. You should see `prompt cache restore took ... ms`, then only the new tokens being processed. If it says `forcing full prompt re-processing`, raise `--cache-ram` or update llama.cpp.

If steps are slow but the cache works, the time is going into generation: lower `--think`.
