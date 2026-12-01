#!/usr/bin/env python3
"""Run every test of the engine (engine/source/tests/hwaoi/test_*.py) and say what passed, skipped and failed.

  py tools/engine_tests.py [--jobs N] [--only NAME ...] [--verbose]

Each test file runs as its own process from engine/source, with engine/source on PYTHONPATH (some import
`tests.hwaoi.…`), in parallel. Where the tests find the Windows compiler and libraries is
engine/source/tests/hwaoi/aod_toolchain.py: on a PC without upstream's F: tools, `py tools/engine.py toolchain` gives
them, and its Python (.cache/toolchain/windows/python/python.exe) has the engine's packages the tests import
(tools/requirements-engine.txt); elsewhere this Python needs them. On Linux the tests use the system's clang.
The exit code is 1 when a test failed, else 0. A file whose every test skipped is counted as skipped, with its reason.
CI runs it on Windows and Linux (.github/workflows/ci.yml). Python 3.12+ stdlib only.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine" / "source"
TESTS = ENGINE / "tests" / "hwaoi"
TIMEOUT = 900


def run(path: Path) -> dict:
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(ENGINE), os.environ.get("PYTHONPATH")])),
               PYTHONUTF8="1")
    started = time.time()
    try:
        r = subprocess.run([sys.executable, str(path), "-v"], cwd=ENGINE, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=TIMEOUT)
        out, code = r.stdout + r.stderr, r.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") + (e.stderr or "") if isinstance(e.stdout, str) else ""
        out, code = out + f"\ntimed out after {TIMEOUT} s", -1
    ran = re.findall(r"^Ran (\d+) tests?", out, re.M)
    skipped = re.findall(r"skipped=(\d+)", out)
    reasons = sorted(set(re.findall(r"skipped '([^']*)'", out)))
    n, s = (int(ran[-1]) if ran else None), (int(skipped[-1]) if skipped else 0)
    if code != 0:
        state = "failed"
    elif n is not None and n == s:
        state = "skipped"
    else:
        state = "passed"
    return {"name": path.name, "state": state, "tests": n, "skipped": s, "reasons": reasons, "output": out,
            "seconds": time.time() - started}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=max(1, min(8, os.cpu_count() or 1)))
    ap.add_argument("--only", nargs="*", default=[], help="test files to run (test_exit or test_exit.py)")
    ap.add_argument("--verbose", action="store_true", help="the whole output of every file, not of failures alone")
    args = ap.parse_args()
    files = sorted(TESTS.glob("test_*.py"))
    if args.only:
        wanted = {n if n.endswith(".py") else n + ".py" for n in args.only}
        files = [f for f in files if f.name in wanted]
        missing = wanted - {f.name for f in files}
        if missing:
            print(f"no such test: {', '.join(sorted(missing))}", file=sys.stderr)
            return 2
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(run, files))
    for r in results:
        line = f"{r['state']:7} {r['name']} ({r['seconds']:.0f} s"
        if r["tests"] is not None:
            line += f", {r['tests']} tests, {r['skipped']} skipped"
        line += ")"
        if r["state"] == "skipped" and r["reasons"]:
            line += ": " + "; ".join(r["reasons"])
        print(line)
        if r["state"] == "failed" or args.verbose:
            print("    " + "\n    ".join(r["output"].strip().splitlines()[-60:]))
    count = {k: sum(1 for r in results if r["state"] == k) for k in ("passed", "skipped", "failed")}
    print(f"{len(results)} files: {count['passed']} passed, {count['skipped']} skipped, {count['failed']} failed")
    return 1 if count["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
