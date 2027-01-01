#!/usr/bin/env python3
"""Set up and manage a local LLM backend.

  localllm.py detect                 hardware, memory budget, installed tools
  localllm.py install lmstudio       preview; add --apply to do it
  localllm.py tidy scan              model files on this machine and who may use them
  localllm.py server stop            turn everything off

Every command prints one JSON object. Anything that installs, downloads, writes
outside the state folder or deletes only lists its actions until --apply is given.
Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True

from llm import common  # noqa: E402


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def cmd(name, module, help_, apply=False, parent=sub):
        p = parent.add_parser(name, help=help_, description=help_)
        p.set_defaults(module=module, verb=name)
        if apply:
            p.add_argument("--apply", action="store_true", help="carry out the listed actions")
        return p

    def group(name, module, help_):
        p = sub.add_parser(name, help=help_, description=help_)
        p.set_defaults(module=module)
        return p.add_subparsers(dest="verb", required=True)

    cmd("detect", "detect", "hardware, memory budget and installed tools")
    p = cmd("install", "install", "install or verify a component", apply=True)
    p.add_argument("what", choices=("lmstudio", "opencode", "llamacpp", "searxng"))

    p = cmd("advice", "advice", "recheck models and flags in a tool-restricted Claude session")
    p.add_argument("--model", required=True, help="no heavier than the calling session's model")
    p.add_argument("--effort", required=True, choices=("low", "medium", "high", "xhigh", "max"))

    g = group("models", "models", "choose and download models")
    cmd("list", "models", "candidates and whether they fit", parent=g)
    p = cmd("estimate", "models", "memory needed to load", parent=g)
    p.add_argument("key")
    p.add_argument("--context", type=int, default=65536)
    p = cmd("get", "models", "download REPO:QUANT from Hugging Face", apply=True, parent=g)
    p.add_argument("spec", metavar="REPO:QUANT")
    p.add_argument("--abliterated", action="store_true")

    p = cmd("tune", "tune", "benchmark a downloaded model and save the best settings")
    p.add_argument("key")

    g = group("server", "server", "start, stop and inspect the backend")
    cmd("start", "server", "start the server and load the model", parent=g)
    p = cmd("stop", "server", "unload everything and stop", parent=g)
    p.add_argument("--keep-app", action="store_true", help="leave the LM Studio window open")
    cmd("status", "server", "what is running", parent=g)

    g = group("agent", "agent", "the harness")
    c = cmd("configure", "agent", "write the OpenCode configuration", apply=True, parent=g)
    mode = c.add_mutually_exclusive_group()
    mode.add_argument("--auto", action="store_true", default=None, help="let safe commands and edits run unasked")
    mode.add_argument("--ask", dest="auto", action="store_false", help="ask about every command and edit (default)")
    cmd("show", "agent", "endpoint settings for any harness", parent=g)

    g = group("guard", "guard", "auto mode's allow-list")
    p = cmd("review", "guard", "what was approved, and classes worth allowing", parent=g)
    p.add_argument("--all", action="store_true", help="include what was reviewed before")
    p = cmd("allow", "guard", "add a pattern to the allow-list", apply=True, parent=g)
    p.add_argument("pattern")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--project", metavar="DIR")
    where.add_argument("--everywhere", action="store_true")
    p = cmd("remove", "guard", "take a pattern off the allow-list", apply=True, parent=g)
    p.add_argument("pattern")
    p = cmd("forget", "guard", "delete one of OpenCode's saved approvals", apply=True, parent=g)
    p.add_argument("id")
    cmd("reviewed", "guard", "mark the review as done", parent=g)

    p = cmd("drift", "drift", "compare the machine with what was set up", apply=True)
    how = p.add_mutually_exclusive_group()
    how.add_argument("--adopt", action="store_true", help="record things as they are now")
    how.add_argument("--restore", action="store_true", help="put back what was recorded (with --apply)")

    g = group("tidy", "tidy", "find and delete model files")
    p = cmd("scan", "tidy", "list model files", parent=g)
    p.add_argument("--also", action="append", default=[], metavar="DIR")
    p = cmd("delete", "tidy", "delete items from a scan", apply=True, parent=g)
    p.add_argument("ids", nargs="+", metavar="ID")
    p.add_argument("--also", action="append", default=[], metavar="DIR")
    p.add_argument("--even-if-in-use", action="store_true")

    p = cmd("approve-claude", "claude_gate", "approve a pending call to Claude (run it yourself)")
    p.add_argument("code")
    cmd("mcp", "mcp_server", "serve the tools over stdio")
    return ap


def main() -> int:
    a = parser().parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    module = importlib.import_module("llm." + a.module)
    if a.module == "mcp_server":
        return module.serve()
    result = common.Result()
    try:
        module.command(a, result)
    except common.Problem as e:
        result.fail(str(e))
    except OSError as e:
        result.fail(f"{type(e).__name__}: {e}")
    return result.emit()


if __name__ == "__main__":
    sys.exit(main())
