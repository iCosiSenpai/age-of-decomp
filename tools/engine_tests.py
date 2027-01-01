#!/usr/bin/env python3
"""Run every test of the engine (engine/source/tests/hwaoi/test_*.py, and those of engine/source/tests/ named in
OUTSIDE) and say what passed, skipped and failed.

  py tools/engine_tests.py [--jobs N] [--only NAME ...] [--verbose]

Each test file runs as its own process from engine/source, with engine/source on PYTHONPATH (some import
`tests.hwaoi.…`), in parallel. Where the tests find the Windows compiler and libraries is
engine/source/tests/hwaoi/aod_toolchain.py: on a PC without upstream's F: tools, `py tools/engine.py toolchain` gives
them, and its Python (.cache/toolchain/windows/python/python.exe) has the engine's packages the tests import
(tools/requirements-engine.txt); elsewhere this Python needs them. On Linux the tests use the system's clang.
The exit code is 1 when a test failed, else 0. A file whose every test skipped is counted as skipped, and one that
skipped more subtests than it ran tests as partly run; every reason for a skip is named, a passed file's too.
CI runs it on Windows and Linux (.github/workflows/ci.yml). Python 3.12+ stdlib only.
"""
from __future__ import annotations

import argparse
import ast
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
# Upstream's tests beside tests/hwaoi/ that pass in seconds and need no game files. The plain Python ones run on both
# systems; those that compile C take the toolchain's compiler and run on Windows only (not tried on Linux).
# Not run: tests/diff/*, excl_mt, flags_check and jumptables_check need Unicorn (jumptables_check the game too);
# the geometry_passthrough*, geometry_pipeline, geometry_shader_cache, geometry_subgroup, float_minmax*, vk_*_probe,
# xlate_*, storage_candidates_gpu, nvn_submit_ticks and vk_resource_frontier tests need a translator build, spirv-val or
# the Vulkan SDK named on the command line; installer_e2e installs into a folder from the game; menu_preview_test draws
# on a GPU (AGENTS.md, Testing); prototype/* import a module that is not there; and geometry_context_log,
# geometry_replay, native_exit_capture, nvn2_indirect_c0,
# nvn2_shader_control, nvn_mode_trace, nvn_push_constants, spirv_interface, storage_candidates_runtime, vk_prefix_read,
# geometry_ordering_probe and shader_failure_replay fail to compile, link or pass against today's runtime.
# worktree_test is about upstream's own folder of agent notes.
OUTSIDE = ["build_xlate_options_test.py", "check_content_test.py", "pack_shader_cache_test.py", "spin_waits_test.py"]
OUTSIDE_WINDOWS = {"descriptor_pool_cache_test.py": ["cc", "deps"], "descriptor_pool_registry_test.py": ["cc", "deps"],
                   "geometry_program_control_test.py": ["cc"], "indirect_reset_test.py": ["cc"],
                   "nvn2_compute_c0_test.py": ["cc"], "nvn_wait_sync_test.py": ["cc"],
                   "stencil_clear_test.py": ["cc", "deps"], "vk_memory_inspect_test.py": ["cc", "deps"]}


def outside_arguments(name: str) -> list[str]:
    sys.path.insert(0, str(TESTS))
    import aod_toolchain   # where the compiler and the libraries are
    values = {"cc": aod_toolchain.GPU_CC, "deps": aod_toolchain.GPU_DEPS}
    return [part for key in OUTSIDE_WINDOWS[name] for part in (f"--{key}", str(values[key]))]


def test_files() -> list[Path]:
    named = OUTSIDE + (list(OUTSIDE_WINDOWS) if os.name == "nt" else [])
    return sorted(TESTS.glob("test_*.py")) + [TESTS.parent / name for name in sorted(named)]


def run(path: Path) -> dict:
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(ENGINE), os.environ.get("PYTHONPATH")])),
               PYTHONUTF8="1")
    started = time.time()
    try:
        args = outside_arguments(path.name) if path.name in OUTSIDE_WINDOWS else ["-v"]
        r = subprocess.run([sys.executable, str(path), *args], cwd=ENGINE, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=TIMEOUT)
        out, code = r.stdout + r.stderr, r.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") + (e.stderr or "") if isinstance(e.stdout, str) else ""
        out, code = out + f"\ntimed out after {TIMEOUT} s", -1
    ran = re.findall(r"^Ran (\d+) tests?", out, re.M)
    skipped = re.findall(r"skipped=(\d+)", out)
    # unittest writes a reason as Python does a string: in double quotes when it has an apostrophe
    reasons = sorted({ast.literal_eval(r) for r in re.findall(r"""skipped ('(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")""", out)})
    n, s = (int(ran[-1]) if ran else None), (int(skipped[-1]) if skipped else 0)
    if code != 0:
        state = "failed"
    elif n is not None and n == s:
        state = "skipped"
    elif n is not None and s > n:
        state = "partly"   # unittest counts skipped subtests, not run ones: what ran here is no proof of the file
    else:
        state = "passed"
    return {"name": path.name, "state": state, "tests": n, "skipped": s, "reasons": reasons, "output": out,
            "seconds": time.time() - started}


def summary(r: dict) -> str:
    """A file's line: what it did, and why it left tests out."""
    line = f"{r['state']:7} {r['name']} ({r['seconds']:.0f} s"
    if r["tests"] is not None:
        line += f", {r['tests']} tests, {r['skipped']} skipped"
    return line + ")" + (": " + ("; ".join(r["reasons"]) or "no reason given") if r["skipped"] else "")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=max(1, min(8, os.cpu_count() or 1)))
    ap.add_argument("--only", nargs="*", default=[], help="test files to run (test_exit or test_exit.py)")
    ap.add_argument("--verbose", action="store_true", help="the whole output of every file, not of failures alone")
    args = ap.parse_args()
    files = test_files()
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
        print(summary(r))
        if r["state"] == "failed" or args.verbose:
            print("    " + "\n    ".join(r["output"].strip().splitlines()[-60:]))
    count = {k: sum(1 for r in results if r["state"] == k) for k in ("passed", "partly", "skipped", "failed")}
    print(f"{len(results)} files: {count['passed']} passed, {count['partly']} partly run, {count['skipped']} skipped, "
          f"{count['failed']} failed")
    return 1 if count["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
