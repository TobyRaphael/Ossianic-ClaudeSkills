---
name: agentcontext
description: Build, use and maintain a map of a repository's concerns ("cognates") in .claude/agentcontext, tied to the code by a relationship graph for C#, Rust, Python and TypeScript, with weights learned from past sessions. Use when the user or the repo instructions ask for it before a change, to find what is involved before exploring; when asked for the blast radius or impact of a change, what depends on something, or which tests to run; when asked to map, onboard onto or document the concerns of a codebase; when finishing work in a mapped repo, to conclude the session; and after a pull, merge or rebase in a mapped repo, to update the map. Also for the words cognate, agentcontext or context map.
---

# Agent context

A **cognate** is one concern of the repository: what it means, where it lives, what must stay true, how to test it. The map in
`.claude/agentcontext/` links cognates to each other and to the code, and learns from each session.

Run commands inside the repository as `python "${CLAUDE_SKILL_DIR}/scripts/agentcontext.py" COMMAND` (`python3` where that is
the name; if the variable was not filled in, it is this file's folder).

For anything but doing a task, read only the file for it:

- Building a map: [references/mapping.md](references/mapping.md). Don't build one uninvited; it adds files to their repository.
- After a pull or merge, `update`, and other upkeep: [references/upkeep.md](references/upkeep.md).
- Impact of a change, with or without a map: `blast_radius.py impact NAME` (or `--diff`), `deps NAME`. What it can and cannot
  see: [references/graph.md](references/graph.md).
- File formats and weights: [references/format.md](references/format.md).

## Doing a task

Using the map is the user's choice: do so when they or the repository's instructions ask. Otherwise offer it once, and not for a
typo or for code you already have open. It must cost less than searching, so read only what the task touches.

**1. Find the concerns**, narrowing at each step and stopping as soon as you know which:

1. `.claude/agentcontext/INDEX.md`: one line per top-level concern, with the names of its parts.
2. `lookup WORDS` if nothing there fits: it searches names, terms, tags and symbols, and finds what the index words miss.
3. `parts NAME` for one line on each part. (`cognates/NAME/_index.md` also has their tags and terms.)
4. Read the one or two that matter with `start`, below, or with `show NAME` if you are not starting a session. `show --brief`
   gives only where it lives and the rules. Don't open cognate files directly: the rest of each is metadata.

**2. Start a session** with those, and any symbol or file you expect to change:

```
agentcontext.py start --task "expire idle sessions" --seed auth --target Session.isExpired
```

It prints their text, a line for each cognate probably involved, and with `--target` the blast radius and tests.

**3. Before editing**, settle which symbols change (go straight to those "Where it lives" names), which rules constrain the
change (tell the user if the task means breaking one), which other concerns must change or keep working, and what tests are
missing. The code is the authority. If the map leads nowhere within a file or two, search as usual and record the gap.

**4. As you learn**: `extend --target SYMBOL` or `--seed NAME` when the task grows; `use NAME` as soon as a cognate you are not
editing proves useful. Before finishing, `blast_radius.py impact --diff` and the tests it lists.

**5. Conclude, before committing.** `conclude` shows what was expected against what was involved, and what the map is owed:
cognates to reread and correct (`--unchanged NAME` only if you read it and it still holds), code nothing covers, and above all
what the code does not say, such as a rule you nearly broke. Then record it:

```
agentcontext.py conclude --done --needed NAME --test-gap "auth: nothing covers clock skew" --note "..."
```

List under `--needed` only what you relied on, since what you leave out teaches the map to skip it. `abandon` drops a session.
