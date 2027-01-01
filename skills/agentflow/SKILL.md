---
name: agentflow
description: Set up, run, tune or debug agentflow, a secretary / engineer / grunt workflow that lets coding agents finish real development work inside a small context window (about 32k tokens). Use it whenever someone wants to develop with a local LLM, llama.cpp, Qwen or opencode under tight context, keeps running out of context or hitting compaction, wants disposable short-lived agents with handovers and a task ledger, or mentions agentflow, af-secretary, af-engineer or af-grunt.
---

# agentflow

Three kinds of agent share the work so that no single window has to hold all of it.

| Agent | Lives for | Holds | Never |
| --- | --- | --- | --- |
| `af-secretary` | the conversation | pointers, short results | reads code or plans |
| `af-engineer` | about 12 steps | one task | edits files |
| `af-grunt` | one order | one order | looks for more context |

The state is in `.agentflow/ledger.json`, not in any agent. That is what makes agents disposable: one can stop, crash or be cut off, and the next starts from `af.py brief ID`, which stays under about 2k tokens.

The user talks to the secretary. It saves their words unchanged, then repeats `af.py next` and does what that prints. An engineer reads the brief, investigates, sends exact orders to grunts one at a time, and ends with `done`, `handover`, `block` or a split into smaller tasks. `done` runs the task's check command and refuses if it fails, so a model cannot simply claim success.

## Install

```
python "${CLAUDE_SKILL_DIR}/scripts/install.py" --target opencode --project <repo>   # local model
python "${CLAUDE_SKILL_DIR}/scripts/install.py" --target claude   --project <repo>   # Claude Code
```

Use `python3` where that is the name. If `${CLAUDE_SKILL_DIR}` was not filled in, it is this file's folder. On Windows,
checks run in Git's bash when Git is installed.

Then, in the repo, start work in one of two ways:

- `python3 .agentflow/af.py run "what you want done"` (opencode only, recommended for local models). A script does the secretary's job: it saves the request word for word, launches engineers one after another, and asks the user when something is blocked. It uses no window at all. Run it without a request to continue open tasks.
- `opencode --agent af-secretary` or `claude --agent af-secretary` to chat with a secretary that is a model. Small models do this job badly: in testing a 4B model rewrote the request and never launched an engineer.

Run the installer again to change `--steps`, `--grunt-steps`, `--think` or a model (`--grunt-model` and so on). It overwrites the agent files and leaves the ledger alone.

- **Local model:** read [references/local-setup.md](references/local-setup.md) before the first run. The wrong server flags or a missing context limit in `opencode.json` will break this workflow.
- **Claude or another large model:** read [references/flagship.md](references/flagship.md) for when it is worth using.

**OpenCode 2.x:** the plugin was written for 1.x and does not load on 2.7.0 (checked with `opencode debug agents`; the
agents and their permissions are read correctly). Without it there is no read or output cap, no step limit, no handover
warning and no raised subagent depth, so long runs have not been shown to work there.

## Acting as the secretary yourself

If the user wants to use agentflow in this session and it is installed, read the installed `af-secretary.md` (in `.opencode/agents/` or `.claude/agents/`) and follow it.

With the local profile the engineers and grunts must be good enough to follow the protocol. In testing, a 4B model was not. Try a small, real bug first.

## When something goes wrong

Start with `python3 .agentflow/af.py status`, then look at the task in `.agentflow/ledger.json` (`brief ID` would count as an engineer starting).

| What you see | Likely cause | Do |
| --- | --- | --- |
| Engineers hand over again and again | Task too big, or no check | `tell` the task to split, or set a narrower check |
| Grunts report FAIL | Orders describe instead of giving exact code | Use a stronger `--engineer-model`, or raise `--think` |
| Engineers run out of window before steps | Large reads | Lower `AGENTFLOW_READ_LINES` or `--steps` |
| Engineers run out of steps with window to spare | Limit too low | Raise `--steps` |
| "Subagent depth limit reached" | The plugin did not load | Check `.opencode/plugins/agentflow.js` exists, restart opencode |
| Every step is slow to start | The server recomputes the whole prompt | See "Check that swapping works" in local-setup.md |
| The secretary repeats `next` and launches nobody | The model is too weak for the role | Use `af.py run` |
| The secretary's window fills up | Long conversation | Start a new session. The ledger has everything |

Environment variables: `AGENTFLOW_MAX_RUNS` (engineers per task before the user is asked, 6), `AGENTFLOW_CHECK_TIMEOUT` (600 s), `AGENTFLOW_READ_LINES` (200), `AGENTFLOW_OUTPUT_CHARS` (10000).

Permission rules stop an engineer that forgets its role. They are not a sandbox: checks and grunts run ordinary shell commands in the repo. The agent files allow those commands without asking, even where your own opencode settings would ask, and `af.py check` runs whatever command an agent gives it. Use a branch or a container if that matters, and say this before installing into a repository.
