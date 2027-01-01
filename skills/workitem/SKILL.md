---
name: workitem
description: Plan a piece of work into a self-contained workitem (.claude/workitems/NAME with PLAN.md and STATE.md) that a future agent can implement without exploring again, and later resume or implement it. Use whenever the user wants to plan, scope, spec or think through a feature, refactor, migration or fix before building it; mentions a workitem, PLAN.md or STATE.md; wants to hand work to another session or agent; asks to revise or change direction on an existing plan; or asks to pick up, continue or implement a planned workitem.
---

# Workitems

A workitem is one isolated block of work in `.claude/workitems/NAME/`:

- `PLAN.md`: what to build and how. Written for an agent that has the repository and nothing else.
- `STATE.md`: where things stand: questions and answers, status, progress, log.
- Anything else that helps the implementer: `visuals/`, `experiments/`, notes, helper scripts, sample data.

The test of a plan is whether someone who missed this conversation could implement it without exploring or guessing.
You are the one with the context now; whatever you leave out, they will have to rediscover or will get wrong.

`scripts/workitem.py` keeps the books. Run it with `python "${CLAUDE_SKILL_DIR}/scripts/workitem.py" COMMAND` from inside
the repository (`python3` where that is the name; if the variable was not filled in, it is this file's folder).

First work out which phase you are in. `list` shows existing workitems. No workitem yet, or status `planning`: plan.
`ready`, `in-progress` or `blocked`: implement, unless the user is asking to change the plan.

## Planning

While planning, write only inside the workitem folder. The user has not agreed to anything yet. Throwaway experiments
belong in `experiments/` there.

### Offer the context map
If the repository has `.claude/agentcontext/`, whether this workitem uses it is the user's choice, because using it costs
tokens that the plan may or may not repay. If their request already says yes or no, follow that. Otherwise ask once, right
after `new` and before exploring; with AskUserQuestion if you have it. Say what it offers (the concerns involved, their rules
and what else a change reaches) and what it costs (more reading up front, and a session to conclude). Record the answer as
`agentcontext: yes` or `agentcontext: no` in the frontmatter of `STATE.md`. No answer means no. Without a map there is nothing
to offer: don't propose building one here.

### 1. Understand the request and the code

Run `new NAME --title "..."`. If the request is really several independent pieces of work, say so and propose separate
workitems, since each should be implementable alone.

Then explore properly; this is the only time anyone should have to. If the user chose the context map, start from it, using
the agentcontext skill: open a session, mark the cognates the plan comes to rely on, record their names and the target symbols
in the plan, and conclude the session when the plan is approved. Trace the real path through the code, find the conventions to copy and the tests that cover
the area, and check claims about libraries against the installed version. If something can be settled by a small
experiment, run it and keep it. Write facts into "How it works today" as you find them, each with a path.

### 2. Find the gaps

Think hard about what the request does not say. Useful places to look:

- What does "done" look like, and who decides? What is explicitly out of scope?
- Where the request and the code disagree, or two parts of the request do.
- Behaviour on failure, on empty or huge input, under concurrency, for existing data and existing callers.
- Permissions, privacy, cost, and performance that someone would notice.
- Rollout: migration, compatibility, flags, how to undo it.
- Choices that are hard to reverse: schemas, public names, dependencies.

Sort what you find. If the code or a sensible convention answers it, decide it yourself and record it under Decisions, so
the user can object. If it is the user's call and the answer changes the plan, it is a question. Don't pad the list: each
question costs the user attention, and trivial ones hide the ones that matter.

### 3. Settle the questions with the user

Record each question in `STATE.md` in the format shown there. Give the reason it matters and a concrete suggestion with your
reasoning, so that the user can simply agree. Ask in small related batches, most consequential first, because early answers
often remove later questions. Use AskUserQuestion if you have it.

A suggestion is not a decision until the user explicitly accepts it. If they answer three questions of four, the fourth is
still open; "sounds good" about one topic does not cover another; no reply is no answer. "Go with your suggestions" does
cover everything you have put to them. Set a question to `confirmed` only with their words in `User said`. When an answer is
ambiguous, say how you read it and check.

Answers open new questions. Repeat until none are left, then work each decision into the plan itself: the implementer
should not need to reconstruct it from the questions.

### 4. Show visual things

When the subject is something people look at, or a flow that is hard to hold in prose, draw it before settling it. Run
`visual NAME DESIGN` for a self-contained HTML and SVG page, then replace its example content.

- To agree a flow: one diagram, including the failure paths.
- To agree look and feel: two or three options that differ in substance, at realistic size, with realistic content, using
  the product's own colours and type where it has them.

Keep it to one file with nothing loaded from the network. Look at it yourself if you can render it, then give the user the
path to open and the specific decision you need from them. Link the agreed design from the plan, and say in it which parts
are binding and which are illustrative.

### 5. Write the plan

Fill in every section of `PLAN.md`.

- **Steps** have one reading each. Give signatures, schemas, exact names and messages where they matter, and a `Verify:`
  line with a command and its expected result. Order them so the repository works after each.
- **Affected files** lists what changes and also what the plan relies on (`read`). It is fingerprinted at approval, which is
  how a later agent learns that the ground has moved.
- Move anything long (a data model, an API contract, a big table) into its own file and link it. `PLAN.md` should read
  through in one sitting.

Then read it as the implementer, from the top. Wherever you would need to open a file to find something out, or pick between
two readings, fix the plan. You cannot truly forget this conversation, so for work that is large or hard to undo, offer the
user a cold read: a fresh agent given only the folder and the repository, asked to list what it would have to guess. Run `check NAME` and clear what it reports. It catches
omissions, not bad thinking.

### 6. Review with the user

Give the user the path and a short summary: the approach, the decisions you made without asking, and the main risks. Ask
them to review it.

- **Corrections**: rewrite the affected parts so that the document reads as if it had always said that. Don't append
  amendments; contradictory layers are what implementers trip over. Check whether the change reopens a question.
- **A marked change of direction**: run `archive NAME --label OLD-APPROACH --reason "..."` and write a new plan. This keeps
  the old one, with the reason it was dropped, as a record of what not to do. Carry over the facts that still hold. For
  smaller discarded ideas, a line under Rejected directions is enough.
- **Approval**: run `approve NAME --quote "their words"`. This must be a clear yes to the plan, not to a part of it. Any later
  edit to `PLAN.md` needs approval again.

Stop there. Start implementing only if the user asks.

## Implementing

1. Read `STATE.md`, then `PLAN.md`, then what it links.
2. Run `drift NAME`. If files moved, read the changes. If the plan's facts still hold, go on. If they do not, tell the user
   what changed and return to planning; don't improvise a new plan.
3. Run `status NAME in-progress` (with `--note` saying why the plan still holds, if anything moved).
4. Work through the steps in order. After each one's `Verify` passes, tick it under Progress and update Next action. Another
   session may take over at any point, with only this file to go on.
5. If the plan turns out to be wrong, stop at a working state. Small deviations that keep to the decisions go in the Log with
   the reason. Anything that contradicts a decision goes back to the user as a new question.
6. If `STATE.md` says `agentcontext: yes`, correct any cognate the plan names whose code this changed, and mark it verified.
7. Run the plan's Verification section, then `status NAME done`. Report what was verified, and any deviations.
   Use `blocked` or `abandoned`, with `--note`, when that is the truth.
