#!/usr/bin/env python3
"""Claude Code PreToolUse hook: leave merging to the person, in repositories they own.

Refuses, for a repository whose owner is listed in github-merge-guard.json (beside the
Claude settings): merging or approving a pull request, pushing to the default branch,
and loosening branch protection. Anything else is left to the normal permission rules.

This is a guard against an agent's ordinary habits, not a security boundary: a command
hidden in a script file gets past it. The rules on GitHub are the other half.

It is self-contained because `ghsafe.py guard install` copies it out of the skill.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

ADVICE = (" Merging is the user's decision: give them the pull request link so they can click merge, or they can run "
          "`gh pr merge` themselves (in Claude Code, prefixed with `!`). Do not look for another way to do it.")
SHELLS = {"bash", "sh", "zsh", "pwsh", "powershell", "cmd"}
WRAPPERS = {"sudo", "env", "command", "nohup", "time", "exec", "call", "xargs", "then", "do", "else", "if", "!", "{", "}"}
GRAPHQL = re.compile(r"\b(mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest|mergeBranch|updateRefs?|"
                     r"createCommitOnBranch|addPullRequestReview|submitPullRequestReview|"
                     r"(update|delete)BranchProtectionRule|(update|delete)RepositoryRuleset)\b")


def config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def owners() -> List[str]:
    try:
        data = json.loads((config_dir() / "github-merge-guard.json").read_text(encoding="utf-8"))
        return [o.lower() for o in data["owners"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def git(cwd: str, *args: str) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def slug(text: str) -> Optional[str]:
    """OWNER/NAME from a remote URL, a web URL, an API path or a --repo value."""
    m = re.search(r"(?:github\.com[:/](?:repos/)?|^/?repos/)([\w.-]+)/([\w.-]+)", text) or \
        re.fullmatch(r"(?:[\w.-]+\.[a-z]+/)?([\w-]+)/([\w.-]+)", text)
    return f"{m.group(1)}/{re.sub(r'.git$', '', m.group(2))}" if m else None


# -- reading the command ------------------------------------------------------
def strip_documents(text: str) -> str:
    """Drop heredoc and here-string bodies: they are data, unless a shell reads them."""
    text = re.sub(r"@(['\"])[ \t]*\r?\n.*?\r?\n\1@", "''", text, flags=re.S)
    out, until = [], ""
    for line in text.splitlines():
        if until:
            until = "" if line.strip() == until else until
            continue
        out.append(line)
        m = re.search(r"(?<!<)<<-?\s*(['\"]?)(\w+)\1", line)
        if m and not re.search(r"\b(bash|sh|zsh|pwsh|powershell)\b[^|;&]*<<", line):
            until = m.group(2)
    return "\n".join(out)


def segments(text: str) -> List[List[str]]:
    """Split into simple commands, each a list of words. Backslashes are kept, for Windows paths."""
    text = re.sub(r"[\\`]\r?\n", " ", strip_documents(text))
    out: List[List[str]] = [[]]
    word, quote, started = "", "", False
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == quote:
                quote = ""
            elif c == "\\" and quote == '"' and text[i + 1:i + 2] == '"':
                word, i = word + '"', i + 1
            else:
                word += c
        elif c == "#" and not started and not word:
            while i + 1 < len(text) and text[i + 1] != "\n":
                i += 1
        elif c in "'\"":
            quote, started = c, True
        elif c in " \t\r\n;&|()`" or (c == "$" and text[i + 1:i + 2] == "("):
            if word or started:
                out[-1].append(word)
                word, started = "", False
            if c not in " \t":
                out.append([])
        else:
            word += c
        i += 1
    if word or started:
        out[-1].append(word)
    return [s for s in out if s]


def program(word: str) -> str:
    return re.sub(r"\.(exe|cmd|bat)$", "", re.split(r"[\\/]", word)[-1].lower())


def option(words: List[str], *names: str) -> Optional[str]:
    for i, w in enumerate(words):
        for n in names:
            if w == n:
                return words[i + 1] if i + 1 < len(words) else ""
            if w.startswith(n + "="):
                return w[len(n) + 1:]
            if len(n) == 2 and w.startswith(n) and len(w) > 2:
                return w[2:]
    return None


# -- judging ------------------------------------------------------------------
class Finding:
    def __init__(self, what: str, repo: Optional[str]):
        self.what, self.repo = what, repo


def here(cwd: str, remote: str = "origin") -> Optional[str]:
    """The GitHub repository behind a remote, whether or not a URL rewrite is what names it."""
    for url in (git(cwd, "remote", "get-url", remote), git(cwd, "config", f"remote.{remote}.url")):
        found = slug(url) if "github" in url else None
        if found:
            return found
    return None


def gh_finding(args: List[str], cwd: str, moved: bool) -> Optional[Finding]:
    named = option(args, "-R", "--repo")
    url = next((slug(a) for a in args if re.search(r"github\.com/.+/pull/\d+", a)), None)
    repo = url or (slug(named) if named else None if moved else here(cwd))
    plain, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in ("-R", "--repo"):
            skip = True
        elif not a.startswith("-"):
            plain.append(a)
    if plain[:2] == ["pr", "merge"]:
        return Finding("merge a pull request", repo)
    if plain[:2] == ["pr", "review"] and any(a in ("-a", "--approve") for a in args):
        return Finding("approve a pull request", repo)
    if plain[:2] == ["repo", "edit"] and any(a.startswith("--enable-auto-merge") for a in args):
        return Finding("turn on auto-merge", slug(plain[2]) if len(plain) > 2 else repo)
    if plain[:1] == ["api"]:
        return api_finding(args, repo)
    return None


def api_finding(args: List[str], repo: Optional[str]) -> Optional[Finding]:
    joined = " ".join(args)
    if "graphql" in args:
        m = GRAPHQL.search(joined)
        return Finding(f"run the {m.group(1)} mutation", None) if m else None
    path = next((a for a in args if re.search(r"(^|/)repos/", a)), "")
    method = (option(args, "-X", "--method") or "").upper()
    if not method:
        has_body = any(re.match(r"(-f|-F|--field|--raw-field|--input)", a) for a in args)
        method = "POST" if has_body else "GET"
    if not path or method == "GET":
        return None
    if "{owner}" not in path:
        repo = slug(path[path.index("repos/"):]) or repo
    for pattern, what in ((r"/pulls/\d+/merge\b", "merge a pull request"), (r"/merges\b", "merge branches"),
                          (r"/pulls/\d+/reviews\b", "review a pull request through the API"),
                          (r"/git/refs/heads/(main|master)\b", "move the default branch"),
                          (r"/(protection|rulesets)\b", "change branch protection")):
        if re.search(pattern, path):
            return Finding(what, repo)
    if re.search(r"allow_auto_merge=true", joined):
        return Finding("turn on auto-merge", repo)
    return None


def push_finding(args: List[str], cwd: str, moved: bool) -> Optional[Finding]:
    words, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in ("-o", "--push-option", "--receive-pack", "--exec"):
            skip = True
        elif not a.startswith("-"):
            words.append(a)
    if "--dry-run" in args or "-n" in args:
        return None
    current = git(cwd, "symbolic-ref", "--short", "-q", "HEAD")
    remote = words[0] if words else git(cwd, "config", f"branch.{current}.remote") or "origin"
    head = git(cwd, "symbolic-ref", "--short", "-q", f"refs/remotes/{remote}/HEAD")
    protected = {head.split("/", 1)[1]} if "/" in head else {"main", "master"}
    repo = slug(remote) if re.search(r"[/:]", remote) else None if moved else here(cwd, remote)
    if "--all" in args or "--mirror" in args:
        return Finding("push every branch, the default one included", repo)
    targets = []
    for spec in words[1:]:
        dst = spec.lstrip("+").split(":")[-1]
        targets.append(current if dst in ("HEAD", "@") else re.sub(r"^refs/heads/", "", dst))
    if not words[1:]:
        merge = git(cwd, "config", f"branch.{current}.merge")
        upstream = git(cwd, "config", "push.default") in ("upstream", "tracking")
        targets = [re.sub(r"^refs/heads/", "", merge) if upstream and merge else current]
    for t in targets:
        # A default branch the remote does not have yet is a new repository's first push.
        if t in protected and (moved or git(cwd, "rev-parse", "--verify", "-q", f"refs/remotes/{remote}/{t}")):
            return Finding(f"push straight to {t}", repo)
    return None


def findings(command: str, cwd: str, depth: int = 0) -> List[Finding]:
    out: List[Finding] = []
    moved = False
    for words in segments(command):
        while words:
            if words[0].lower() in WRAPPERS or re.match(r"[A-Za-z_]\w*=", words[0]):
                words = words[1:]
            elif words[0].startswith("$") and words[1:2] == ["="]:  # PowerShell: $out = gh ...
                words = words[2:]
            else:
                break
        if not words:
            continue
        name, args = program(words[0]), words[1:]
        if name in ("cd", "pushd", "set-location", "sl", "chdir", "push-location"):
            moved = True
            continue
        if name in SHELLS or name in ("eval", "invoke-expression", "iex"):
            if depth < 3:
                for a in args:
                    if " " in a:
                        out += findings(a, cwd, depth + 1)
            continue
        found = None
        # `$gh pr merge` and `& $env:GH pr merge` are the same thing by another name.
        if name == "gh" or (words[0].startswith("$") and args[:1] in (["pr"], ["api"])):
            found = gh_finding(args, cwd, moved)
        elif name == "git":
            where, inside, rest = cwd, moved, args
            while rest and rest[0].startswith("-"):
                if rest[0] == "-C" and len(rest) > 1:
                    where, inside = os.path.join(where, rest[1]), False
                rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
            if rest[:1] == ["push"]:
                found = push_finding(rest[1:], where, inside)
        elif name in ("curl", "wget", "irm", "iwr", "invoke-restmethod", "invoke-webrequest"):
            joined = " ".join(args)
            url = next((a for a in args if "api.github.com" in a), "")
            if url and re.search(r"/pulls/\d+/(merge|reviews)\b|/merges\b|/(protection|rulesets)\b|/graphql\b", url) \
                    and re.search(r"(?i)(^|\s)(-X|--request|-Method)[\s=]*(PUT|POST|PATCH|DELETE)\b|(^|\s)(-d|--data\S*|--method=\S+)\b", joined):
                found = Finding("change a pull request or protection through the API", slug(url))
        if found:
            out.append(found)
    return out


def reason(tool: str, tool_input: dict, cwd: str) -> Optional[str]:
    mine = owners()
    if tool.startswith("mcp__"):
        if not re.search(r"merge_pull_request|enable_auto_merge", tool):
            return None
        owner = str(tool_input.get("owner", ""))
        found = [Finding("merge a pull request", f"{owner}/{tool_input.get('repo', '')}" if owner else None)]
    else:
        found = findings(str(tool_input.get("command", "")), cwd)
    for f in found:
        # An unknown repository, or no list of owners, counts as the user's own.
        if not mine or not f.repo or f.repo.split("/")[0].lower() in mine:
            return f"Refused: this would {f.what} in {f.repo or 'a repository that could not be identified'}." + ADVICE
    return None


def main() -> int:
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        event = json.loads(raw)
        why = reason(event.get("tool_name", ""), event.get("tool_input") or {}, event.get("cwd") or os.getcwd())
    except Exception as e:  # a broken guard must not wave a merge through, nor block everything else
        risky = re.search(r"pr\s+merge|git\s+push|merge_pull_request", raw)
        why = f"Refused: the merge guard could not read this command ({type(e).__name__})." + ADVICE if risky else None
    if why:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": why}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
