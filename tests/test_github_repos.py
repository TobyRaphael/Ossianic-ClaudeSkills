import json
import os
import subprocess
import sys
import unittest

from helpers import REPO, Sandbox

SCRIPTS = REPO / "skills" / "github-repos" / "scripts"
GHSAFE = SCRIPTS / "ghsafe.py"
GUARD = SCRIPTS / "merge_guard.py"

# Stands in for gh: logs each call and answers from state.json beside it.
FAKE = r'''
import json, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
state = json.loads((here / "state.json").read_text())
body = sys.stdin.read() if "--input" in args else ""
with open(here / "calls.log", "a") as f:
    f.write(json.dumps(args + [body]) + "\n")
def out(x):
    print(json.dumps(x)); sys.exit(0)
def err(code, msg):
    print(json.dumps({"message": msg})); print(f"gh: {msg} (HTTP {code})", file=sys.stderr); sys.exit(1)
if args[:2] == ["pr", "list"]:
    out(state.get("prs", []))
if args[:2] == ["pr", "create"]:
    print("https://github.com/me/app/pull/7"); sys.exit(0)
method, path = args[2], args[3]
if path == "user":
    out({"login": "me"})
if path.endswith("/protection"):
    err(404, "Branch not protected")
if "/rules/branches/" in path:
    if state.get("plan") == "free":
        err(403, "Upgrade to GitHub Pro")
    out([{"type": t, "ruleset_id": 1, "parameters": {}} for t in state.get("rules", [])])
if path.endswith("/rulesets/1"):
    out({"bypass_actors": state.get("bypass", [])})
if path.endswith("/rulesets") and method == "POST":
    if state.get("plan") == "free":
        err(403, "Upgrade to GitHub Pro")
    state["rules"] = [r["type"] for r in json.loads(body)["rules"]]
    (here / "state.json").write_text(json.dumps(state)); out({"id": 1})
if method == "PATCH":
    state["auto"] = False
    (here / "state.json").write_text(json.dumps(state)); out({})
if path.startswith("repos/"):
    owner, name = path.split("/")[1:3]
    out({"default_branch": "main", "private": True, "fork": False, "owner": {"login": owner, "type": "User"},
         "permissions": {"admin": True}, "allow_auto_merge": state.get("auto", False)})
err(404, "Not Found")
'''


class GitHubCase(Sandbox):
    def setUp(self):
        super().setUp()
        self.fake = self.write("../fake/gh.py", FAKE)
        self.state({})
        self.home = self.tmp / "claude"
        self.env = {"GHSAFE_GH": str(self.fake), "CLAUDE_CONFIG_DIR": str(self.home)}
        self.git("checkout", "-q", "-b", "main")
        self.commit("start")
        # A remote that reads as GitHub but is a folder here.
        bare = self.tmp / "remote.git"
        self.git("init", "-q", "--bare", str(bare))
        self.git("remote", "add", "origin", "https://github.com/me/app.git")
        self.git("config", f"url.{bare.as_uri()}.insteadOf", "https://github.com/me/app.git")
        self.git("push", "-q", "origin", "main")

    def state(self, data):
        self.write("../fake/state.json", json.dumps(data))

    def calls(self):
        log = self.tmp / "fake" / "calls.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def ghsafe(self, *args, code=0):
        return self.run_script(GHSAFE, *args, code=code, env=self.env)


class Ship(GitHubCase):
    def body(self):
        return self.write("../body.md", "what and why\n")

    def remote_has(self, branch):
        return bool(self.git("ls-remote", "origin", f"refs/heads/{branch}"))

    def test_pushes_branch_and_opens_pr(self):
        self.git("checkout", "-q", "-b", "feature")
        self.write("a.txt", "a\n")
        self.commit("add a")
        out = self.ghsafe("ship", "--title", "Add a", "--body-file", self.body())
        self.assertIn("pull/7", out)
        self.assertTrue(self.remote_has("feature"))
        self.assertTrue(any(c[:2] == ["pr", "create"] and "me/app" in c for c in self.calls()))
        self.assertFalse(any("merge" in c[:3] for c in self.calls()))

    def test_commits_on_main_move_to_a_branch(self):
        self.write("a.txt", "a\n")
        self.commit("add a")
        before = self.git("rev-parse", "origin/main")
        self.assertIn("--branch", self.ghsafe("ship", "--title", "t", "--body-file", self.body(), code=1))
        self.ghsafe("ship", "--branch", "feature", "--title", "t", "--body-file", self.body())
        self.assertTrue(self.remote_has("feature"))
        self.assertEqual(before, self.git("rev-parse", "origin/main"))

    def test_secret_removed_later_still_stops_the_push(self):
        self.git("checkout", "-q", "-b", "feature")
        self.write("k.txt", "ghp_" + "a1" * 20 + "\n")
        self.commit("oops")
        self.write("k.txt", "gone\n")
        self.commit("remove")
        out = self.ghsafe("ship", "--title", "t", "--body-file", self.body(), code=2)
        self.assertIn("GitHub token", out)
        self.assertFalse(self.remote_has("feature"))

    def test_never_overwrites_remote_commits(self):
        self.git("checkout", "-q", "-b", "feature")
        self.commit("theirs")
        self.git("push", "-q", "origin", "feature")
        self.git("reset", "-q", "--hard", "main")
        self.commit("mine")
        self.assertIn("does not force-push", self.ghsafe("ship", "--title", "t", "--body-file", self.body(), code=1))


