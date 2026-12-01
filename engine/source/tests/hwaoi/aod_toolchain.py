"""Where the engine's tests find their Windows compiler and libraries (Age of Decomp).

The tests came from upstream with their tools at fixed paths of its author's PC (F:/llvm-mingw, F:/TotKDependencies,
F:/Ninja, F:/GCC). Each path here takes, in order: its environment variable, upstream's place when it exists, and this
repository's own toolchain (`py tools/engine.py toolchain`; AOD_CACHE_DIR moves .cache as there). A path that exists
nowhere is still returned, so the tests that need it skip.

  CLANG     HWAOI_TEST_CLANG > HWAOI_TOOLS/llvm-mingw/bin/clang.exe (HWAOI_TOOLS: F:) > .cache/toolchain/windows/llvm
  DEPS      HWAOI_TEST_DEPS > F:/TotKDependencies/runtime/deps > .cache/toolchain/windows/deps (include/, lib/, bin/)
  NINJA     HWAOI_TEST_NINJA > F:/Ninja/ninja.exe, F:/HWAoI-Compiler/dev/bin > .cache/toolchain/windows/bin/ninja.exe
  ZLIB_DLL  HWAOI_TEST_ZLIB_DLL > F:/GCC/ucrt64/bin/zlib1.dll > .cache/toolchain/windows/bin/zlib1.dll

tools/engine_tests.py runs every test with these.
"""
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OWN = Path(os.environ.get("AOD_CACHE_DIR") or REPO / ".cache").expanduser() / "toolchain" / "windows"


def _first(named: str, *places: Path) -> Path:
    if os.environ.get(named):
        return Path(os.environ[named])
    for place in places:
        if place.exists():
            return place
    return places[0]


CLANG = _first("HWAOI_TEST_CLANG", Path(os.environ.get("HWAOI_TOOLS", "F:") + "/llvm-mingw/bin/clang.exe"),
               OWN / "llvm" / "bin" / "clang.exe")
DEPS = _first("HWAOI_TEST_DEPS", Path("F:/TotKDependencies/runtime/deps"), OWN / "deps")
NINJA = _first("HWAOI_TEST_NINJA", Path("F:/Ninja/ninja.exe"), Path("F:/HWAoI-Compiler/dev/bin/ninja.exe"),
               OWN / "bin" / "ninja.exe")
ZLIB_DLL = _first("HWAOI_TEST_ZLIB_DLL", Path("F:/GCC/ucrt64/bin/zlib1.dll"), OWN / "bin" / "zlib1.dll")
