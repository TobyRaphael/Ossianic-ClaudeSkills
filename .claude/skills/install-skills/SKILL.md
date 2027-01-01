---
name: install-skills
description: Install, update, list, link or remove the skills kept in this repository, for the current user, for another project, or for any other skills folder. Use whenever the user wants to install or set up these skills, use them on this machine or in another repo, update installed copies after a pull, check which are installed or out of date, uninstall one, or validate a skill before committing it.
---

# Install skills

`scripts/install.py` does the work. It needs Python 3.9+ and nothing else. Run it from anywhere; it finds this
repository from its own location.

```
python "${CLAUDE_SKILL_DIR}/scripts/install.py" list
```

If `python` is missing, try `python3`; on Windows, `python3` is often a stub that only advertises the Store, so prefer
`python` or `py` there. If `${CLAUDE_SKILL_DIR}` was not filled in, it is the folder holding this file.

## Choose the destination

| The user wants the skills | Pass |
|---|---|
| in all their own work on this machine | nothing (`~/.claude/skills`, or `$CLAUDE_CONFIG_DIR/skills` if set) |
| in one repository, shared with whoever clones it | `--project DIR` |
| in some other tool's skills folder, or a container image | `--target DIR` |

If they only said "install", use the default and say where it went. A project install adds files to that repository,
so mention that they need committing there.

## Commands

- `install NAME...` or `install --all`: install, or bring up to date.
- `install --link`: link rather than copy, so edits here apply at once. Suits someone working on the skills. It breaks
  if this repository moves, so copy for everything else.
- `update`: refresh whatever is already installed and out of date. Run it after pulling. Linked skills need no update.
- `uninstall NAME...`
- `validate`: check every skill here for problems that would stop it loading or triggering.
- `--dry-run` works with install, update and uninstall.

## When it leaves something alone

The script skips a skill, and exits 1, if the installed copy was edited in place or came from somewhere else. Someone
may want that work. Compare the two folders, tell the user what differs, and let them choose: bring the edits back into
`skills/`, or pass `--force`, which replaces the copy and keeps the old one in `skill-backups` beside the skills folder.

Afterwards, report what was installed and where. New skills are picked up by new sessions; an already-running session may
need restarting.
