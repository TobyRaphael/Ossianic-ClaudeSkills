#!/usr/bin/env python3
"""agentflow ledger. All workflow state lives in ledger.json beside this file,
so every agent can be thrown away and replaced. Standard library only.

  add [--parent T1] [--check CMD]   new task, request text on stdin
  next                              what the secretary must do now
  brief ID                          start work: everything a fresh engineer needs
  check ID CMD                      set the command that proves the task works
  handover ID                       save progress (stdin) and release the task
  done ID                           run the check, then close (summary on stdin)
  block ID                          needs the user (question on stdin)
  tell ID                           add words from the user (stdin), reopen task
  status                            one line per task
  run [REQUEST]                     be the secretary without a model: loop over
                                    next, start engineers, ask the user (opencode)
"""
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.path.join(ROOT, "ledger.json")
# Shown to agents, so it must be the exact command they are allowed to run.
AF = os.environ.get("AGENTFLOW_CMD", "python3 .agentflow/af.py")

# Character limits. About 3.5 characters per token, so a brief stays near 2k tokens.
MAX_REQUEST = 4000
MAX_HANDOVER = 2500
MAX_SUMMARY = 1200
MAX_RUNS = int(os.environ.get("AGENTFLOW_MAX_RUNS", "6"))
CHECK_TIMEOUT = int(os.environ.get("AGENTFLOW_CHECK_TIMEOUT", "600"))
OPEN = ("todo", "active", "waiting", "blocked")


def load():
    if not os.path.exists(LEDGER):
        return {"count": 0, "tasks": {}}
    with open(LEDGER, encoding="utf-8") as f:
        return json.load(f)


def save(led):
    tmp = LEDGER + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(led, f, indent=1, ensure_ascii=False)
    os.replace(tmp, LEDGER)


def die(msg):
    print("ERROR: " + msg)
    sys.exit(1)


def stdin_text(what):
    text = "" if sys.stdin.isatty() else sys.stdin.read().strip()
    if not text:
        die(f"no {what} on stdin. Pipe it in with a heredoc: <<'EOF' ... EOF")
    return text


def clip(text, limit):
    """Cut rather than reject: an agent on its last step has no turn left to retry."""
    if len(text) <= limit:
        return text, ""
    return text[:limit] + " [cut]", f" (only the first {limit} characters were kept)"


def get(led, tid):
    task = led["tasks"].get(tid.upper())
    if not task:
        die(f"no task {tid}. Known: {', '.join(led['tasks']) or 'none'}")
    return task


def children(led, tid):
    return [t for t in led["tasks"].values() if t["parent"] == tid]


def check_shell():
    """Agents write checks, and heredocs, in POSIX shell. On Windows use Git's bash if there is one, not cmd.
    A bare "bash" there is often WSL, which sees a different machine."""
    git = shutil.which("git") if os.name == "nt" else None
    if git:
        for up in (os.path.dirname(os.path.dirname(git)), os.path.dirname(os.path.dirname(os.path.dirname(git)))):
            bash = os.path.join(up, "bin", "bash.exe")
            if os.path.exists(bash):
                return [bash, "-c"]
    return None


def run_check(cmd):
    """True or False for pass or fail, None if it is not a command at all."""
    try:
        bash = check_shell()
        p = subprocess.run(bash + [cmd] if bash else cmd, shell=not bash, cwd=os.path.dirname(ROOT), text=True, errors="replace",
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=CHECK_TIMEOUT)
        if p.returncode in (127, 9009):  # "command not found": POSIX shells, cmd
            return None, p.stdout[-300:].strip()
        return p.returncode == 0, p.stdout[-1500:].strip()
    except subprocess.TimeoutExpired:
        return False, f"timed out after {CHECK_TIMEOUT}s"


def close(led, task, summary):
    """Mark done, then settle the parent once its last part is finished."""
    task.update(state="done", summary=summary, reported=False)
    parent = led["tasks"].get(task["parent"] or "")
    if not parent or any(c["state"] in OPEN for c in children(led, parent["id"])):
        return
    parts = "All parts are done: " + ", ".join(c["id"] for c in children(led, parent["id"])) + "."
    if parent["check"]:
        ok, out = run_check(parent["check"])
        if not ok:
            parent.update(state="todo", handover="NEXT: " + parts + " But the overall check fails; fix it.\n" + out)
            return
    close(led, parent, parts)


