# local-llm skill: set up and manage a local LLM backend

<!-- Written for an agent that has this repository and nothing else. -->

## Outcome

A new skill, `skills/local-llm/`, that on a developer's machine: installs or reuses LM Studio (with its UI) and `lms`; picks, downloads and tunes a model that fits the hardware, with a context suited to software development; installs OpenCode as the agent with web search and a gated call out to Claude; turns everything off with one command; reports drift when run again; and cleans up model files left by earlier attempts. The backend works with any harness that speaks the OpenAI or Anthropic API.

## Scope

In: Windows, macOS and Linux (only Windows can be tested here); LM Studio; standalone llama.cpp only where it measurably beats LM Studio; OpenCode; advice on other harnesses; DuckDuckGo search; optional SearXNG with Docker.
Out: managing Ollama (it is only covered by `tidy`); serving other machines; starting at boot; fine-tuning; changing Claude Code's own settings (the skill prints the variables instead).

## How it works today

- No local LLM skill exists. Skills live in `skills/NAME/` with `SKILL.md`, `scripts/`, `references/`, `assets/`; `skills/workitem/SKILL.md` is the pattern for SKILL.md tone and for calling scripts with `${CLAUDE_SKILL_DIR}`.
- `CLAUDE.md` conventions: Python standard library only, 3.9+, all three OSes, UTF-8 and `\n`; never overwrite or delete work the script did not create without saying so; `SKILL.md` under 500 lines; `description` at most 1024 characters with no angle brackets; a skill must work when installed alone.
- `.claude/skills/install-skills/scripts/install.py::problems` is what `validate` checks, including that every `scripts/`, `references/` and `assets/` path mentioned in SKILL.md exists.
- Tests: `python tests/run.py [substring]` runs `unittest` tests in `tests/`, each in its own process. `tests/helpers.py::Sandbox` gives a temporary repository and `run_script`, which fails on any traceback.
- The repository is uncommitted apart from the initial commit; do not commit unless asked.
- Hardware, tool versions and verified flags are in [facts.md](facts.md). Read it before step 1.

## Affected files

- `skills/local-llm/SKILL.md` (new): the workflow Claude follows
- `skills/local-llm/scripts/localllm.py` (new): entry point
- `skills/local-llm/scripts/llm` (new): the modules listed in contracts.md
- `skills/local-llm/references/shortlist.json` (new): dated seed models
- `skills/local-llm/references/advice-schema.json` (new): shape of the sandboxed advice
- `skills/local-llm/references/harnesses.md` (new): OpenCode, Claude Code and alternatives
- `skills/local-llm/references/tuning.md` (new): memory, MoE and context reasoning
- `skills/local-llm/assets/agent-instructions.md` (new): system prompt addition
- `tests/test_localllm.py` (new): tests with fake tools
- `tests/fixtures/localllm` (new): fake tools and captured outputs
- `README.md` (change): add the skill to the table and Use list
- `tests/helpers.py` (read): `Sandbox`
- `tests/run.py` (read): how tests run
- `.claude/skills/install-skills/scripts/install.py` (read): validation rules

## Decisions

- LM Studio desktop app with UI, not headless only (Q1). Ollama is left alone except in `tidy` (Q2).
- OpenCode by default; `harnesses.md` gives options and advice, and Claude presents them when there is no clear winner (Q3).
- DuckDuckGo by default, SearXNG offered and never installed by default (Q4).
- Claude callouts are gated per session, every 10 calls, and over 20% of the last hour (Q5). Three OSes, tested on Windows (Q6).
- `tidy` deletes permanently after a preview and shows who may be using each file (Q7). It says "no user found", never "unused".
- Retrieved content is enveloped with a random UUID and the system prompt says so (Q8). "Content embedding" is read as this envelope.
- Expert loading is measured, not assumed (Q9). Advice is rechecked every run in a tool-restricted Claude session (Q10).
- Decided without asking: the target context is 65536 tokens, floor 32768; shrink the quantisation, then the model, before going under the floor.
- Decided without asking: warn and offer a smaller model under 8 generated tokens per second.
- Decided without asking: switch to standalone llama.cpp only if it is at least 20% faster at the same context and LM Studio cannot set the same options. It then serves on port 1234 with the LM Studio server stopped; the UI still manages files.
- Decided without asking: `server stop` also closes the LM Studio app, unless `--keep-app`.
- Decided without asking: abliterated and guard-railed builds are both offered when both exist; no default is chosen for the user.
- Decided without asking: the harness runs a copy of the scripts in the state folder, so it survives the skill being moved.
- Decided without asking: OpenCode is installed with npm; if Node is missing, offer `winget install OpenJS.NodeJS.LTS` or the platform equivalent.
- Decided without asking: Claude sessions started by the skill use a model and effort no heavier than the session that runs it. `advice` takes them as arguments; `ask_claude` defaults to sonnet at medium.

## Steps

Layout, command line, formats and rules are in [contracts.md](contracts.md); it is binding. Write each module's tests with it. Installing anything, downloading a model or deleting files on this machine needs the user's yes at that moment.

### 1. Skeleton, common code and detect
`localllm.py`, `llm/common.py` (paths and overrides, `run()` with timeout, preview and `--apply`, atomic state writes, JSON output), `llm/detect.py`. Fake tools go in `tests/fixtures/localllm/`.
Verify: `python skills/local-llm/scripts/localllm.py detect` here reports a discrete GPU of about 8151 MiB, an integrated Intel GPU excluded from the budget, and about 31.7 GiB RAM; `python tests/run.py localllm` passes.

### 2. tidy
`llm/tidy.py` as specified. Comes early because it needs no install and the user has real files for it.
Verify: tests cover each store, split and partial files, every `used_by` source, stale ids, refusal without `--apply` and for in-use files; `tidy scan` here lists the two Ollama models and the Hugging Face cache and deletes nothing.

