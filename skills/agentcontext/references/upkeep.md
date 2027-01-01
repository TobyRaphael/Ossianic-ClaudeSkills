# Keeping a map true

Contents: Catching up with `update`, After a merge, Keeping it true, Sessions in unusual shapes.

## Catching up: `update`

Work also arrives without a session: colleagues' commits, a pull, a merge. `start` says when there is some. Run `update` then,
after any merge or rebase, and before relying on a map that has been left a while.

1. `update` lists commits that no session or earlier update covered, and the cognates that need rereading because of them.
   Read the commits' diffs, not only their subjects, and correct the text against the code as it now is.
2. `update --done`, with `--unchanged NAME` for those still true, records how far the map has come. Commit that.

It works from history, so each branch can be updated on its own, and after merging only what neither side covered is left.

### After a merge

Git merges text line by line, so a cognate can merge cleanly and still be wrong. `update` therefore examines each merge, and one
that is still in progress, by comparing the common ancestor, both sides and the result, for the code and for the text. For each
cognate at risk it shows what each side was trying to do (from its sessions and commits), which side's code was taken for each file,
and which of each side's sentences were kept or lost. The usual cases:

| It says | What to do |
|---|---|
| A's text stayed, but its change to FILE was not taken | The text describes code that lost. Write what the winning code does. If the loss looks accidental, tell the user: the merge may have dropped work. |
| A's code was taken, but part of what A wrote about it was not | Bring the lost lines back, if they are still true. |
| A's text was written without B's change to FILE | Check A's claims against the combined code. |
| both sides rewrote this text | Make one account of it. Don't leave both sides' versions next to each other. |
| both sides changed FILE; nobody has described the combination | Read the combined code. Two changes that were right alone can break a rule together. |

Decide from the code that resulted, using the intent to understand why it is so. Where the code itself holds two intents that
contradict each other, that is a question for the user and not something to smooth over in the text.

If the merge has conflicts, resolve the code first, then the cognates' own text, then run `update` before committing the merge. For
conflicts in `INDEX.md`, `_index.md`, `weights.json`, `verified.json` or a generated section, take either side: they are rebuilt.

## Keeping it true

- `refresh` recomputes weights and rewrites the generated part of each cognate, `INDEX.md`, each folder's `_index.md` and `weights.json`. Never edit
  those by hand. `conclude --done` and `update --done` do it for you.
- `verify NAME` says that you checked a cognate against its code outside a session or an update.
- `check` reports broken references, oversized files, dead patterns, uncovered code, cognates that are too broad or name too
  little of the code, and cognates whose code has moved. It exits 1 on errors, so it can run in CI.
- A file is limited to 200 rows, because its value is in being cheap to read. Over that, `split NAME --into part-a,part-b`
  turns it into `NAME/index.md`, an overview, beside its parts.
- `sessions` shows how accurate predictions have been.
- `rename OLD NEW` keeps a cognate's history.

[format.md](format.md) covers the file formats and how weights are calculated.

## Sessions in unusual shapes

- **A bug with only a symptom.** Seed the cognate where it shows, and `extend` with the real one once you find the cause. That
  the first led to the second is exactly what the map should learn.
- **A question, or a review.** `INDEX.md`, `show` and `blast_radius.py` are enough. Open a session only if you will act.
- **Planning for someone else to implement.** Start a session, `use` what the plan relies on, and conclude it when the plan is
  settled. Put the cognate names and target symbols in the plan. The implementer then needs no session of their own unless
  the work departs from the plan, because one that needs few cognates only thanks to a good plan would teach the map wrongly.
- **Subagents, or several sessions in one checkout.** Give a subagent the relevant part of the briefing rather than having it
  start again. If two sessions are open at once, pass the id, and `--only GLOB` when concluding, so that each is credited with its
  own files.