def cmd_add(led, args):
    parent = check = None
    while args:
        flag = args.pop(0)
        if flag not in ("--parent", "--check") or not args:
            die("usage: add [--parent ID] [--check CMD], request on stdin")
        value = args.pop(0)
        if flag == "--parent":
            parent = get(led, value)
        else:
            check = value
            if run_check(check)[0] is None:
                die(f"--check must be a shell command that runs here, not a description: {check}")
    request, note = clip(stdin_text("request"), MAX_REQUEST)
    if parent and parent["parent"]:
        die(f"{parent['id']} is already a part of {parent['parent']}. Add to {parent['parent']} instead")
    led["count"] += 1
    tid = f"T{led['count']}"
    led["tasks"][tid] = {"id": tid, "parent": parent and parent["id"], "state": "todo", "request": request,
                         "check": check, "runs": 0, "handover": "", "summary": "", "question": "",
                         "told": [], "reported": False}
    if parent:
        parent["state"] = "waiting"
    save(led)
    print(f"{tid} added{note}")


def cmd_next(led, args):
    out = []
    for t in led["tasks"].values():
        if t["state"] == "done" and not t["reported"]:
            t["reported"] = True
            if not t["parent"]:
                proof = "check passed" if t["check"] else "NOT VERIFIED, no check was set"
                out.append(f"FINISHED {t['id']} ({proof}): {t['summary']}")
    # "active" is set by brief, so it means an engineer started and died without a handover.
    ready = [t for t in led["tasks"].values() if t["state"] == "active"] or \
            [t for t in led["tasks"].values() if t["state"] == "todo"]
    launch = None
    for t in ready:
        if t["runs"] >= MAX_RUNS:
            t["state"] = "blocked"
            t["question"] = (f"{t['runs']} engineers have worked on this without finishing. "
                             f"Continue, change the request, or drop it? Last handover: {t['handover'][:400] or 'none'}")
            continue
        if t["state"] == "active":
            t["handover"] = (t["handover"].split("[warning]")[0].rstrip() + "\n[warning] The last engineer stopped without a "
                             "handover. Files may be half changed: look at git diff first.").strip()
            t["state"] = "todo"
        launch = t
        break
    for t in led["tasks"].values():
        if t["state"] == "blocked":
            out.append(f"ASK USER about {t['id']}: {t['question']}")
    if launch:
        out.append("LAUNCH: your next action is to start a new af-engineer subagent (not a bash command). "
                   f"Its prompt is exactly: Task {launch['id']}. First run: {AF} brief {launch['id']}")
    elif not any("ASK USER" in line for line in out):
        out.append("IDLE: no open tasks. Report to the user and stop.")
    else:
        out.append("STOP: wait for the user's answer.")
    save(led)
    print("\n".join(out))


def cmd_brief(led, args):
    """Reading the brief is what starts a run: a secretary that only repeats next uses none up."""
    t = get(led, args[0])
    if t["state"] == "todo":
        t["state"] = "active"
        t["runs"] += 1
        save(led)
    out = [f"TASK {t['id']} (engineer run {t['runs']} of {MAX_RUNS}, state {t['state']})"]
    if t["parent"]:
        p = led["tasks"][t["parent"]]
        out.append(f"PART OF {p['id']}: {p['request'][:600]}")
        done = [c for c in children(led, p["id"]) if c["state"] == "done"]
        out += [f"ALREADY DONE {c['id']}: {c['summary'][:250]}" for c in done[-4:]]
    out.append("REQUEST:\n" + t["request"])
    if t["told"]:
        out.append("USER ADDED:\n" + "\n".join(t["told"][-3:]))
    out.append("CHECK: " + (t["check"] or f"none yet. Set one: {AF} check {t['id']} 'command'"))
    out.append("HANDOVER FROM LAST ENGINEER:\n" + (t["handover"] or "none, you are the first"))
    print("\n".join(out))


def cmd_check(led, args):
    if len(args) < 2:
        die("usage: check ID 'command'")
    task, cmd = get(led, args[0]), " ".join(args[1:])
    ok, out = run_check(cmd)
    if ok is None:
        die(f"the check must be a shell command that runs here, not a description. {out}")
    task["check"] = cmd
    save(led)
    print("check set. " + ("It passes ALREADY: if work is still missing, it does not test that work" if ok
                           else "It fails now, as it should until the work is done"))


