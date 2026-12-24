"""Builds the FSR 3.1 library the game loads on Linux (README.md): shaders with DirectXShaderCompiler, then one shared library.

  python build.py --dxc <dxc> --out <libaod_fsr3.so> --work <folder> -- <clang++> [flags of the target: --sysroot, -I, -L ...]

tools/engine.py toolchain runs it for the Linux bundle; with a MinGW clang++ it makes a DLL, to try the same code on Windows
beside AMD's own (HWAOI_FSR_LIB)."""
from __future__ import annotations

import argparse
import concurrent.futures
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))   # python -I leaves the script's folder out
import shaders  # noqa: E402

SOURCES = ("fsr3.cpp", "sdk/api/internal/ffx_object_management.cpp", "sdk/backend/vk/ffx_vk.cpp",
           "sdk/upscalers/fsr3/internal/ffx_fsr3upscaler.cpp")


def build(dxc: Path, out: Path, work: Path, cxx: list[str]) -> None:
    work.mkdir(parents=True, exist_ok=True)
    count = shaders.make(dxc, work / "blobs.cpp", work / "spv")
    windows = out.suffix.lower() == ".dll"
    flags = ["-std=c++20", "-O2", "-fvisibility=hidden", "-ffunction-sections", "-fdata-sections", "-w", f"-ffile-prefix-map={HERE}=fsr3", "-include", str(HERE / "compat.h"),
             "-I", str(HERE), *([] if windows else ["-fPIC"])]

    def one(source: Path) -> str:
        obj = work / (source.stem + ".o")
        r = subprocess.run([*cxx, *flags, "-c", str(source), "-o", str(obj)], capture_output=True, text=True, errors="replace")
        if r.returncode:
            raise SystemExit(f"{source.name}:\n{r.stderr[-4000:]}")
        return str(obj)

    with concurrent.futures.ThreadPoolExecutor() as pool:
        objects = list(pool.map(one, [*(HERE / s for s in SOURCES), work / "blobs.cpp"]))
    link = ["-static", "-l:libvulkan-1.dll.a"] if windows else ["-static-libstdc++", "-lvulkan", "-lm", "-Wl,-soname," + out.name,
                                                       "-Wl,-z,defs", f"-Wl,--version-script={HERE / 'exports.map'}"]
    r = subprocess.run([*cxx, "-shared", *objects, "-Wl,--gc-sections", "-Wl,-s", *link, "-o", str(out)], capture_output=True, text=True,
                       errors="replace")
    if r.returncode:
        raise SystemExit(f"link:\n{r.stderr[-4000:]}")
    print(f"{out}: {out.stat().st_size / 1024:.0f} KiB, {count} shaders")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dxc", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("cxx", nargs="+", help="the C++ compiler and the target's flags, after --")
    a = ap.parse_args()
    build(a.dxc, a.out, a.work, a.cxx)


if __name__ == "__main__":
    main()
