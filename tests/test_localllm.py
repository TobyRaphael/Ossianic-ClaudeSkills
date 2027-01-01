import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from helpers import FIXTURES, REPO, Sandbox

SKILL = REPO / "skills" / "local-llm"
CLI = SKILL / "scripts" / "localllm.py"
FAKES = FIXTURES / "localllm"
sys.path.insert(0, str(SKILL / "scripts"))

from llm import agent, claude_gate, common, detect, models, tune, web  # noqa: E402

GIB = 2 ** 30


class Base(Sandbox):
    """A pretend home folder and pretend tools; the real machine is not looked at."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.fake = self.tmp / "fake"
        self.home.mkdir()
        self.fake.mkdir()
        self.env = {
            "LOCAL_LLM_USER_HOME": str(self.home), "LOCAL_LLM_HOME": str(self.home / ".local-llm"),
            "LOCAL_LLM_NO_SYSTEM_PROBE": "1", "LOCAL_LLM_RAM_BYTES": str(32 * GIB), "FAKE_STATE": str(self.fake),
            "LOCAL_LLM_NVIDIA_SMI": str(FAKES / "nvidia_smi.py"), "LOCAL_LLM_LMS": str(FAKES / "lms.py"),
            "LOCAL_LLM_OLLAMA": str(FAKES / "ollama.py"), "LOCAL_LLM_CLAUDE": str(FAKES / "claude.py"),
            "LOCAL_LLM_PROCESSES": str(self.fake / "processes.json"),
        }
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.processes()

    def processes(self, *items):
        (self.fake / "processes.json").write_text(json.dumps(
            [{"pid": i + 100, "name": n, "cmdline": c} for i, (n, c) in enumerate(items)]))

    def put(self, rel, data=b"x"):
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def cli(self, *args, code=0):
        return json.loads(self.run_script(CLI, *args, code=code))

    def lms_log(self):
        p = self.fake / "lms.log"
        return p.read_text() if p.exists() else ""

    def set_up(self, **extra):
        state = {"backend": "lmstudio", "port": 1234, "model": {"key": "fake/model"},
                 "load": {"context": 65536, "gpu": None, "flags": []}, **extra}
        common.save_state(state)
        return state


class Detect(Base):
    def test_kinds(self):
        for name, want in [("Intel(R) UHD Graphics", "integrated"), ("Intel(R) Arc(TM) B580 Graphics", "discrete"),
                           ("AMD Radeon(TM) Graphics", "integrated"), ("AMD Radeon 780M", "integrated"),
                           ("AMD Radeon RX 7900 XTX", "discrete"), ("AMD Radeon(TM) 8060S Graphics", "unified")]:
            self.assertEqual(detect.kind(name), want, name)

    def test_integrated_memory_is_not_added_and_unified_is_one_pool(self):
        cards = [{"dedicated_bytes": 8 * GIB, "kind": "discrete"}, {"dedicated_bytes": 2 * GIB, "kind": "integrated"}]
        self.assertEqual(detect.budget(cards, 32 * GIB)["total_bytes"], 31 * GIB)
        unified = detect.budget([{"dedicated_bytes": 0, "kind": "unified"}], 64 * GIB)
        self.assertEqual((unified["vram_bytes"], unified["total_bytes"]), (0, 56 * GIB))

    def test_command(self):
        data = self.cli("detect")["data"]
        self.assertEqual(data["gpus"][0]["dedicated_bytes"], 8 * GIB)
        self.assertEqual(data["budget"]["total_bytes"], 31 * GIB)
        self.assertEqual(self.lms_log(), "", "detect must not wake LM Studio")


class Tidy(Base):
    def ollama(self, name="llama", blob=b"weights"):
        digest = "sha256:" + hashlib.sha256(blob).hexdigest()
        self.put(".ollama/models/blobs/" + digest.replace(":", "-"), blob)
        self.put(f".ollama/models/manifests/registry.ollama.ai/library/{name}/8b", json.dumps(
            {"layers": [{"digest": digest, "mediaType": "application/vnd.ollama.image.model"}]}).encode())

    def items(self, *extra):
        return {i["name"]: i for i in self.cli("tidy", "scan", *extra)["data"]["items"]}

    def test_each_store(self):
        self.ollama()
        self.put(".lmstudio/models/pub/repo/big-00001-of-00002.gguf", b"11")
        self.put(".lmstudio/models/pub/repo/big-00002-of-00002.gguf", b"22")
        self.put(".lmstudio/models/pub/half/half.gguf.part")
        self.put(".cache/huggingface/hub/models--org--thing/blobs/abc", b"1234")
        self.put(".cache/llama.cpp/cached.gguf")
        self.put("Downloads/old/stray.gguf")
        self.put("node_modules/skipped.gguf")
        got = self.items()
        self.assertEqual(set(got), {"llama:8b", "big.gguf", "half.gguf.part", "org/thing", "cached.gguf",
                                    "stray.gguf"})
        self.assertEqual(got["llama:8b"]["store"], "ollama")
        self.assertEqual((got["big.gguf"]["bytes"], got["big.gguf"]["complete"]), (4, True))
        self.assertFalse(got["half.gguf.part"]["complete"])

    def test_missing_split_part(self):
        self.put(".lmstudio/models/pub/repo/big-00001-of-00002.gguf")
        self.assertFalse(self.items()["big.gguf"]["complete"])

    def test_orphans_are_protected_when_a_manifest_is_unreadable(self):
        self.put(".ollama/models/blobs/sha256-aaaa")
        self.put(".ollama/models/manifests/registry.ollama.ai/library/broken/1", b"{not json")
        self.assertEqual([i["usage"] for i in self.items().values()], ["referenced"])

    def test_users(self):
        self.ollama()
        stray = self.put("Downloads/m/stray.gguf")
        self.put("Downloads/m/run.bat", b"llama-server -m stray.gguf")
        busy = self.put("Documents/busy.gguf")
        self.put("Documents/lonely.gguf")
        linked = self.put("Desktop/linked.gguf")
        os.link(str(linked), str(self.home / "Desktop" / "second-name.bin"))
        self.processes(("llama-server.exe", f'llama-server -m "{busy}"'))
        got = self.items()
        self.assertEqual(got["stray.gguf"]["usage"], "referenced")
        self.assertIn("run.bat", got["stray.gguf"]["used_by"][0])
        self.assertEqual(got["busy.gguf"]["usage"], "in-use")
        self.assertEqual(got["lonely.gguf"]["usage"], "no-user-found")
        self.assertIn("hard link", got["linked.gguf"]["used_by"][0])
        self.assertTrue(stray.exists())

    def test_the_caller_is_not_a_user(self):
        found = [{"pid": 1, "ppid": 0}, {"pid": 5, "ppid": 1}, {"pid": 9, "ppid": 5}, {"pid": 7, "ppid": 1}]
        self.assertEqual([p["pid"] for p in common.others(found, 9)], [7])

    def test_delete(self):
        self.ollama()
        f = self.put(".lmstudio/models/pub/repo/m.gguf")
        busy = self.put("Documents/busy.gguf")
        self.processes(("x", str(busy)))
        got = self.items()
        ids = [got["m.gguf"]["id"], got["llama:8b"]["id"]]
        preview = self.cli("tidy", "delete", *ids)
        self.assertEqual(len(preview["actions"]), 2)
        self.assertTrue(f.exists())
        refused = self.cli("tidy", "delete", got["busy.gguf"]["id"], "--apply", code=1)
        self.assertIn("in use", refused["warnings"][0])
        self.assertTrue(busy.exists())
        self.cli("tidy", "delete", *ids, "--apply")
        self.assertFalse(f.exists())
        self.assertFalse(f.parent.exists(), "emptied folders inside the store go too")
        self.assertTrue((self.home / ".lmstudio" / "models").exists())
        self.assertNotIn("llama:8b", self.items())
        self.assertIn("no item", self.cli("tidy", "delete", ids[0], "--apply", code=1)["warnings"][0])


class Server(Base):
    def test_stop_does_not_wake_lm_studio(self):
        self.set_up()
        self.cli("server", "stop")
        self.assertEqual(self.lms_log(), "")

    def test_start_then_stop(self):
        self.set_up()
        self.cli("server", "start")
        self.assertIn("server start --port 1234 --bind 127.0.0.1", self.lms_log())
        self.assertIn("load fake/model --context-length 65536 --ttl 3600", self.lms_log())
        self.processes(("LM Studio.exe", "LM Studio.exe"))
        out = self.cli("server", "stop", "--keep-app")
        self.assertIn("stopped the server", out["data"]["done"])
        self.assertIn("unload --all", self.lms_log())

    def test_a_load_that_fails_after_loading_counts_as_loaded(self):
        from llm import server
        with mock.patch.object(common, "run", lambda *a, **k: (124, "", "timed out")), \
                mock.patch.object(common, "run_json", lambda *a, **k: [{"identifier": "k", "contextLength": 5}]):
            server.lms_load(["lms"], "k", 5, None)
            with self.assertRaises(common.Problem):
                server.lms_load(["lms"], "k", 6, None)

    def test_a_reused_process_id_is_not_killed(self):
        self.set_up(pids={"llama-server": 100})
        self.processes(("notepad.exe", "notepad.exe"))
        self.assertNotIn("stopped llama-server", self.cli("server", "stop", "--keep-app")["data"]["done"])


class FakeModel(BaseHTTPRequestHandler):
    """Slower at 64k than at 32k; `broken` contexts fail to call tools."""
    fake = None
    broken = ()

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        context = json.loads((self.fake / "loaded.json").read_text())["contextLength"]
        self.send_response(200)
        self.end_headers()
        if body.get("tools"):
            calls = [] if context in self.broken else [
                {"function": {"name": "get_weather", "arguments": "{\"city\": \"Leeds\"}"}}]
            self.wfile.write(json.dumps({"choices": [{"message": {"tool_calls": calls}}]}).encode())
            return
        for _ in range(5):
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n')
            self.wfile.flush()
            time.sleep(0.002)
        self.wfile.write(b'data: {"choices":[],"usage":{"completion_tokens":5}}\n\ndata: [DONE]\n\n')


class Tune(Base):
    def test_choice(self):
        def t(context, speed, backend="lmstudio", tool=True):
            return {"ok": True, "tool_call": tool, "context": context, "tokens_per_s": speed, "backend": backend}
        self.assertEqual(tune.best([t(65536, 10), t(32768, 30)])["context"], 65536)
        self.assertEqual(tune.best([t(65536, 3), t(32768, 30)])["context"], 32768)
        self.assertIsNone(tune.best([t(65536, 30, tool=False)]))
        self.assertEqual(tune.choose([t(65536, 10), t(65536, 11, "llamacpp")])["backend"], "lmstudio")
        self.assertEqual(tune.choose([t(65536, 10), t(65536, 12.5, "llamacpp")])["backend"], "llamacpp")

    def test_run_rejects_a_configuration_whose_tool_call_fails(self):
        FakeModel.fake, FakeModel.broken = self.fake, (65536,)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.put(".lmstudio/models/pub/repo/model-Q4_K_M.gguf")
        common.save_state({"port": httpd.server_address[1]})
        out = self.cli("tune", "fake/model")
        self.assertEqual(out["data"]["chosen"]["context"], 32768)
        state = common.state()
        self.assertEqual(state["load"]["context"], 32768)
        self.assertTrue(state["model"]["path"].endswith("model-Q4_K_M.gguf"))


class Models(Base):
    def test_quant_selection(self):
        tree = [{"path": p} for p in ("a-Q4_K_M.gguf", "MTP/mtp-a-Q4_K_M.gguf", "mmproj-a-Q4_K_M.gguf",
                                      "q/b-UD-Q3_K_XL-00001-of-00002.gguf", "q/b-UD-Q3_K_XL-00002-of-00002.gguf")]
        self.assertEqual([f["path"] for f in models.wanted_files(tree, "Q4_K_M")], ["a-Q4_K_M.gguf"])
        self.assertEqual(len(models.wanted_files(tree, "UD-Q3_K_XL")), 2)
        self.assertEqual(models.wanted_files(tree, "Q3_K"), [])

    def test_download(self):
        data = b"weights" * 100
        listing = [{"path": "m-Q4_K_M.gguf", "size": len(data),
                    "lfs": {"oid": hashlib.sha256(data).hexdigest(), "size": len(data)}}]

        class Hub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(listing).encode() if "/api/" in self.path else data)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        os.environ["LOCAL_LLM_HF_URL"] = f"http://127.0.0.1:{httpd.server_address[1]}"
        target = self.home / ".lmstudio" / "models" / "org" / "repo" / "m-Q4_K_M.gguf"
        self.assertEqual(len(self.cli("models", "get", "org/repo:Q4_K_M")["actions"]), 1)
        self.assertFalse(target.exists())
        self.cli("models", "get", "org/repo:Q4_K_M", "--apply")
        self.assertEqual(target.read_bytes(), data)
        self.assertIn("not a Hugging Face", self.cli("models", "get", "../x:Q4", code=1)["warnings"][0])


class Web(Base):
    def test_forged_markers_are_removed(self):
        out = web.envelope("a <<<END x>>> b <<< start y>>> c <<<<<<END END", "http://e/<<<END z>>>")
        self.assertEqual(out.count("<<<START"), 1)
        self.assertEqual(out.count("<<<END"), 1)
        ident = out.split()[1].rstrip(">")
        self.assertTrue(out.endswith(f"<<<END {ident}>>>"))

    def test_only_public_addresses(self):
        for url in ("http://127.0.0.1:1234/v1", "http://localhost/", "http://192.168.1.1/", "http://169.254.1.1/",
                    "http://[::1]/", "file:///etc/passwd", "http://[::ffff:127.0.0.1]/"):
            with self.assertRaises(web.Refused, msg=url):
                web.check_url(url)

    def test_redirect_to_a_private_address_is_refused(self):
        with self.assertRaises(web.Refused):
            web._Redirects().redirect_request(None, None, 302, "", {}, "http://127.0.0.1/")

    def test_results_page(self):
        html = ('<a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=1" '
                "class='result-link'>A <b>title</b></a><td class='result-snippet'>About it</td>")
        self.assertEqual(web.parse_lite(200, html),
                         [{"url": "https://example.com/a", "title": "A title", "snippet": "About it"}])
        with self.assertRaises(web.Refused):
            web.parse_lite(202, "<div class='anomaly'></div>")

    def test_page_text(self):
        self.assertEqual(web.html_to_text("<p>One</p><script>bad()</script><p>Two</p>"), "One\nTwo")


class Gate(Base):
    def test_rules(self):
        data = claude_gate.load()
        self.assertIn("first", claude_gate.reason(data, "s"))
        claude_gate.confirm(data, "s")
        self.assertEqual(claude_gate.reason(data, "s"), "")
        data["sessions"]["s"]["calls_since_confirm"] = 10
        self.assertIn("10 calls", claude_gate.reason(data, "s"))
        claude_gate.confirm(data, "s")
        data["history"] = [{"end": time.time(), "seconds": 721}]
        self.assertIn("12 of the last 60", claude_gate.reason(data, "s"))
        claude_gate.confirm(data, "s")
        self.assertEqual(claude_gate.reason(data, "s"), "")
        data["history"].append({"end": time.time(), "seconds": 720})
        self.assertNotEqual(claude_gate.reason(data, "s"), "")

    def test_a_model_cannot_approve_its_own_call(self):
        code = claude_gate.pend("s")
        r = subprocess.run([sys.executable, "-B", str(CLI), "approve-claude", code], input="", text=True,
                           capture_output=True)
        self.assertIn("typed by a person", r.stdout)
        self.assertIn("s", claude_gate.load()["pending"].values())


class Mcp(Base):
    def start(self, capabilities):
        p = subprocess.Popen([sys.executable, "-B", str(CLI), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             env={**os.environ, "LOCAL_LLM_ELICIT_WAIT": "1"}, encoding="utf-8")
        self.addCleanup(p.wait, 10)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        self.p = p
        self.say(id=1, method="initialize", params={"capabilities": capabilities})
        self.hear()

    def say(self, **message):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.p.stdin.flush()

    def hear(self):
        return json.loads(self.p.stdout.readline())

    def ask(self, ident=2):
        self.say(id=ident, method="tools/call", params={"name": "ask_claude", "arguments": {"prompt": "why?"},
                                                        "_meta": {"ai.opencode/sessionID": "ses1"}})
        return self.hear()

    def answer(self, question, action, approve=True):
        self.say(id=question["id"], result={"action": action, "content": {"approve": approve}})
        return self.hear()

    def test_accepted(self):
        self.start({"elicitation": {}})
        question = self.ask()
        self.assertEqual(question["method"], "elicitation/create")
        text = self.answer(question, "accept")["result"]["content"][0]["text"]
        self.assertIn("the answer <<removed-marker>>", text)
        args = json.loads((self.fake / "claude.json").read_text())["args"]
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertIn("result", self.ask(3), "the second call is not asked about")

    def test_declined(self):
        self.start({"elicitation": {}})
        reply = self.answer(self.ask(), "decline")
        self.assertTrue(reply["result"]["isError"])
        self.assertFalse((self.fake / "claude.json").exists())

    def test_no_answer_or_no_form_gives_a_code(self):
        self.start({"elicitation": {}})
        self.ask()
        self.assertIn("approve-claude", self.hear()["result"]["content"][0]["text"])
        self.start({})
        self.assertIn("approve-claude", self.ask()["result"]["content"][0]["text"])
        self.assertFalse((self.fake / "claude.json").exists())


class Agent(Base):
    def config(self):
        return self.home / ".config" / "opencode" / "opencode.json"

    def test_new_config(self):
        self.set_up()
        self.assertFalse(self.cli("agent", "configure")["data"]["applied"])
        self.assertFalse(self.config().exists())
        self.put(".claude/skills/synced/abc/docx/SKILL.md")
        self.put(".claude/skills/workitem/SKILL.md")
        self.cli("agent", "configure", "--apply")
        got = json.loads(self.config().read_text())
        self.assertEqual([r["resource"] for r in got["permissions"] if r["action"] == "skill"], ["docx"])
        self.assertEqual(got["model"], "lmstudio/fake/model")
        self.assertFalse(got["websearch"])
        self.assertTrue((self.home / ".local-llm" / "runtime" / "localllm.py").is_file())
        self.assertFalse((self.config().parent / "AGENTS.md").exists())
        self.assertEqual(self.cli("drift")["data"]["differences"], [])

    def test_existing_config_is_added_to_and_backed_up(self):
        self.set_up()
        self.put(".config/opencode/opencode.json", json.dumps(
            {"model": "mine/own", "permissions": [{"action": "read", "resource": "*", "effect": "allow"}]}).encode())
        out = self.cli("agent", "configure", "--apply")
        got = json.loads(self.config().read_text())
        self.assertEqual(got["model"], "mine/own")
        self.assertIn("model is already", " ".join(out["warnings"]))
        self.assertEqual(got["permissions"][0]["action"], "read")
        self.assertTrue(Path(out["data"]["backup"]).exists())
        self.cli("agent", "configure", "--apply")
        self.assertEqual(json.loads(self.config().read_text()), got, "running twice changes nothing")

    def test_auto_mode_is_kept_until_turned_off(self):
        self.set_up()
        guard = self.home / ".config" / "opencode" / "plugins" / "local-llm-guard.js"
        self.cli("agent", "configure", "--apply")
        self.assertFalse(guard.exists())
        self.cli("agent", "configure", "--auto", "--apply")
        self.assertNotIn("__SETTINGS__", guard.read_text(encoding="utf-8"))
        self.cli("agent", "configure", "--apply")  # no flag: stays on
        self.assertTrue(guard.exists())
        guard.write_bytes(guard.read_bytes() + b"// edited\n")
        found = [d["what"] for d in self.cli("drift")["data"]["differences"]]
        self.assertIn("auto mode plugin", found)
        self.cli("agent", "configure", "--ask", "--apply")
        self.assertFalse(guard.exists())
        guard.write_bytes(b"// someone else's\n")
        self.cli("agent", "configure", "--auto", "--apply", code=1)
        self.assertEqual(guard.read_bytes(), b"// someone else's\n")

    def test_guard_review_and_additions(self):
        self.set_up()
        log = self.home / ".local-llm" / "guard.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for i, (command, reply) in enumerate([("gen.sh --schema user", "once"), ("gen.sh --schema order", "always"),
                                              ("gen.sh --schema order", "always"), ("python x.py", "reject")]):
            rows.append({"time": f"2020-01-0{i + 1}T00:00:00.000Z", "resource": command, "now": "ask", "why": "unknown"})
            rows.append({"time": f"2020-01-0{i + 1}T00:00:01.000Z", "reply": reply, "id": f"per_{i}", "action": "shell",
                         "resources": [command], "project": str(self.home)})
        rows.append(rows[1])  # a second plugin copy saw the same answer
        log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        group, = self.cli("guard", "review")["data"]["groups"]
        self.assertEqual((group["suggested"], group["once"], group["always"]), ("gen.sh --schema *", 1, 2))
        self.assertIn("review", " ".join(self.cli("drift")["warnings"]))
        for bad in ("*", "python *", "git **", "mytool **", "npm"):
            self.cli("guard", "allow", bad, "--everywhere", "--apply", code=1)
        allow = self.home / ".local-llm" / "guard-allow.json"
        self.cli("guard", "allow", group["suggested"], "--everywhere")
        self.assertFalse(allow.exists())
        self.cli("guard", "allow", group["suggested"], "--everywhere", "--apply")
        self.assertEqual(json.loads(allow.read_text())[0]["pattern"], "gen.sh --schema *")
        self.cli("guard", "reviewed")
        self.assertEqual(self.cli("guard", "review")["data"]["groups"], [])
        self.cli("guard", "remove", group["suggested"], "--apply")
        self.assertEqual(json.loads(allow.read_text()), [])

    def test_commented_config_is_left_alone(self):
        self.set_up()
        self.put(".config/opencode/opencode.jsonc", b"{ // mine\n}")
        out = self.cli("agent", "configure", "--apply", code=1)
        self.assertIn("snippet", out["data"])
        self.assertEqual((self.config().parent / "opencode.jsonc").read_bytes(), b"{ // mine\n}")

    def test_a_new_model_replaces_our_own_value(self):
        self.set_up()
        self.cli("agent", "configure", "--apply")
        state = common.state()
        state["model"] = {"key": "other/model"}
        common.save_state(state)
        self.cli("agent", "configure", "--apply")
        self.assertEqual(json.loads(self.config().read_text())["model"], "lmstudio/other/model")


    def test_switching_backends_leaves_no_stale_ownership(self):
        self.set_up()
        self.cli("agent", "configure", "--apply")
        self.set_up(backend="llamacpp", model={"key": "qwen3.6-35b"}, agent=common.state()["agent"])
        self.cli("agent", "configure", "--apply")
        self.assertEqual(self.cli("drift")["data"]["differences"], [])
        got = json.loads(self.config().read_text())
        self.assertEqual(list(got["providers"]), ["llamacpp"])
        self.assertEqual(got["model"], "llamacpp/qwen3.6-35b")


class Drift(Base):
    def test_changes_are_reported_and_can_be_adopted(self):
        self.set_up()
        self.cli("agent", "configure", "--apply")
        config = self.home / ".config" / "opencode" / "opencode.json"
        got = json.loads(config.read_text())
        got["websearch"] = True
        got["permissions"] = got["permissions"][1:]
        config.write_text(json.dumps(got))
        self.processes(("LM Studio.exe", ""))
        (self.fake / "loaded.json").write_text(json.dumps({"identifier": "fake/model", "contextLength": 4096}))
        os.environ["LOCAL_LLM_LISTENING"] = "TCP 0.0.0.0:1234 0.0.0.0:0 LISTENING"
        found = {d["what"] for d in self.cli("drift")["data"]["differences"]}
        self.assertEqual(found, {"context length", "OpenCode websearch", "OpenCode permissions",
                                 "bind address (reachable from the network)"})
        self.cli("drift", "--adopt")
        left = {d["what"] for d in self.cli("drift")["data"]["differences"]}
        self.assertEqual(left, {"bind address (reachable from the network)"})


class Advice(Base):
    def test_only_checkable_claims_survive(self):
        good = {"repo": "org/real", "file": "", "moe": True, "abliterated": False, "bytes": 5, "reason": "r" * 500,
                "source_url": "https://e.invalid/"}
        data = {"models": [good, {**good, "repo": "bad name"}, {**good, "source_url": "http://e.invalid/"}],
                "flags": [{"name": "--moe-cache-fit", "why": "w", "source_url": "https://e.invalid/"},
                          {"name": "--rm-rf", "why": "w", "source_url": "https://e.invalid/"}],
                "harnesses": []}
        from llm import advice
        result = common.Result()
        with mock.patch.object(advice, "repo_files", lambda repo: ["a.gguf"]):
            out = advice.validate(data, "  --moe-cache-fit   size the cache", result)
        self.assertEqual([m["repo"] for m in out["models"]], ["org/real"])
        self.assertEqual(len(out["models"][0]["reason"]), 200)
        self.assertEqual([f["name"] for f in out["flags"]], ["--moe-cache-fit"])

    def test_sandbox_arguments_and_no_personal_details(self):
        (self.fake / "advice.json").write_text(json.dumps({"models": [], "flags": [], "harnesses": []}))
        self.cli("advice", "--model", "sonnet", "--effort", "low")
        call = json.loads((self.fake / "claude.json").read_text())
        args = call["args"]
        self.assertEqual(args[args.index("--tools") + 1], "WebSearch,WebFetch")
        for flag in ("--restricted", "--strict-mcp-config", "--permission-prompts"):
            self.assertIn(flag, args)
        self.assertNotIn(str(self.home), call["prompt"])


class Install(Base):
    def test_preview_runs_nothing(self):
        npm = self.fake / "npm.py"
        npm.write_text("import os, pathlib; pathlib.Path(os.environ['FAKE_STATE'], 'ran').touch()")
        os.environ["LOCAL_LLM_NPM"] = str(npm)
        out = self.cli("install", "opencode")
        self.assertIn("@opencode/cli", out["actions"][0]["command"])
        self.assertFalse((self.fake / "ran").exists())
        self.cli("install", "opencode", "--apply")
        self.assertTrue((self.fake / "ran").exists())

    def test_archive_cannot_escape(self):
        import zipfile
        from llm import install
        bad = self.tmp / "bad.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("../escape.txt", "x")
        with self.assertRaises(common.Problem):
            install.extract(bad, self.tmp / "out")
        self.assertFalse((self.tmp / "escape.txt").exists())


if __name__ == "__main__":
    unittest.main()
