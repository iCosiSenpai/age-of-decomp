"""A RomFS entry that fails its SHA-256 at first open (runtime/romfs.c verify_failed, RecompLauncher report 176349).

Until 0.4.1 a failed hash stopped the game with "RomFS entry <name> failed SHA-256" and nothing more. The entry is now
hashed again, and the log says which file the bytes came from (the player's .nup or the build's cache.bin) and what to
do: the same wrong bytes twice are what the file holds (the .nup to copy again, or the game to build again), a right
hash the second time was one bad read (the game plays on), and bytes that change at every read are the drive or the
memory. A synthetic NUP is prepared as the setup does (tools/hwaoi_romfs.py prepare, tools/romfs_index.py write); the
real romfs.c, sha256.c and platform file run with tests/hwaoi/romfs_mods_fixture.c, and the fixture's own reader puts
wrong bytes into a read when asked. No game and no game data.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests/prototype"))
from test_formats import make_nup, refresh_toc_hash, TITLE_ID  # noqa: E402
from hwaoi_romfs import prepare, romfs_inventory, select_romfs  # noqa: E402
from hwrecomp.nup import Nup  # noqa: E402
import romfs_index  # noqa: E402

PAYLOADS = {"movie.bin": bytes.fromhex("1a45dfa3") + b"film" * 20,   # sorted, as a .nup lists them
            "raw.bin": b"raw fixture bytes", "z.bin": b"compressed fixture" * 1024,
            "zz.bin": bytes(range(1, 252)) * 12533}   # 3 MiB, uncompressed, the last one in the .nup

# romfs.c reads through fixture_pread (compiled with -Dplat_file_pread=fixture_pread): the platform's own read, then,
# for reads that cover FIXTURE_FLIP_AT (a file offset), FIXTURE_FLIP=once puts a wrong byte at that offset into the
# first and FIXTURE_FLIP=always a different one into each. Covering, not starting at it: the second read of a failed
# entry from the .nup goes past the file cache in sector-aligned reads (romfs.c sha_range_direct, GitHub #105).
# FIXTURE_FLIP=refused: the first three reads find their buffer read-only. FIXTURE_STAY: the process lives on for so many
# milliseconds; every write of romfs-verified.bin is a line.
READER = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "platform/platform.h"
int64_t fixture_pread(PlatFile *f, void *buf, uint32_t n, uint64_t off) {
    static unsigned flips;
    int64_t got = plat_file_pread(f, buf, n, off);
    const char *flip = getenv("FIXTURE_FLIP"), *at = getenv("FIXTURE_FLIP_AT");
    uint64_t pos = at ? strtoull(at, NULL, 0) : 0;
    // cached: every read that starts at the offset (the cache's reads of the entry), not the aligned ones from the disk
    if (got > 0 && flip && at && !strcmp(flip, "refused")) return flips++ < 3 && pos >= off && pos < off + n ? -2 : got;
    if (got > 0 && flip && at && !strcmp(flip, "cached") && off == pos) {
        ((uint8_t *)buf)[0] ^= 0x5a;
        return got;
    }
    if (got > 0 && flip && at && strcmp(flip, "cached") && pos >= off && pos < off + (uint64_t)got &&
        (!strcmp(flip, "always") || !flips)) {
        flips++;
        ((uint8_t *)buf)[pos - off] ^= (uint8_t)flips;
    }
    return got;
}
int fixture_write_atomic(const char *path, const void *data, size_t n) {
    printf("writes %s\n", strstr(path, "romfs-verified.bin") ? "romfs-verified.bin" : path);
    return plat_file_write_atomic(path, data, n);
}
__attribute__((destructor)) static void stay(void) {
    const char *ms = getenv("FIXTURE_STAY");
    if (ms) plat_sleep_ms((uint32_t)atoi(ms)), fflush(stdout);
}
'''


def compiler():
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    own = ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe"   # the project's toolchain (Windows)
    return str(own) if os.name == "nt" and own.exists() else shutil.which("clang")


class RomfsVerify(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = compiler()
        if not cc:
            raise unittest.SkipTest("no clang (set AOD_TEST_CC)")
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-romfs-verify-")
        top = Path(cls.tmp.name)
        raw, _ = make_nup([{"kind": 0, "title_id": TITLE_ID, "version": 0, "flags": 0,
                            "files": [(n, d, int(n == "z.bin")) for n, d in PAYLOADS.items()]}])
        struct.pack_into("<I", raw, 0x80 + 0x30 + 0x10, 1)  # the synthetic tree also serves as RomFS (as test_romfs.py)
        refresh_toc_hash(raw)
        cls.nup = top / "fixture.nup"
        cls.nup.write_bytes(raw)
        expected = {"title_id": f"{TITLE_ID:016X}", "ncm_version": 0,   # as test_romfs.py's fixture
                    "exefs_sha256": {n: hashlib.sha256(d).hexdigest() for n, d in PAYLOADS.items()}}
        with Nup(cls.nup) as archive:
            expected["romfs_inventory"] = romfs_inventory(select_romfs(archive, archive.packages))
        cls.romfs = top / "romfs"
        prepare(cls.nup, cls.romfs, expected, reserve_bytes=0)
        cls.rows = {row["path"]: row for row in json.loads((cls.romfs / "index.json").read_text())["files"]}
        cls.build = top / "build"
        romfs_index.write(cls.romfs, cls.build)
        windows = os.name == "nt"
        platform = RUNTIME / "platform" / ("win32.c" if windows else "linux.c")
        if not windows:   # linux.c's clipboard needs SDL, which the test neither needs nor has (as test_romfs_mods.py)
            (cls.build / "SDL3").mkdir()
            (cls.build / "SDL3" / "SDL_clipboard.h").write_text(
                "#include <stdbool.h>\n"
                "static inline bool SDL_SetClipboardText(const char *text) { (void)text; return false; }\n")
        (cls.build / "reader.c").write_text(READER)
        libraries = (["-lbcrypt", "-lpdh", "-lpsapi", "-lrstrtmgr", "-lshell32", "-lwinmm"] if windows
                     else ["-ldl", "-pthread"])
        flags = ["-std=gnu11", "-O1", "-Wall", "-Wextra", "-ffunction-sections", "-fdata-sections",
                 *(["-D_WIN32_WINNT=0x0A00"] if windows else []),
                 "-I", str(cls.build), "-I", str(RUNTIME)]
        romfs_o = cls.build / "romfs.o"
        subprocess.run([cc, *flags, "-Dplat_file_pread=fixture_pread", "-Dplat_file_write_atomic=fixture_write_atomic",
                        "-c", str(RUNTIME / "romfs.c"), "-o", str(romfs_o)], check=True)
        cls.exe = top / ("fixture.exe" if windows else "fixture")
        subprocess.run([cc, *flags, str(romfs_o), str(cls.build / "reader.c"), str(RUNTIME / "sha256.c"),
                        str(platform), str(RUNTIME / "platform/common.c"),
                        str(ROOT / "tests/hwaoi/romfs_mods_fixture.c"), "-Wl,--gc-sections", *libraries, "-o",
                        str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="aod-game-")
        game = Path(self.dir.name)
        self.bin = game / "work" / "build" / "hwaoi196608"
        self.bin.mkdir(parents=True)
        for name in ("romfs-index.bin", "romfs-hashes.bin"):
            shutil.copy(self.build / name, self.bin)
        self.cache_dir = game / "romfs"
        self.cache_dir.mkdir()
        shutil.copy(self.romfs / "cache.bin", self.cache_dir)
        self.nup = game / "fixture.nup"
        shutil.copy(self.__class__.nup, self.nup)
        self.profile = game / "profile"

    def tearDown(self):
        self.dir.cleanup()

    def run_fixture(self, *paths, **env):
        environ = {k: v for k, v in os.environ.items() if not k.startswith(("TOTK_", "HWAOI_", "DKB_", "FIXTURE_"))}
        environ.update(FIXTURE_ROMFS=str(self.cache_dir), FIXTURE_PROFILE=str(self.profile),
                       TOTK_ROMFS_INDEX=str(self.bin / "romfs-index.bin"), HWAOI_NUP_PATH=str(self.nup), **env)
        return subprocess.run([str(self.exe), *paths], env=environ, capture_output=True, text=True, timeout=60)

    def damage(self, file: Path, at: int):
        data = bytearray(file.read_bytes())
        data[at] ^= 0x55
        file.write_bytes(bytes(data))

    def test_an_intact_entry_opens(self):
        done = self.run_fixture("raw.bin")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("file raw.bin 17 raw fixture bytes", done.stdout)
        self.assertNotIn("failed SHA-256", done.stdout)
        self.assertNotIn("read again", done.stdout)

    def test_a_changed_nup_says_to_copy_it_again(self):
        row = self.rows["raw.bin"]
        self.assertEqual(row["storage"], "nup")
        self.damage(self.nup, row["offset"] + 3)
        done = self.run_fixture("raw.bin")
        self.assertEqual(done.returncode, 70, done.stdout + done.stderr)
        self.assertIn("fatal RomFS entry raw.bin failed SHA-256: the .nup is damaged at this file", done.stdout)
        self.assertIn("from the .nup) read with SHA-256", done.stdout)

    def test_a_copy_that_stopped_before_its_end_says_how_much_is_missing(self):
        row = self.rows["zz.bin"]
        self.assertEqual(row["storage"], "nup")
        whole = self.nup.read_bytes()
        cut = row["offset"] + (1 << 20)
        self.nup.write_bytes(whole[:cut] + bytes(len(whole) - cut))
        done = self.run_fixture("zz.bin")
        self.assertEqual(done.returncode, 70, done.stdout + done.stderr)
        self.assertIn("fatal RomFS entry zz.bin failed SHA-256: the .nup was not copied to its end, its last 2 MB are empty",
                      done.stdout)
        done = self.run_fixture("raw.bin")   # a file before the missing part still opens
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_damaged_movie_does_not_end_the_game(self):
        row = self.rows["movie.bin"]
        self.assertEqual(row["storage"], "nup")
        self.damage(self.nup, row["offset"] + 50)
        for _ in range(2):   # the next start looks at it again: it is not recorded as right
            done = self.run_fixture("movie.bin")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("the movie movie.bin is damaged in the .nup; the game plays it as far as it goes", done.stdout)
            self.assertIn("file movie.bin 84 ", done.stdout)
        self.damage(self.nup, row["offset"] + 1)   # no movie any more by its first bytes
        self.assertEqual(self.run_fixture("movie.bin").returncode, 70)

    def test_a_changed_cache_says_to_build_again(self):
        row = self.rows["z.bin"]
        self.assertEqual(row["storage"], "cache")
        self.damage(self.cache_dir / "cache.bin", row["offset"] - self.nup.stat().st_size + 5)
        done = self.run_fixture("z.bin")
        self.assertEqual(done.returncode, 70, done.stdout + done.stderr)
        self.assertIn("fatal RomFS entry z.bin failed SHA-256: the build's cache.bin changed since the setup made it",
                      done.stdout)

    def test_one_wrong_read_plays_on(self):
        done = self.run_fixture("raw.bin", FIXTURE_FLIP="once", FIXTURE_FLIP_AT=str(self.rows["raw.bin"]["offset"]))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("raw.bin was read right the second time", done.stdout)
        self.assertIn("file raw.bin 17 raw fixture bytes", done.stdout)

    def test_the_second_read_comes_from_the_disk(self):
        done = self.run_fixture("raw.bin", FIXTURE_FLIP="once", FIXTURE_FLIP_AT=str(self.rows["raw.bin"]["offset"]))
        self.assertIn("read again from the disk, past the file cache", done.stdout)
        self.assertIn("raw.bin was read right the second time, from the disk", done.stdout)

    def test_a_damaged_file_cache_stops_with_its_cause(self):
        # The disk holds the right bytes, the reads through the cache give wrong ones every time: the game must not play
        # on with them nor record the entry as verified (Codex's review of 0.4.3).
        offset = self.rows["raw.bin"]["offset"]
        if offset % 4096 == 0:
            self.skipTest("the entry starts on a sector: the disk's own read would start at it too")
        done = self.run_fixture("raw.bin", FIXTURE_FLIP="cached", FIXTURE_FLIP_AT=str(offset))
        self.assertEqual(done.returncode, 70, done.stdout + done.stderr)
        self.assertIn("the .nup on the drive is right, but the copy of it the system keeps in memory", done.stdout)
        self.assertNotIn("playing on", done.stdout)

    def test_loading_does_not_wait_for_the_note_of_what_was_verified(self):
        # Up to 0.4.5 each first open wrote and flushed the file on the thread that loads.
        names = ["movie.bin", "raw.bin", "z.bin", "zz.bin"]
        done = self.run_fixture(*names, FIXTURE_STAY="5000")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(lines.count("writes romfs-verified.bin"), 1, done.stdout)
        self.assertEqual(lines[-1], "writes romfs-verified.bin", "a file was opened after a write: " + done.stdout)
        self.assertIn(f"RomFS: 4 of {len(self.rows)} entries already verified", self.run_fixture("raw.bin").stdout)

    def test_a_read_whose_buffer_was_read_only_is_made_again(self):
        # memory.c makes idle memory read-only; a read that takes longer than its hold of 5 s meets that. It ended the game.
        done = self.run_fixture("raw.bin", FIXTURE_FLIP="refused", FIXTURE_FLIP_AT=str(self.rows["raw.bin"]["offset"]))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("refused, the buffer is not writable: once more", done.stdout)
        self.assertIn("file raw.bin 17 raw fixture bytes", done.stdout)

    def test_bytes_that_change_at_every_read(self):
        done = self.run_fixture("raw.bin", FIXTURE_FLIP="always", FIXTURE_FLIP_AT=str(self.rows["raw.bin"]["offset"]))
        self.assertEqual(done.returncode, 70, done.stdout + done.stderr)
        self.assertIn("every read of it from the .nup gives other bytes", done.stdout)


if __name__ == "__main__":
    unittest.main()
