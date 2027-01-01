# Harnesses

The backend serves an OpenAI-compatible API at `http://127.0.0.1:1234/v1` and an Anthropic-compatible one at
`http://127.0.0.1:1234`, so anything that accepts a custom base URL can use it. `agent show` prints the exact values.

Checked on 2027-01-01. Run `advice` for anything newer.

## OpenCode (set up by this skill)
Open source, terminal and desktop, works with local models, has MCP and per-action permissions. `agent configure` writes
`~/.config/opencode/opencode.json`: edits and shell commands ask first, its own web search and fetch are off, and the web
is reached only through this skill's tools. It also loads the skills in `~/.claude/skills` by itself; the ones synced
from claude.ai are hidden from it, so run `agent configure` again after new ones appear. Version 2 is required; version 1 uses different setting names.

### Auto mode (`agent configure --auto`, needs OpenCode 2)
A plugin (`~/.config/opencode/plugins/local-llm-guard.js`) decides what would otherwise be asked. It asks unless it has
a reason not to:
- **Runs unasked:** commands that only read, edits to ordinary files in the project, copies and moves that create a new
  file, `mkdir`, formatters, `git add` and `git commit`, and the project's own tests, builds and scripts.
- **Model's opinion:** a short list of other low-risk programs (`sort`, `diff`, `find`, some `git` and package listings).
  It sees only the command, with temperature 0. It cannot approve any program that is not on that list.
- **Asks:** everything else, including unknown programs, unfamiliar options, redirects into files, comments, several
  lines, deletes, history changes, installs, the network, secrets and anything outside the project. The dangerous ones
  also ask for agents whose own settings allow every command.

**The agent's own setup** (settings, plugins, skills, instruction files, the allow-list, this skill's commands) can be
changed by the agent, and always asks, even if a saved "allow always" covers it. This covers what OpenCode sees it do:
a project script that it writes and then runs could change those files unasked. `drift` reports changes to the plugin and
to the settings this skill wrote.

It saves interruptions and is not a sandbox. The agent can edit the project's code, tests and build files and then run
them; no check on the command line can see that. Use git, and leave auto mode off in repositories that are not trusted.

Tested on 2027-01-01 with about 340 hand-written adversarial commands (`tests/fixtures/localllm/guard_round*.json`).
Each new round found holes: before fixing, the model-led first version passed 10 of 56 dangerous commands, and later
held-out rounds passed 16 of 48, 1 of 61, 12 of 50 and 2 of 41. All of those are closed; expect others. To measure again,
for example after changing model: `node tests/guard_eval.mjs tests/fixtures/localllm/guard_round1.json --repeat 3`.

Every decision and answer is in `~/.local-llm/guard.log`. `guard review` turns approvals into additions to the
allow-list (`~/.local-llm/guard-allow.json`). Without anyone to answer (`opencode run`), an "ask" is rejected. If the
plugin fails to load, everything asks as before.

## Claude Code against the local model
Good if the user wants the same interface as usual. Set the variables from `agent show` in the shell that starts it, not
in global settings, or every session would go to the local model. A local model handles its long system prompt and many
tools much less well than Claude does, and needs well over 25k of context. The injection instructions and tools of this
skill are not set up for it.

## Others
Goose (MCP-centred), Aider (edit-focused, little autonomy), Continue and Cline (inside editors). Point them at the OpenAI
URL. This skill does not configure them or their permissions.

## Which to suggest
Default to OpenCode. Offer the choice when the user already uses one of the others, works mainly inside an editor, or
`advice` reports something that has clearly overtaken it. Say what is lost: only OpenCode gets the permissions, the
retrieved-content instructions and the drift checks.
