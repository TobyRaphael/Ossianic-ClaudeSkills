# Building a map

A map is worth its cost when a later agent, given a task, can pick two or three cognates out of the index and find in them the
symbols to change, the rules to respect and the tests to run. Two things decide whether it is: concerns small enough to be
specific, and prose that says what the code does not.

## 1. Collect evidence

Run `init`, then `suggest`. It prints independent views of what the repository is about:

- **Documents**: readmes, changelogs and feature documentation. They say what the product does, in the words its users and
  its issues use. Start here, because this is where you find the concerns that folders hide. A changelog is often the
  best source of all: its features are concerns, and an area fixed again and again is one that needs its rules written down.
  Open these files; `suggest` only outlines them. They may be out of date, so confirm each feature in the code.
- **Largest and most changed files**: a class of several thousand lines usually serves many concerns.
- **Test areas**: what someone thought worth checking on its own.
- **Clusters**: what is coupled in code and history. They follow folders, so they miss concerns that span folders and lump
  together ones that share a folder.

Add what you can see yourself: the public API's main types, the entry points, and names of issues or branches if available.

## 2. Draw up the list

Write the whole list of concerns before writing any cognate, as a JSON file outside the repository: a list of objects with
`name`, `summary`, and lists of `tags`, `terms`, `files` and `related`. A concern is something a person could be asked to change: "data
validation", "recalculation order", "saving styles". Name it in the team's language, by meaning rather than by folder.

- **Reconcile the views.** Every documented feature should have a home. A feature with none is a gap in the list. A cluster no
  document mentions is internal machinery, which often deserves a cognate most, since nobody has explained it anywhere.
- **Include what cuts across.** Mechanisms that many features pass through (parsing and saving, addressing, caching, errors,
  configuration) cause the surprising breakages.
- **Divide what is broad.** If two plausible tasks on a concern would share almost no code, it is two concerns. Use
  `suggest --within 'src/area/**'` to see what a large one is made of. When the pieces share rules, make them parts of one
  (`split`); when they do not, make them separate.
- **Don't divide what is uniform.** A hundred files that each implement one function in the same way are one concern, whose
  cognate explains the pattern and lists the exceptions. If they follow one pattern but lean on different helpers with rules of
  their own, make the pattern the parent and each family with its helper a part.
- **Settle who owns each file.** Several cognates may list a file, but changes to it are credited to the longest pattern that
  matches, not counting wildcards. So give a parent the files its parts share, plus a broad pattern as a fallback, and give
  parts exact ones. A huge class that serves many concerns gets one owner; the others name its methods in their prose.

`suggest` prints how many concerns a code base of this size tends to have. If your list is far below, look again at the largest
ones: detail is probably being skipped. A broad product can need far more. Don't pad to reach a number.

If you are working with the user, show them the list, with a line on each, before writing it all out. They know which concerns
matter and what they are called. If nobody is available, go on and say what you were unsure of.

## 3. Study and write each one

`new --from LIST.json` creates them all, with the prose still to be written, and reports patterns that match nothing, source nobody
owns and names that do not exist. Fix the frontmatter where it does. A name like `billing/invoices` makes a part of `billing`, which
becomes a folder with an overview in `index.md`. To add one later: `new NAME --summary "..." --tags a,b --terms "words,people,use"
--files "src/auth/**,docs/auth.md" --related billing`.

A big map can be written by several people or agents at once, if the user agrees to that. Create all the cognates first, divide them
by area, and have each fill in only their own files. One person runs `refresh` at the end.

For each, read the code of that concern, not only its file names: the entry points, the most used symbols, the longest methods, and
what its tests insist on. Search for comments that explain a workaround, and recent fixes in `git log -- PATH`: a bug fixed
twice is a rule nobody wrote down.

- **Summary**: one line that lets someone choose or reject this cognate from the index. Say what is in it, and what is
  deliberately elsewhere if they might confuse the two.
- **Terms**: words that would appear in an issue about this, but not in its name: user-facing names, synonyms, acronyms.
- **Where it lives**: each idea and the symbol that carries it, as `path::Symbol`, in the order things happen. `check` follows
  these and reports them when they break. Name the place where a change would go, not every place involved.
- **Rules that must hold**: what would be broken by someone who did not know. Order of operations, things kept in step in two
  places, units, caches to clear, parallel implementations that must agree. State each so that a reader can tell whether their
  change violates it. This section is why the map exists; if it is empty, you have probably not read enough.
- **Changing it safely**: how to add or alter the usual thing here, step by step, what tends to break, and where a test goes.

Don't restate code, and don't write what you have not confirmed. A wrong rule costs more than a missing one. Most cognates come
to 25 to 70 rows.

**Tags** link concerns that share a theme but not code: `pii`, `money`, `file-format`. One used once links nothing, and one
used everywhere distinguishes nothing.

## 4. Check it

Run `refresh` and clear what it reports. "Covers N files with no parts" and "names N places in the code" point to cognates that are
too broad or too thin. Uncovered files are fine if they belong to no real concern.

Then try it. Take three or four realistic tasks, from open issues or recent commits, that you did not have in mind while
writing. For each, choose cognates from `INDEX.md` alone and run `start`. If the briefing does not name the code to change, fix
the summary, the terms or the map.

Last, offer to add this to the repository's CLAUDE.md, since otherwise later sessions may not know the map exists:

```
Before a change whose reach you don't already know, use the agentcontext skill: pick cognates from
.claude/agentcontext/INDEX.md, `start` a session, and `conclude` it
before committing. After a pull or merge, `update`.
```
