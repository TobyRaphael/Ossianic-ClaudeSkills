#!/usr/bin/env python3
"""Safe pushing and merge gating for GitHub repositories, on top of `git` and `gh`.

  ghsafe.py doctor                       where gh is, and who it is logged in as
  ghsafe.py status                       this repository: branch, pull request, merge gate
  ghsafe.py ship --title T --body-file F push the branch and open (or find) its pull request
  ghsafe.py gate [OWNER/NAME]            is the default branch gated? add --apply to gate it
  ghsafe.py gate --all                   report on every repository you own (changes nothing)
  ghsafe.py guard install|status|remove  the Claude Code hook that stops Claude merging

Nothing here merges, approves, force-pushes or removes protection.
Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_guard  # noqa: E402

RULESET = "Merge only by pull request"
HOOK_FILE = "github-merge-guard.py"
BIG = 50 * 1024 * 1024
SECRET_NAMES = re.compile(r"(^|/)(\.env(\.(?!example|sample|template)[\w.-]+)?|id_(rsa|ed25519|ecdsa)|\.netrc|"
                          r"[\w.-]*\.(pem|pfx|p12)|credentials\.json|settings\.local\.json)$", re.I)
SECRET_TEXT = (("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
               ("GitHub token", r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{60,})"),
               ("AWS access key", r"\bAKIA[0-9A-Z]{16}\b"),
               ("API key", r"\bsk-(ant-|proj-)?[A-Za-z0-9_-]{32,}"),
               ("Slack token", r"\bxox[abprs]-[A-Za-z0-9-]{20,}"))


def fail(msg: str) -> None:
    raise SystemExit(f"error: {msg}")


def run(cmd: List[str], stdin: Optional[str] = None) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(cmd, input=stdin, capture_output=True, encoding="utf-8", errors="replace")


def git(*args: str, check: bool = False) -> str:
    r = run(["git", "-c", "core.quotepath=off", *args])
    if r.returncode and check:
        fail(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip() if r.returncode == 0 else ""


# -- gh -----------------------------------------------------------------------
def find_gh() -> List[str]:
    """A fresh install is often not yet on the PATH of programs that were already running."""
    override = os.environ.get("GHSAFE_GH")
    if override:
        return [sys.executable, override] if override.endswith(".py") else [override]
    found = shutil.which("gh")
    if found:
        return [found]
    for base in (os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        for sub in ("GitHub CLI/gh.exe", "Programs/GitHub CLI/gh.exe"):
            if base and Path(base, sub).is_file():
                return [str(Path(base, sub))]
    for p in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh", "/usr/bin/gh"):
        if Path(p).is_file():
            return [p]
    fail("gh is not installed. See https://cli.github.com, then run `gh auth login`.")
    return []


def gh(*args: str, stdin: Optional[str] = None) -> str:
    r = run([*find_gh(), *args], stdin)
    if r.returncode:
        fail(f"gh {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def api(path: str, method: str = "GET", body: Any = None) -> Tuple[int, Any]:
    """(0, data) on success, otherwise (HTTP status, message)."""
    extra = ["--input", "-"] if body is not None else []
    r = run([*find_gh(), "api", "-X", method, path, *extra], None if body is None else json.dumps(body))
    try:
        data = json.loads(r.stdout) if r.stdout.strip() else None
    except ValueError:
        data = None
    if r.returncode == 0:
        return 0, data
    m = re.search(r"HTTP (\d{3})", r.stderr)
    message = (data or {}).get("message") if isinstance(data, dict) else None
    return int(m.group(1)) if m else 1, message or r.stderr.strip()


def need(path: str) -> Any:
    status, data = api(path)
    if status:
        fail(f"GitHub {path}: {data}")
    return data


def login() -> str:
    return need("user")["login"]


def remote_repo(remote: str) -> str:
    url = git("remote", "get-url", remote)
    if not url:
        fail(f"this folder has no git remote called {remote}")
    found = merge_guard.here(os.getcwd(), remote)
    if not found:
        fail(f"{remote} is not a GitHub repository: {url}")
    return found


# -- the merge gate -----------------------------------------------------------
def gate_state(repo: str, info: Dict[str, Any]) -> Tuple[str, List[str]]:
    """('gated' | 'open' | 'unavailable', notes) for the default branch."""
    branch, notes = info["default_branch"], []
    have: set = set()
    approvals = 0
    unavailable = False

    status, rules = api(f"repos/{repo}/rules/branches/{branch}")
    unavailable |= status == 403
    bypass: Dict[int, bool] = {}
    for rule in rules if status == 0 else []:
        rid = rule.get("ruleset_id")
        if rid not in bypass:
            s, full = api(f"repos/{repo}/rulesets/{rid}")
            bypass[rid] = s == 0 and bool(full.get("bypass_actors"))
        if bypass[rid]:
            notes.append(f"a ruleset rule ({rule['type']}) has bypass actors, so it is not counted")
            continue
        have.add(rule["type"])
        if rule["type"] == "pull_request":
            approvals = max(approvals, rule.get("parameters", {}).get("required_approving_review_count", 0))

    status, old = api(f"repos/{repo}/branches/{branch}/protection")
    unavailable |= status == 403 and "Upgrade" in str(old)
    if status == 0:
        reviews = old.get("required_pull_request_reviews")
        if reviews and not old.get("enforce_admins", {}).get("enabled"):
            notes.append("branch protection lets admins bypass it, so a push with your login still gets through")
        elif reviews:
            have.add("pull_request")
            approvals = max(approvals, reviews.get("required_approving_review_count", 0))
            if not old.get("allow_force_pushes", {}).get("enabled"):
                have.add("non_fast_forward")
            if not old.get("allow_deletions", {}).get("enabled"):
                have.add("deletion")

    if approvals and info["owner"]["type"] == "User":
        notes.append(f"{approvals} approval(s) required, but GitHub does not let you approve your own pull request; "
                     "unless a second person reviews, you cannot merge PRs opened with your login")
    if info.get("allow_auto_merge"):
        notes.append("auto-merge is on, so a pull request can be set to merge itself")
    missing = {"pull_request", "non_fast_forward", "deletion"} - have
    if "pull_request" in have:
        if missing:
            notes.append("the default branch can still be " + " and ".join(
                {"non_fast_forward": "force-pushed", "deletion": "deleted"}[m] for m in sorted(missing)))
        return "gated", notes
    return ("unavailable" if unavailable else "open"), notes


GATE_TEXT = {"gated": "gated: changes reach the default branch only through a pull request",
             "open": "NOT gated: the default branch accepts direct pushes",
             "unavailable": "cannot be gated on GitHub: private repositories need GitHub Pro (or Team) for this"}


def show_gate(repo: str, info: Dict[str, Any]) -> str:
    state, notes = gate_state(repo, info)
    print(f"{repo} ({info['default_branch']}): {GATE_TEXT[state]}")
    for n in notes:
        print(f"  note: {n}")
    return state


def cmd_gate(a) -> int:
    me = login()
    if a.all:
        if a.apply:
            fail("--apply takes one repository at a time, so that each change is one you asked for")
        page = 1
        while True:
            repos = need(f"user/repos?affiliation=owner&per_page=100&page={page}")
            for r in repos:
                if not r["archived"]:
                    show_gate(r["full_name"], need(f"repos/{r['full_name']}"))
            if len(repos) < 100:
                return 0
            page += 1

    repo = a.repo or remote_repo("origin")
    info = need(f"repos/{repo}")
    state = show_gate(repo, info)
    if not a.apply:
        return 0
    if info["owner"]["login"].lower() != me.lower() and info["owner"]["login"] not in a.allow_owner:
        fail(f"{repo} is not owned by {me}. Its rules are its owner's business; "
             "if this organisation is yours, pass --allow-owner with its name.")
    if not info.get("permissions", {}).get("admin"):
        fail(f"{me} is not an admin of {repo}")
    changed = False
    if info.get("allow_auto_merge"):
        status, msg = api(f"repos/{repo}", "PATCH", {"allow_auto_merge": False})
        if status:
            fail(f"could not turn off auto-merge: {msg}")
        print("turned off auto-merge")
        changed = True
    if state != "gated":
        # A ruleset of its own, so that nothing already configured is overwritten.
        status, msg = api(f"repos/{repo}/rulesets", "POST", {
            "name": RULESET, "target": "branch", "enforcement": "active", "bypass_actors": [],
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "rules": [{"type": "deletion"}, {"type": "non_fast_forward"},
                      {"type": "pull_request", "parameters": {
                          "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False,
                          "require_code_owner_review": False, "require_last_push_approval": False,
                          "required_review_thread_resolution": False}}]})
        if status == 403:
            print(f"GitHub refused: {msg}\nThe local guard still applies. Do not change the repository's visibility "
                  "to get round this unless the user asks.")
            return 2
        if status:
            fail(f"could not create the ruleset: {msg}")
        print(f"added ruleset '{RULESET}'")
        changed = True
    if not changed:
        print("nothing to change")
        return 0
    info = need(f"repos/{repo}")
    return 0 if show_gate(repo, info) == "gated" else 2


# -- shipping -----------------------------------------------------------------
def flagged(remote: str) -> List[str]:
    """Reasons not to publish what the remote does not have yet. Every commit counts, not just the result:
    a secret added and then removed is still pushed."""
    rng = ["HEAD", "--not", f"--remotes={remote}"]
    out = []
    names = git("log", "--diff-filter=AMR", "--name-only", "--pretty=format:", *rng)
    for name in sorted(set(filter(None, names.splitlines()))):
        if SECRET_NAMES.search(name):
            out.append(f"{name}: a file that usually holds secrets")
        size = git("cat-file", "-s", f"HEAD:{name}")
        if size and int(size) > BIG:
            out.append(f"{name}: {int(size) // 1024 // 1024} MB")
    current = ""
    for line in git("log", "-p", "--no-color", "--no-ext-diff", "--pretty=format:", *rng).splitlines():
        if line.startswith("+++ "):
            current = line[6:]
        elif line.startswith("+"):
            for what, pattern in SECRET_TEXT:
                if re.search(pattern, line):
                    out.append(f"{current}: looks like a {what}")
    return sorted(set(out))


def open_pr(repo: str, branch: str, head_owner: str) -> Optional[Dict[str, Any]]:
    prs = json.loads(gh("pr", "list", "--repo", repo, "--head", branch, "--state", "open",
                        "--json", "number,url,baseRefName,headRepositoryOwner,isDraft") or "[]")
    return next((p for p in prs if (p.get("headRepositoryOwner") or {}).get("login", "").lower()
                 == head_owner.lower()), None)


def cmd_ship(a) -> int:
    own = remote_repo(a.remote)
    info = need(f"repos/{own}")
    target, target_info = own, info
    if a.upstream:
        if not info.get("fork"):
            fail(f"{own} is not a fork, so there is no upstream to open the pull request against")
        target = info["parent"]["full_name"]
        target_info = need(f"repos/{target}")
    base = a.base or target_info["default_branch"]

    current = git("symbolic-ref", "--short", "-q", "HEAD")
    if not current:
        fail("HEAD is detached; switch to a branch first")
    branch = a.branch or current
    if branch in (info["default_branch"], base):
        fail(f"{branch} is the branch the pull request merges into. Pass --branch NAME to put these commits "
             "on a new branch and open the pull request from there.")

    git("fetch", "--quiet", "--prune", a.remote, check=True)
    base_ref = f"{a.remote}/{base}"
    if a.upstream:
        git("fetch", "--quiet", target_info["clone_url"], base, check=True)
        base_ref = git("rev-parse", "FETCH_HEAD")
    if not git("rev-parse", "--verify", "-q", base_ref):
        fail(f"{target} has no branch {base} yet. A new repository's first commit goes straight to "
             f"{base}: `git push -u {a.remote} HEAD:{base}`.")
    ahead = int(git("rev-list", "--count", f"{base_ref}..HEAD", check=True))
    if not ahead:
        fail(f"nothing to ship: no commits here that {base} lacks. Uncommitted changes are not pushed.")
    behind = int(git("rev-list", "--count", f"HEAD..{base_ref}", check=True))
    theirs = f"{a.remote}/{branch}"
    known = git("rev-parse", "--verify", "-q", theirs)
    if known and run(["git", "merge-base", "--is-ancestor", theirs, "HEAD"]).returncode:
        fail(f"{theirs} has commits that are not here. Look at them (`git log HEAD..{theirs}`) and bring them in by "
             "merge or rebase. This tool does not force-push.")
    found = flagged(a.remote)
    if found:
        print("Stopped before pushing. Check these:\n  " + "\n  ".join(found))
        if not a.allow_flagged:
            print("If each is safe to publish, and the user agrees, run again with --allow-flagged.")
            return 2

    head_owner = own.split("/")[0]
    existing = open_pr(target, branch, head_owner)
    if not existing and not (a.title and a.body_file):
        fail("no open pull request for this branch yet: pass --title and --body-file")
    if a.body_file and not Path(a.body_file).is_file():
        fail(f"no such file: {a.body_file}")

    dirty = len(git("status", "--porcelain").splitlines())
    print(f"{ahead} commit(s) ahead of {base}, {behind} behind; {branch} -> {target}:{base}")
    for line in git("log", "--oneline", f"{base_ref}..HEAD").splitlines()[:30]:
        print(f"  {line}")
    if dirty:
        print(f"note: {dirty} uncommitted file(s) are NOT included")
    if behind:
        print(f"note: {base} has moved; GitHub will say whether the pull request still merges cleanly")
    if a.dry_run:
        print(f"dry run: would push {branch} and " + (f"update {existing['url']}" if existing else "open a pull request"))
        return 0

    if branch != current:
        git("switch", "-c", branch, check=True)
        print(f"created branch {branch}; {current} still holds the same commits locally")
    push = run(["git", "push", "--set-upstream", a.remote, f"HEAD:refs/heads/{branch}"])
    if push.returncode:
        fail(f"push failed:\n{push.stderr.strip()}")
    if existing:
        print(f"pushed; pull request #{existing['number']} is up to date: {existing['url']}")
        if existing["baseRefName"] != base:
            print(f"note: it merges into {existing['baseRefName']}, not {base}")
    else:
        head = f"{head_owner}:{branch}" if target != own else branch
        url = gh("pr", "create", "--repo", target, "--head", head, "--base", base, "--title", a.title,
                 "--body-file", str(Path(a.body_file).resolve()), *(["--draft"] if a.draft else []))
        print(f"pull request opened: {url.splitlines()[-1]}")
    show_gate(target, target_info)
    print("Merging is the user's step.")
    return 0


# -- status -------------------------------------------------------------------
def cmd_doctor(a) -> int:
    cmd = find_gh()
    print(f"gh: {cmd[-1]}" + ("" if shutil.which("gh") else "  (not on PATH here: call it by this path)"))
    r = run([*cmd, "auth", "status"])
    print((r.stdout + r.stderr).strip())
    return r.returncode


def cmd_status(a) -> int:
    repo = remote_repo("origin")
    info, me = need(f"repos/{repo}"), login()
    current = git("symbolic-ref", "--short", "-q", "HEAD") or "(detached)"
    mine = info["owner"]["login"].lower() == me.lower()
    print(f"{repo}: {'yours' if mine else 'not yours'}, {'private' if info['private'] else 'public'}"
          + (f", fork of {info['parent']['full_name']}" if info.get("fork") else ""))
    print(f"branch {current}, default {info['default_branch']}, "
          f"{len(git('status', '--porcelain').splitlines())} uncommitted file(s)")
    pr = open_pr(repo, current, repo.split("/")[0])
    print(f"pull request: #{pr['number']} into {pr['baseRefName']}: {pr['url']}" if pr else "pull request: none open")
    show_gate(repo, info)
    return 0


# -- the local guard ----------------------------------------------------------
def settings_paths() -> Tuple[Path, Path, Path]:
    home = merge_guard.config_dir()
    return home / "settings.json", home / "hooks" / HOOK_FILE, home / "github-merge-guard.json"


def load_json(p: Path) -> Dict[str, Any]:
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        fail(f"{p} is not valid JSON ({e}); fix it first, nothing was changed")
    return {}


def write_text(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def ours(entry: Dict[str, Any]) -> bool:
    return any(HOOK_FILE in h.get("command", "") for h in entry.get("hooks", []))


def save_settings(path: Path, data: Dict[str, Any]) -> None:
    if path.exists():
        backup = path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copy2(path, backup)
        print(f"previous settings kept at {backup}")
    write_text(path, json.dumps(data, indent=2) + "\n")


def cmd_guard(a) -> int:
    settings, hook, config = settings_paths()
    data = load_json(settings)
    entries = data.get("hooks", {}).get("PreToolUse", [])
    installed = any(ours(e) for e in entries)
    source = Path(merge_guard.__file__).read_text(encoding="utf-8")

    if a.action == "status":
        if not (installed and hook.is_file()):
            print("guard: not installed, so nothing here stops Claude merging")
            return 1
        stale = hook.read_text(encoding="utf-8") != source
        print(f"guard: installed, for repositories owned by {', '.join(load_json(config).get('owners', [])) or 'anyone'}"
              + ("\nthe installed copy is out of date: run `guard install` again" if stale else ""))
        return 0

    if a.action == "remove":
        if installed:
            data["hooks"]["PreToolUse"] = [e for e in entries if not ours(e)]
            if not data["hooks"]["PreToolUse"]:
                del data["hooks"]["PreToolUse"]
            if not data["hooks"]:
                del data["hooks"]
            save_settings(settings, data)
        for p in (hook, config):
            if p.exists():
                p.unlink()
        print("guard removed")
        return 0

    names = list(dict.fromkeys(load_json(config).get("owners", []) + (a.owner or [])))
    if not a.owner:
        me = login()
        names = list(dict.fromkeys(names + [me]))
    write_text(hook, source)
    write_text(config, json.dumps({"owners": names}, indent=1) + "\n")
    command = f'"{Path(sys.executable).as_posix()}" "{hook.resolve().as_posix()}"'
    entry = {"matcher": "Bash|PowerShell|mcp__.*(merge_pull_request|enable_auto_merge)",
             "hooks": [{"type": "command", "command": command, "timeout": 30}]}
    if entry not in entries:
        data.setdefault("hooks", {})["PreToolUse"] = [e for e in entries if not ours(e)] + [entry]
        save_settings(settings, data)
    print(f"guard installed in {settings}: Claude cannot merge, approve or push to the default branch "
          f"of repositories owned by {', '.join(names)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("ship")
    p.add_argument("--title")
    p.add_argument("--body-file")
    p.add_argument("--branch", help="push to this branch, creating it here if you are on another")
    p.add_argument("--base", help="branch to merge into (default: the repository's default branch)")
    p.add_argument("--remote", default="origin")
    p.add_argument("--upstream", action="store_true", help="from a fork, open the pull request on the parent")
    p.add_argument("--draft", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--allow-flagged", action="store_true")
    p.set_defaults(fn=cmd_ship)
    p = sub.add_parser("gate")
    p.add_argument("repo", nargs="?")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--all", action="store_true")
    p.add_argument("--allow-owner", action="append", default=[])
    p.set_defaults(fn=cmd_gate)
    p = sub.add_parser("guard")
    p.add_argument("action", choices=("install", "status", "remove"))
    p.add_argument("--owner", action="append", help="account or organisation to guard (default: your login)")
    p.set_defaults(fn=cmd_guard)
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
