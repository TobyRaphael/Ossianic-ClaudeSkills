# Harnesses

The backend serves an OpenAI-compatible API at `http://127.0.0.1:1234/v1` and an Anthropic-compatible one at
`http://127.0.0.1:1234`, so anything that accepts a custom base URL can use it. `agent show` prints the exact values.

Checked on 2027-01-01. Run `advice` for anything newer.

## OpenCode (set up by this skill)
Open source, terminal and desktop, works with local models, has MCP and per-action permissions. `agent configure` writes
`~/.config/opencode/opencode.json`: edits and shell commands ask first, its own web search and fetch are off, and the web
is reached only through this skill's tools. It also loads the skills in `~/.claude/skills` by itself; the ones synced
from claude.ai are hidden from it, so run `agent configure` again after new ones appear. Version 2 is required; version 1 uses different setting names.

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
