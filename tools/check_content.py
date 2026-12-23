#!/usr/bin/env python3
"""Content guard: no game material, keys or build output may enter the repository.

  py tools/check_content.py --staged    files staged for commit (pre-commit hook)
  py tools/check_content.py --all       every tracked file (CI)

Fails on: dump/game extensions, key files and key lines, the code generator's mark in any file, Switch executables by
their first bytes, files under ignored build folders, and binaries larger than 4 MiB outside the allow-list (fonts,
icons). Sizes and contents come from the index, the bytes a commit
takes, not from the working tree: a partly staged file is checked as it will be committed.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_EXT = {".nup", ".nsp", ".nsz", ".xci", ".xcz", ".nca", ".ncz", ".nso", ".nro", ".npdm", ".keys", ".tik",
                 ".bfres", ".sarc", ".zs", ".bntx", ".bfsha", ".g1t", ".g1m", ".ktf2", ".ktsl2stbin", ".rdb", ".fdata"}
FORBIDDEN_NAMES = {"prod.keys", "title.keys", "dev.keys", "hwaoi.exe", "hwaoi"}
FORBIDDEN_DIRS = ("work/", ".cache/", "out/", "build/", "generated/", "refs/", "plan&activity/",
                  # the engine's own (engine/source/.gitignore): its builds, a game built there, its toolchain
                  "engine/source/work/", "engine/source/build/", "engine/source/generated/",
                  "engine/source/game/", "engine/source/toolchain/")
ALLOW_LARGE = {".ttf", ".png", ".ico", ".icns", ".svg"}
# What the code generator writes into every file it makes (engine/source/tools/check_content.py, the same string, split
# so that neither guard finds itself; a test keeps them equal).
GENERATED_MARKER = b"TOTK_RECOMP_" + b"GENERATED_FROM_GAME_CODE"
# A prod.keys / title.keys line: a name with key, kek or seed in it, then hex (the engine guard's rule).
KEY_LINE = re.compile(rb"^\s*[A-Za-z0-9_]*(key|kek|seed)[A-Za-z0-9_]*\s*=\s*[0-9A-Fa-f]{32,}\s*$", re.MULTILINE)


def files(staged: bool) -> list[str]:
    cmd = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"] if staged else ["git", "ls-files", "-z"]
    out = subprocess.run(cmd, cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8")
    return [f for f in out.split("\0") if f]


def index_blobs() -> dict[str, str]:
    """Path -> blob id of every index entry (submodules, which hold a commit, are left out)."""
    out = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    blobs = {}
    for entry in out.decode("utf-8").split("\0"):
        if not entry:
            continue
        meta, name = entry.split("\t", 1)
        mode, blob, _stage = meta.split()
        if mode != "160000":
            blobs[name] = blob
    return blobs


class Blobs:
    """Size and bytes of index blobs, read through one `git cat-file --batch` process."""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=ROOT, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE)

    def read(self, blob: str) -> tuple[int, bytes]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(blob.encode("ascii") + b"\n")
        self.proc.stdin.flush()
        header = self.proc.stdout.readline().split()
        if len(header) != 3 or header[1] != b"blob":
            raise RuntimeError(f"git cat-file answered {header!r} for {blob}")
        size = int(header[2])
        data = bytearray()
        while len(data) < size:
            got = self.proc.stdout.read(min(size - len(data), 1 << 20))
            if not got:   # git ended inside the blob: an error, not a check that waits for ever
                raise RuntimeError(f"git cat-file stopped {size - len(data)} bytes before the end of {blob}")
            data += got
        if self.proc.stdout.read(1) != b"\n":  # the newline after the content
            raise RuntimeError(f"git cat-file sent no end of record after {blob}")
        return size, bytes(data)

    def close(self) -> None:
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        self.proc.wait()


def problems(name: str, blob: str | None, blobs: Blobs) -> list[str]:
    low = name.lower()
    suffix = Path(low).suffix
    found = []
    if suffix in FORBIDDEN_EXT:
        found.append("game/dump file type")
    if Path(low).name in FORBIDDEN_NAMES:
        found.append("key file or built game")
    if low.startswith(FORBIDDEN_DIRS) or "age of imprisonment switch 2 nup" in low:
        found.append("file inside an ignored build/dump folder")
    if blob:
        size, data = blobs.read(blob)
        if size > 4 << 20 and suffix not in ALLOW_LARGE:
            found.append(f"large file ({size >> 20} MiB)")
        if GENERATED_MARKER in data:
            found.append("generated game code")
        if KEY_LINE.search(data):
            found.append("a key in prod.keys format")
        if data[:4] == b"NSO0" or data[16:20] == b"NRO0":
            found.append("Switch executable")
    return found


def main() -> int:
    staged = "--staged" in sys.argv
    index, blobs = index_blobs(), Blobs()
    try:
        bad = [(f, pr) for f in files(staged) for pr in [problems(f, index.get(f), blobs)] if pr]
    finally:
        blobs.close()
    for f, pr in bad:
        print(f"{f}: {', '.join(pr)}")
    print(f"content check: {'FAILED' if bad else 'ok'} ({'staged' if staged else 'tracked'} files)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