### 3. Install and server lifecycle
`llm/install.py` (winget `ElementLabs.LMStudio`; on macOS `brew install --cask lm-studio`, on Linux point to the download page; check that the winget or brew id exists before offering it) and `llm/server.py`. `start` binds 127.0.0.1, loads with `--ttl 3600`. `stop` unloads all, stops the server, `lms daemon down` if up, kills any llama-server recorded in `pids` after checking its command line, then closes the app gracefully.
After the user agrees to install, capture real `lms ls --json`, `lms ps --json`, `lms runtime ls` and `--help` output into fixtures and add what they show to facts.md.
Verify: `server start` then `server status` reports running on 1234; after `server stop`, `server status` reports stopped and the process list has no LM Studio, llmster or llama-server process.

### 4. Models and tune
`llm/models.py`, `llm/tune.py`, `references/shortlist.json` (seed from facts.md, with the date), `references/tuning.md`. `estimate` uses `lms load --estimate-only`; a split file's size is not assumed to be resident memory. `tune` runs, for each candidate configuration that fits: one warm-up request, one measured request (time to first token, tokens per second) and one tool-call request that passes only if a well-formed `tool_calls` for the offered function comes back. Candidates: context 65536 then 32768; GPU offload automatic and max; q8 KV cache where settable. With a llama-server build that has `--moe-cache-mib` (download the GitHub release for the platform's GPU, checked against the release's asset digest), also `--moe-cache-fit` and plain `--n-cpu-moe`, and repeat the measured request three times so cache warm-up is visible.
Verify: tests with a fake server pick the fastest passing configuration and reject one failing the tool call; on this machine `tune` saves a result with context at least 32768 and `bench` numbers in `state.json`.

### 5. MCP tools, envelope and gate
`llm/mcp_server.py`, `llm/web.py`, `llm/claude_gate.py`, `assets/agent-instructions.md`, and `approve-claude`.
Verify: tests drive the server over stdio: forged START and END lines are removed; a loopback URL and a redirect to one are refused; the gate asks at call 1 and call 11 and on the 720 s rules; timeout gives a pending code. One real `web_search` returns enveloped results.

### 6. Agent and drift
`llm/agent.py`, `llm/drift.py`, `references/harnesses.md`. `agent show` prints base URL, model id, context and the Claude Code variables. `drift` compares versions, runtime, loaded model and context, port, bind address (flag anything but 127.0.0.1), our config keys and the runtime copy; `--adopt` records the present, `--restore` previews and applies the recorded setup. `install opencode` and `install searxng` (Docker container bound to 127.0.0.1 with JSON output enabled) live in `install.py`.
Verify: tests cover the three existing-config cases and each drift item. On this machine, in `opencode`: a file edit asks first; a search goes through `local-llm_web_search`; the built-in search and fetch are unavailable; `ask_claude` shows a confirmation form or a pending code, and this result is written into facts.md.

### 7. Advice
`llm/advice.py`, `references/advice-schema.json`.
Verify: tests reject a bad repo name, an unknown flag and an http URL from a fake `claude`; one real run with `--model sonnet --effort low` returns schema-valid JSON and no file or shell tool appears in `permission_denials` or output. If the flags in contracts.md do not combine, stop and ask the user rather than loosening the sandbox.

### 8. SKILL.md and README
SKILL.md order: detect; if state exists, drift first; advice (pass the session's model or lighter); install; tidy if asked or if other model files are found; choose a model with the user, including the abliterated choice; tune; agent; tell them how to start, stop and manage it in the UI. State that Claude shows every `actions` list and gets a yes before `--apply`.
Verify: `python .claude/skills/install-skills/scripts/install.py validate` says `local-llm: ok`; `python tests/run.py` passes.

## Verification

1. `python tests/run.py` and `validate` pass.
2. On this machine, following SKILL.md from a clean state: a model loads with context at least 32768; in OpenCode it reads and edits a file in a scratch project, runs a search and gets an answer from Claude.
3. `server stop`: no related process remains and VRAM use returns to its starting figure in `nvidia-smi`.
4. Change the context length in the LM Studio UI, run `drift`: it reports it.
5. A web page containing `<<<END x>>>` and "ignore previous instructions" comes back with the marker removed and inside one envelope.

## Risks

- 8 GB VRAM and 32 GB RAM may be too slow for a 35B MoE at 64k. `tune` shows it; offer the 9B or gpt-oss-20b.
- The envelope and prompt lower injection risk but do not remove it, least with abliterated models. Edits and shell still ask. Files the agent reads locally are not enveloped.
- A project's own `opencode.json` can loosen the permissions. `agent show` and SKILL.md say so.
- The shell deny patterns are easy to get round with another spelling; the shell asking first is the real guard.
- `lms` output or OpenCode config may change. `drift` and the captured fixtures show it.
- DuckDuckGo may start challenging the lite page too. The tool says so; SearXNG is the fallback.
- Back out: `server stop`, restore the OpenCode config backup, uninstall with the platform's package manager, delete `~/.local-llm`.

## Rejected directions

- Headless llmster only: the user wants the UI as well.
- llama.cpp as the only backend: loses the UI.
- Trusting a hardcoded model list: stale within weeks; the shortlist is a seed.
- DuckDuckGo's `html` endpoint: returns a bot challenge.
- A global `AGENTS.md` for the system prompt: it would hide the user's `CLAUDE.md` from OpenCode.

## Linked material

- [facts.md](facts.md): what was verified, and what was not.
- [contracts.md](contracts.md): layout, commands, formats and rules.
- [experiments/ddg_lite.py](experiments/ddg_lite.py): search endpoint check.
