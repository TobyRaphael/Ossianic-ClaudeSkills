# Files and weights

## Layout

```
.claude/agentcontext/
  INDEX.md         generated: one line per top-level cognate, with the names of its parts
  config.json      settings
  weights.json     generated: the cognate graph, and file pairs learned from sessions
  verified.json    which symbols each cognate's prose was last checked against
  cognates/
    auth.md
    billing/       a split cognate
      _index.md    generated: its parts, as `file -> tags` then a block each
      index.md     the cognate itself, as an overview of the parts
      invoices.md  its name is billing/invoices
  updates/         which commits the map has taken in outside sessions; superseded records are removed
  sessions/        one record per concluded session; the evidence behind the weights
  .cache/          local and disposable: parsed code, open sessions. Ignores itself.
```

Commit everything except `.cache`.

## Cognate frontmatter

```yaml
name: auth                 # must match the file's place in the tree
summary: Who a request is from, and how long we believe it.
tags: [security, pii]
terms: [login, sign-in, SSO]  # optional: words an issue would use that the name does not
files:                     # globs from the repository root; ** crosses folders
  - src/auth/**
  - docs/auth.md
related: [billing]         # optional: links that code and history do not show
aliases: [login]           # written by rename, so old session records still count
```

A file may belong to several cognates. Sessions credit the most specific pattern, so with `src/auth/**` and
`src/auth/tokens/**` a change to a token file counts for the second.

Everything between the `agentcontext:generated` markers is replaced by `refresh`: related cognates, the strongest code links
across the boundary, the tests that reach this code, functions no test reaches, and known test gaps.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `exclude` | `[]` | globs to leave out of the graph, such as generated code |
| `max_rows` | 200 | longest cognate file |
| `pull_threshold` | 0.5 | weight from which a related cognate is predicted as needed |
| `consider_threshold` | 0.2 | weight from which it is mentioned |
| `max_predicted` | 5 | most cognates `start` names as probably involved |
| `max_considered` | 6 | most it mentions beyond those |
| `broad_files` | 60 | source files above which `check` asks whether a cognate should be divided |
| `prior_strength` | 3 | how many sessions the starting estimate counts for |
| `half_life_sessions` | 40 | sessions after which evidence counts half |
| `cochange_commits` | 400 | how much git history to read |

## What counts as covered

`update` looks at commits reachable from HEAD but from none of the commits in `updates/`. Before the first update, it starts from the
last commit that wrote a cognate. It leaves out:

- commits that arrived with a session record, and earlier ones of that session, if all their files are in the record;
- commits whose files are exactly as some recorded commit had them, such as a squash of a branch that was up to date;
- merges that were assessed while in progress;
- commits that touch only `.claude/`.

After a rebase, or a squash on a machine that never had the original commits, the work may be listed again. That costs a reread and
loses nothing.

## How a weight is calculated

`weight(A -> B)` answers: when a task is about A, how likely is B to be needed? It is directional.

**Prior.** Available on day one, and combined so that each part can only raise the result:

- code: the share of A's cross-boundary relationships that go to or from B
- co-change: how often commits touching A also touch B (commits of more than 30 files are ignored)
- shared files, shared tags (rarer tags count for more), a declared link, or being part of one another

**Evidence.** Each concluded session about A counts for every cognate that was predicted, mentioned or needed: 1 if it was needed,
0 if not. A seed that turned out not to be needed is skipped, since it was a wrong guess about the task and says nothing about
its neighbours. Cognates that joined through `extend` count as seeds here, but as unforeseen in the accuracy `sessions` reports.

Rewriting a cognate during a session counts as needing it. What counts as changed is the uncommitted work plus commits made during the session by the configured git user. Work that
arrived by pull or merge is not counted.

```
weight = (prior_strength * prior + needed) / (prior_strength + seen)      (needed and seen decay with age)
```

So three sessions weigh as much as the prior. A strong code link that never matters sinks below the threshold and is listed as
safe to skip; an invisible link that keeps mattering rises until it is predicted.

File weights work the same way, from code links and shared commits, then from which predicted files sessions changed. See them
with `files PATH`.

## Folder listings

A folder of parts has `_index.md`: first one `file -> tags` line per part, then a block per part with its summary and terms,
between `@@ part` and `@@ end part`, so one block can be cut out:

```
sed -n '/^@@ tokenizer$/,/^@@ end tokenizer$/p' .claude/agentcontext/cognates/formulas/_index.md
```
