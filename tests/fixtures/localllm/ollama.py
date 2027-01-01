import os
import sys
from pathlib import Path

if sys.argv[1] == "rm":
    name, tag = sys.argv[2].split(":")
    root = Path(os.environ["LOCAL_LLM_USER_HOME"], ".ollama", "models", "manifests")
    (root / "registry.ollama.ai" / "library" / name / tag).unlink()
