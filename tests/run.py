"""Run the tests, each in its own process, several at a time.

  python tests/run.py              everything
  python tests/run.py workitem     only test names containing "workitem"
"""
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))


def names(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from names(t)
        else:
            yield t.id()


def run(name):
    r = subprocess.run([sys.executable, "-B", "-m", "unittest", name], cwd=HERE, text=True, capture_output=True)
    return name, r.returncode, r.stdout + r.stderr


want = [n for n in names(unittest.defaultTestLoader.discover(str(HERE))) if all(a in n for a in sys.argv[1:])]
with ThreadPoolExecutor(max(2, min(8, (os.cpu_count() or 2) - 1))) as pool:
    results = list(pool.map(run, want))
bad = [r for r in results if r[1]]
for name, _, out in bad:
    print(f"FAILED {name}\n{out}")
print(f"{len(results) - len(bad)} of {len(results)} passed")
sys.exit(1 if bad or not results else 0)
