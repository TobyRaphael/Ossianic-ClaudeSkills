#!/usr/bin/env python3
"""Install agentflow into a project.

  python3 install.py --target opencode --project /path/to/repo
  python3 install.py --target claude   --project /path/to/repo

Run again to change settings. The ledger is never touched. Removing the files
listed at the end uninstalls it.
"""
import argparse
import json
import os
import re

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROLES = {
    "secretary": "agentflow secretary. Takes requests, keeps the ledger, launches engineers.",
    "engineer": "agentflow engineer. Progresses one ledger task in a few steps, then hands over. Launched by af-secretary only.",
    "grunt": "agentflow grunt. Carries out one exact order and reports. Launched by af-engineer only.",
}
# Nudges, not a sandbox: they catch a model that forgets its role.
ENGINEER_DENY = ["sed -i*", "rm *", "mv *", "cp *", "tee *", "git commit*", "git checkout*", "git reset*",
                 "git restore*", "git stash*", "git push*"]
GRUNT_DENY = ["rm -rf*", "git commit*", "git checkout*", "git reset*", "git restore*", "git stash*", "git push*"]


def read(*parts):
    with open(os.path.join(SKILL, *parts), encoding="utf-8") as f:
        return f.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            if f.read() != text:
                print("Replacing a different version of " + path)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path


def opencode_meta(role, a, af):
    deny_all = {"*": "deny"}
    meta = {"description": ROLES[role]}
    if role == "secretary":
        meta["mode"] = "primary"
        perm = {"*": "deny", "bash": {"*": "deny", af + "*": "allow"}, "task": {"*": "deny", "af-engineer": "allow"}}
    elif role == "engineer":
        meta["mode"] = "all"  # not "subagent": af.py run starts engineers directly
        perm = {"*": "deny", "read": "allow", "grep": "allow", "glob": "allow",
                "bash": {"*": "allow", **{p: "deny" for p in ENGINEER_DENY}},
                "task": {**deny_all, "af-grunt": "allow"}}
    else:
        meta.update(mode="subagent", hidden=True)
        perm = {"*": "deny", "read": "allow", "edit": "allow",
                "bash": {"*": "allow", **{p: "deny" for p in GRUNT_DENY}}}
    if a.models.get(role):
        meta["model"] = a.models[role]
    if a.profile == "local":
        # Passed straight through to llama-server. Only the engineer has anything to think about.
        if role == "engineer":
            meta["chat_template_kwargs"] = {"enable_thinking": a.think > 0}
            meta["thinking_budget_tokens"] = a.think
        else:
            meta["chat_template_kwargs"] = {"enable_thinking": False}
    meta["permission"] = perm
    return meta


def claude_meta(role, a, af):
    meta = {"name": "af-" + role, "description": ROLES[role]}
    if role == "secretary":
        meta["tools"] = "Bash, Agent(af-engineer)"
    elif role == "engineer":
        # Claude Code stops dead at maxTurns, so leave spare turns beyond the number the prompt states.
        meta.update(tools="Read, Grep, Glob, Bash, Agent", maxTurns=a.steps + 4)
    else:
        meta.update(tools="Read, Edit, Write, Bash", maxTurns=a.grunt_steps + 2, omitClaudeMd=True)
    meta["model"] = a.models.get(role) or {"secretary": "haiku", "engineer": "inherit", "grunt": "haiku"}[role]
    return meta


def frontmatter(meta):
    # JSON values are valid YAML, which avoids quoting mistakes.
    return "---\n" + "".join(f"{k}: {json.dumps(v)}\n" for k, v in meta.items()) + "---\n"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", choices=["opencode", "claude"], required=True)
    p.add_argument("--project", default=".")
    p.add_argument("--profile", choices=["local", "flagship"],
                   help="local (default for opencode): one grunt at a time, llama.cpp thinking settings")
    p.add_argument("--steps", type=int, default=12, help="engineer steps (default 12)")
    p.add_argument("--grunt-steps", type=int, default=8)
    p.add_argument("--think", type=int, default=1024, help="engineer thinking tokens per step, local profile (default 1024, 0 = off)")
    for role in ROLES:
        p.add_argument(f"--{role}-model", help="default: the session model (claude: haiku for secretary and grunt)")
    a = p.parse_args()
    a.profile = a.profile or ("local" if a.target == "opencode" else "flagship")
    a.models = {r: getattr(a, r + "_model") for r in ROLES}
    if a.steps < 6:
        p.error("--steps below 6 leaves no room to work between reading the brief and handing over")
    project = os.path.abspath(a.project)
    if not os.path.isdir(project):
        p.error(f"no such folder: {project}")

    af = ("python" if os.name == "nt" else "python3") + " .agentflow/af.py"
    fill = {
        "AF": af, "ENGINEER": "af-engineer", "GRUNT": "af-grunt", "ENGINEER_STEPS": str(a.steps), "GRUNT_STEPS": str(a.grunt_steps),
        "ENGINEER_ORDERS": str(max(2, (a.steps - 4) // 2)),
        "AF_JSON": json.dumps(af), "TRIM": "true" if a.profile == "local" else "false",
        "PARALLEL": "Send one order at a time and wait for its report." if a.profile == "local" else
                    "Orders that touch different files and do not depend on each other can go in the same step.",
    }
    def render(text):
        return re.sub(r"\{\{(\w+)\}\}", lambda m: fill[m.group(1)], text)

    home = os.path.join(project, ".agentflow")
    script = read("scripts", "af.py").replace('"python3 .agentflow/af.py"', json.dumps(af))
    done = [write(os.path.join(home, "af.py"), script), write(os.path.join(home, ".gitignore"), "*\n")]

    base = os.path.join(project, ".opencode" if a.target == "opencode" else ".claude")
    meta = opencode_meta if a.target == "opencode" else claude_meta
    for role in ROLES:
        body = render(read("assets", "agents", role + ".md"))
        done.append(write(os.path.join(base, "agents", f"af-{role}.md"), frontmatter(meta(role, a, af)) + "\n" + body))
    if a.target == "opencode":
        done.append(write(os.path.join(base, "plugins", "agentflow.js"), render(read("assets", "opencode", "agentflow.js"))))

    print("Installed:\n  " + "\n  ".join(os.path.relpath(f, project) for f in done))
    if a.target == "opencode":
        print(f'\nHand over work with: {af} run "what you want done"')
    print("\nOr chat with a secretary: " + ("opencode --agent af-secretary" if a.target == "opencode"
                                 else "claude --agent af-secretary"))


if __name__ == "__main__":
    main()