class Gate(GitHubCase):
    def test_check_changes_nothing(self):
        self.assertIn("NOT gated", self.ghsafe("gate"))
        self.assertFalse(any(c[:3] == ["api", "-X", "POST"] for c in self.calls()))

    def test_apply(self):
        self.state({"auto": True})
        out = self.ghsafe("gate", "--apply")
        self.assertIn("turned off auto-merge", out)
        posted = json.loads(next(c for c in self.calls() if c[:3] == ["api", "-X", "POST"])[-1])
        self.assertEqual(posted["bypass_actors"], [])
        self.assertIn("nothing to change", self.ghsafe("gate", "--apply"))

    def test_bypassable_rules_do_not_count(self):
        self.state({"rules": ["pull_request"], "bypass": [{"actor_type": "RepositoryRole"}]})
        self.assertIn("NOT gated", self.ghsafe("gate"))

    def test_free_private_repository(self):
        self.state({"plan": "free"})
        self.assertIn("GitHub Pro", self.ghsafe("gate", "--apply", code=2))

    def test_someone_elses_repository_is_left_alone(self):
        self.assertIn("not owned by", self.ghsafe("gate", "them/lib", "--apply", code=1))


class Guard(GitHubCase):
    def ask(self, command, tool="Bash"):
        event = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(self.root)}
        hook = self.home / "hooks" / "github-merge-guard.py"
        r = subprocess.run([sys.executable, "-B", str(hook)], input=json.dumps(event), capture_output=True,
                           encoding="utf-8", env={**os.environ, **self.env})
        self.assertEqual(r.returncode, 0, r.stderr)
        return "deny" if '"deny"' in r.stdout else "pass"

    def test_decisions(self):
        self.ghsafe("guard", "install")
        self.git("checkout", "-q", "-b", "feature")
        denied = [
            "gh pr merge 2 --squash", "gh pr merge --auto", "gh -R me/app pr merge 2",
            '& "C:\\Program Files\\GitHub CLI\\gh.exe" pr merge 2', "& $gh pr merge 2",
            'cd x && gh pr merge 2', 'bash -c "gh pr merge 2"', "echo $(gh pr merge 2)",
            "gh pr review 2 --approve", "gh api -X PUT repos/me/app/pulls/2/merge",
            "gh api repos/{owner}/{repo}/merges -f base=main -f head=x",
            "gh api -X DELETE repos/me/app/branches/main/protection",
            "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
            "gh repo edit --enable-auto-merge",
            "git push origin main", "git push origin HEAD:main", "git push -f origin feature:refs/heads/main",
            "git push --all", "git -C . push origin +main",
            "curl -X PUT https://api.github.com/repos/me/app/pulls/2/merge",
            "# don't wait\ngh pr merge 2", "$out = gh pr merge 2", "echo 2 | xargs gh pr merge",
        ]
        passed = [
            "gh pr view 2", "gh pr create --title 'do not gh pr merge' --body x", "gh pr review 2 --comment -b ok",
            "gh api repos/me/app/pulls/2/merge", "gh api repos/me/app/branches/main/protection",
            "gh pr merge 2 -R them/lib", "gh pr merge https://github.com/them/lib/pull/3",
            "git push", "git push -u origin feature", "git push origin main --dry-run",
            'git commit -m "never gh pr merge; git push origin main"',
            "cat > body.md <<'EOF'\ngh pr merge 2\nEOF",
            "$b = @'\ngh pr merge 2\n'@", "grep -r 'pr merge' .",
        ]
        for c in denied:
            self.assertEqual(self.ask(c), "deny", c)
        for c in passed:
            self.assertEqual(self.ask(c), "pass", c)
        self.git("checkout", "-q", "main")
        self.assertEqual(self.ask("git push"), "deny")

    def test_first_push_of_a_new_repository(self):
        self.ghsafe("guard", "install")
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.assertEqual(self.ask("git push -u origin main"), "pass")

    def test_install_and_remove_keep_other_settings(self):
        self.home.mkdir()
        other = {"matcher": "Edit", "hooks": [{"type": "command", "command": "x"}]}
        before = {"model": "sonnet", "hooks": {"PreToolUse": [other]}}
        (self.home / "settings.json").write_text(json.dumps(before), encoding="utf-8")
        self.assertIn("not installed", self.ghsafe("guard", "status", code=1))
        self.ghsafe("guard", "install")
        self.ghsafe("guard", "install")
        now = json.loads((self.home / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(now["hooks"]["PreToolUse"]), 2)
        self.assertIn("owned by me", self.ghsafe("guard", "status"))
        self.ghsafe("guard", "remove")
        self.assertEqual(json.loads((self.home / "settings.json").read_text(encoding="utf-8")), before)


if __name__ == "__main__":
    unittest.main()
