# Claude skills

A collection of Claude Code skills, kept here and installed into other environments.

## Layout

- `skills/NAME/`: the skills. Each has a `SKILL.md`, and may have `scripts/`, `references/` and `assets/`.
- `.claude/skills/install-skills/`: the installer. It lives here so that it is available in this repository as soon as it is
  cloned, without being installed itself.
- `tests/`: tests for the scripts. `tests/fixtures/` holds small sample repositories; code in there is data.

## Installing

To install, update, list or remove skills, use the `install-skills` skill. In short:

```
python .claude/skills/install-skills/scripts/install.py list
python .claude/skills/install-skills/scripts/install.py install --all                  # for this user
python .claude/skills/install-skills/scripts/install.py install --all --project ../app # for one repository
python .claude/skills/install-skills/scripts/install.py update                         # after pulling
```

## Working on a skill

- Edit `skills/NAME/`, never an installed copy. Use `install --link` to try changes as you make them.
- Before committing, run `python tests/run.py` and the installer's `validate`.
- Installing changes the user's environment beyond this repository, so do it only when asked.

## Conventions

- The folder name is the skill's `name`: lower-case words joined by hyphens.
- `description` decides whether a skill is ever used. Say what it does and when to reach for it, in the words a user would
  use. 1024 characters at most, no angle brackets.
- Keep `SKILL.md` under 500 lines. Explain why, not only what. Put detail that only some uses need in `references/`.
- Refer to a skill's own files as `${CLAUDE_SKILL_DIR}/...`. A skill must work when it is the only one installed, so it may
  mention another but not depend on it.
- Scripts use the Python standard library only, run on 3.9, and work on Windows, macOS and Linux. Open files as UTF-8
  explicitly, and write `\n` line endings.
- Scripts never overwrite or delete work they did not create without saying so.
- Changing what the agentcontext extractors output means raising `EXTRACTOR_VERSION` in
  `skills/agentcontext/scripts/acx/__init__.py`.
