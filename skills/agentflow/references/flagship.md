# Claude and other large-window models

It works the same way: `install.py --target claude`, then `claude --agent af-secretary`. Engineers use your session model. The secretary and grunts use Haiku (change with `--secretary-model`, `--grunt-model`). Engineers may send independent orders in parallel.

## Is it worth it?

Total tokens usually go **up**. Every agent launch pays again for its system prompt and tool definitions, and every new engineer reads some files that the last one had already read. A single agent with prompt caching pays a low rate for rereading its own history.

It can still pay off when:

- a job is long enough that one session would hit compaction, where a written handover is more reliable than a summary
- most tokens are spent in grunts, on a much cheaper model than the engineer
- you want a record of the work, or to stop and continue days later

For a change that fits comfortably in one session, use one normal session.

## Differences from opencode

- There is no plugin. Claude Code stops an agent at `maxTurns` without warning, so the installer sets it 4 above the number in the prompt. If an engineer is cut off anyway, the next one is told that there was no handover.
- Claude Code lets subagents launch subagents three levels deep by default. If `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH` is set, it must be at least 2.
- Grunts use `omitClaudeMd`, so project rules reach them only through their orders.