def cmd_handover(led, args):
    t = get(led, args[0])
    if t["state"] == "done":
        die(f"{t['id']} is already done")
    t["handover"], note = clip(stdin_text("handover"), MAX_HANDOVER)
    if t["state"] != "waiting":
        t["state"] = "todo"
    save(led)
    print(f"handover saved{note}. Now stop: reply with one line, HANDOVER {t['id']}")


def cmd_done(led, args):
    t = get(led, args[0])
    summary, note = clip(stdin_text("summary"), MAX_SUMMARY)
    if any(c["state"] in OPEN for c in children(led, t["id"])):
        die(f"{t['id']} still has open parts")
    if t["check"]:
        ok, out = run_check(t["check"])
        if not ok:
            print(f"NOT DONE. The check failed: {t['check']}\n{out}\nFix it, or save a handover.")
            sys.exit(1)
    close(led, t, summary)
    save(led)
    print(f"{t['id']} closed{note}. Now stop: reply with one line, DONE {t['id']}")


def cmd_block(led, args):
    t = get(led, args[0])
    t["question"], note = clip(stdin_text("question"), MAX_SUMMARY)
    t["state"] = "blocked"
    save(led)
    print(f"{t['id']} blocked{note}. Now stop: reply with one line, BLOCKED {t['id']}")


def cmd_tell(led, args):
    t = get(led, args[0])
    text, note = clip(stdin_text("message"), MAX_REQUEST)
    if t["question"]:
        text = f"(asked: {t['question'][:300]}) {text}"
    t["told"].append(text)
    t.update(question="", runs=0, reported=False)
    if t["state"] != "waiting":
        t["state"] = "todo"
    parent = led["tasks"].get(t["parent"] or "")
    if parent and parent["state"] == "done":
        parent["state"] = "waiting"
    save(led)
    print(f"{t['id']} updated{note}")


def cmd_status(led, args):
    if not led["tasks"]:
        print("no tasks")
    hidden = [t for t in led["tasks"].values() if t["state"] == "done"][:-5]
    if hidden:
        print(f"({len(hidden)} older finished tasks not shown)")
    for t in led["tasks"].values():
        if t not in hidden:
            title = t["request"].split("\n")[0][:80]
            print(f"{'  ' if t['parent'] else ''}{t['id']} {t['state']} runs={t['runs']} {title}")


def cmd_run(led, args):
    """The secretary's job is mechanical, so code can do it: no window used, no words changed."""
    exe = shutil.which(os.environ.get("AGENTFLOW_OPENCODE", "opencode")) or die("opencode is not on PATH")

    def step(*argv, text=None):
        p = subprocess.run([sys.executable, os.path.abspath(__file__), *argv], input=text or "",
                           stdout=subprocess.PIPE, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        return p.stdout.strip()

    if args:
        print(step("add", text=" ".join(args)))
    idle_starts = 0
    while True:
        out = step("next")
        for line in out.split("\n"):
            if not line.startswith("LAUNCH"):
                print(line, flush=True)
        if "\nLAUNCH" in "\n" + out:
            prompt = out.split("exactly: ", 1)[1]
            tid = prompt.split()[1].rstrip(".")
            before = load()["tasks"][tid]["runs"]
            print(f"--- engineer on {tid}", flush=True)
            subprocess.run([exe, "run", "--agent", "af-engineer", prompt], cwd=os.path.dirname(ROOT),
                           stdin=subprocess.DEVNULL)
            # An engineer that never read its brief means opencode or the server is broken.
            idle_starts = idle_starts + 1 if load()["tasks"][tid]["runs"] == before else 0
            if idle_starts == 3:
                die("3 engineers in a row did not start. Check opencode and the model server")
            continue
        blocked = [t["id"] for t in load()["tasks"].values() if t["state"] == "blocked"]
        if not blocked or not sys.stdin.isatty():
            return
        answer = input(f"Your answer for {blocked[0]} (empty to stop): ").strip()
        if not answer:
            return
        print(step("tell", blocked[0], text=answer))


def main():
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    command = globals().get("cmd_" + args[0]) if args else None
    if not command:
        print(__doc__)
        sys.exit(0 if not args or args[0] in ("help", "-h", "--help") else 1)
    if args[0] not in ("add", "next", "status", "run") and len(args) < 2:
        die(f"{args[0]} needs a task ID")
    command(load(), args[1:])


if __name__ == "__main__":
    main()
