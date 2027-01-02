# Claude skills

Skills for [Claude Code](https://claude.com/claude-code), kept in one place and installed where they are needed.

| Skill | What it does |
|---|---|
| [workitem](skills/workitem/SKILL.md) | Plans a block of work with you, question by question, into a document that a later session can implement without exploring again. |
| [local-llm](skills/local-llm/SKILL.md) | Sets up and manages a local model backend: LM Studio, a model sized to the machine, a coding agent with web search, and clean-up of old model files. |
| [agentcontext](skills/agentcontext/SKILL.md) | Maps a repository's concerns and how strongly they pull each other in, backed by a code relationship graph for C#, Rust, Python and TypeScript, and learns from each session. |
| [agentflow](skills/agentflow/SKILL.md) | Installs a secretary, engineer and grunt agent workflow into a project, so that a local model with a small context window can finish real development work. |
| [github-repos](skills/github-repos/SKILL.md) | Manages GitHub repositories with `gh`: pushes by pull request after a check for secrets, and keeps merging your step on repositories you own. |

One more, [install-skills](.claude/skills/install-skills/SKILL.md), works inside this repository and installs the others.

## Install

Open this repository in Claude Code and ask it to install the skills, or run:

```
python .claude/skills/install-skills/scripts/install.py install --all
```

That covers your user account. Add `--project DIR` to install into one repository instead, and run `update` after pulling.
Python 3.9 or later is the only requirement.

## Use

- "Plan a workitem for rate-limiting the public API", then later "implement the rate-limiting workitem".
- "Set up a local LLM on this machine", "stop the local model", or "tidy up my old models".
- "Map this repo with agentcontext", then work as usual. Or just "what's the blast radius of `OrderService.Submit`?"
- "Push this up and open a PR", or "which of my repos let changes land without a PR?"
- "Set up agentflow in this repo", for development with a local model that keeps running out of context.

The blast radius script also works on its own: `python skills/agentcontext/scripts/blast_radius.py --root DIR impact NAME`.

## Develop

[CLAUDE.md](CLAUDE.md) has the conventions. Run the tests with `python tests/run.py`.
