"""A stand-in for the `lms` CLI. It logs its arguments and remembers what is loaded."""
import json
import os
import sys
from pathlib import Path

state = Path(os.environ["FAKE_STATE"])
args = sys.argv[1:]
with (state / "lms.log").open("a") as f:
    f.write(" ".join(args) + "\n")
loaded = state / "loaded.json"


def option(name, default=None):
    return args[args.index(name) + 1] if name in args else default


if args[:2] == ["ls", "--json"]:
    print(json.dumps([{"modelKey": "fake/model", "path": "pub/repo/model-Q4_K_M.gguf"}]))
elif args[:2] == ["load", "--estimate-only"]:
    print("Estimated GPU Memory:   5.00 GB\nEstimated Total Memory: 20.00 GB")
elif args[:1] == ["load"]:
    loaded.write_text(json.dumps({"identifier": option("--identifier"),
                                  "contextLength": int(option("--context-length")), "gpu": option("--gpu")}))
elif args[:1] == ["unload"]:
    if loaded.exists():
        loaded.unlink()
elif args[:2] == ["ps", "--json"]:
    print(json.dumps([json.loads(loaded.read_text())] if loaded.exists() else []))
elif args[:2] == ["server", "status"]:
    print(json.dumps({"running": True, "port": int(os.environ.get("FAKE_PORT", "1234"))}))
elif args[:1] == ["version"]:
    print("\x1b[38;5;166m banner \x1b[0m\nCLI commit: 0000fake")
