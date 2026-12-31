"""The generator lifts again only the chunks whose inputs changed (recomp/gen.py chunk-cache.json).

On the real game (2026-12-26): removing one patch site lifted 1 chunk of 362 in 3.3 s instead of 27.8 s, and the
result was byte for byte the full generation's; putting it back gave the original files again.

The cache knows a chunk by its size and time alone, so the setup (compiler/backend.py) checks the files' hashes before
the generator may use it: BackendRepairTests runs the setup with the real generator on a module made here.
"""
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "recomp")]
import gen  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_compiler_cache import backend, cache, game_folder  # noqa: E402

COMMON = {"generator": "g", "module": "main", "base": 0x7000000000, "bytes": "b", "starts": "s",
          "opts": {"reg_locals": 8, "callee_saved": True}, "page": 0x7100000000,
          "sets": [["hwaoi_display", "HWAOI_DISPLAY", 1]]}
FNS = [(0x1000, 0x1040), (0x1040, 0x1100)]


class ChunkCacheTests(unittest.TestCase):
    def key(self, common=COMMON, number=3, fns=FNS, sites=None, spins=None):
        return gen.chunk_key_of(common, number, fns, sites or {}, spins or {})

    def test_only_what_the_chunk_reads_changes_its_key(self):
        base = self.key(sites={0x1010: (0, [0xD503201F])})
        # A site, or a spin wait, in another chunk's range leaves this one alone
        self.assertEqual(base, self.key(sites={0x1010: (0, [0xD503201F]), 0x2000: (0, [1])}))
        self.assertEqual(base, self.key(sites={0x1010: (0, [0xD503201F])}, spins={0x0FFC: 0x0F00}))
        self.assertEqual(base, self.key(sites={0x1010: (0, [0xD503201F]), 0x1100: (0, [1])}))   # end is outside
        # What it reads does change it
        for other in (self.key(sites={0x1010: (0, [0xD503201E])}),           # another replacement word
                      self.key(sites={0x1010: (1, [0xD503201F])}),           # another set
                      self.key(sites={0x1010: (0, [0xD503201F]), 0x1000: (0, [1])}),   # a new site at its start
                      self.key(sites={0x1010: (0, [0xD503201F])}, spins={0x10FC: 0x1040}),
                      self.key(sites={0x1010: (0, [0xD503201F])}, number=4),
                      self.key(sites={0x1010: (0, [0xD503201F])}, fns=FNS[:1]),
                      self.key(common={**COMMON, "generator": "another"}, sites={0x1010: (0, [0xD503201F])}),
                      self.key(common={**COMMON, "bytes": "another"}, sites={0x1010: (0, [0xD503201F])}),
                      self.key(common={**COMMON, "starts": "another"}, sites={0x1010: (0, [0xD503201F])}),
                      self.key(common={**COMMON, "sets": COMMON["sets"] + [["x", "X", 0]]},
                               sites={0x1010: (0, [0xD503201F])}),
                      self.key(common={**COMMON, "opts": {"reg_locals": 0, "callee_saved": True}},
                               sites={0x1010: (0, [0xD503201F])})):
            self.assertNotEqual(base, other)

    def test_a_chunk_file_that_changed_is_lifted_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "main_0003.c"; path.write_text("// chunk\n")
            st = path.stat()
            record = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
            self.assertTrue(gen.unchanged_file(path, record))
            path.write_text("// edited by hand\n")
            later = time.time_ns() + 10**9; os.utime(path, ns=(later, later))
            self.assertFalse(gen.unchanged_file(path, record))
            path.unlink()
            self.assertFalse(gen.unchanged_file(path, record))

    def test_a_torn_cache_is_no_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / gen.CHUNK_CACHE
            self.assertEqual(gen.read_chunk_cache(path), {})
            for torn in ("", '{"format": 1, "chu', "[]", '{"chunks": []}'):
                path.write_text(torn)
                self.assertEqual(gen.read_chunk_cache(path), {})
            path.write_text(json.dumps({"format": 1, "chunks": {"main_0000.c": {"key": "k"}}}))
            self.assertEqual(gen.read_chunk_cache(path), {"main_0000.c": {"key": "k"}})

    def test_the_generator_identity_covers_its_sources(self):
        names = [p.name for p in sorted((ROOT / "recomp").glob("*.py"))]
        self.assertIn("gen.py", names)
        self.assertIn("lifter.py", names)
        self.assertRegex(gen.generator_identity(), r"^[0-9a-f]{64}$")


def synthetic_module(functions=4):
    """An uncompressed NSO: a first word, the MOD0 offset, then `functions` small functions, each called by the one
    before it (add x0, x0, #n; bl next; ret), which is how the generator finds all but the first."""
    code = [0x14000002, 0]                                   # b first function; the MOD0 offset, below
    for i in range(functions):
        last = i == functions - 1
        code += [0x91000000 | (i + 1) << 10, 0xD503201F if last else 0x94000002, 0xD65F03C0]   # add; nop or bl +8; ret
    mod0, dynamic = 0x1000, 0x2000
    code[1] = mod0
    rodata = b"MOD0" + struct.pack("<6i", *([dynamic - mod0] * 3), -mod0, -mod0, 0)   # no .eh_frame_hdr
    data = struct.pack("<QQ", 0, 0)                          # DT_NULL
    head, body = bytearray(0x100), b""
    head[:4] = b"NSO0"
    for i, (at, segment) in enumerate(((0, struct.pack(f"<{len(code)}I", *code)), (mod0, rodata), (dynamic, data))):
        struct.pack_into("<III", head, 0x10 + i * 0x10, len(head) + len(body), at, len(segment))
        struct.pack_into("<I", head, 0x60 + i * 4, len(segment))
        body += segment
    return bytes(head) + body


@unittest.skipUnless(os.name == "nt" or sys.platform.startswith("linux"), "Windows or Linux compiler workflow")
class BackendRepairTests(unittest.TestCase):
    """A PC that loses its power can leave a file with its size and time but zeros for its bytes."""

    def generate(self, output, exefs):
        """What tools/hwaoi.py generate does, with one function per chunk."""
        out = output / "work/generated/hwaoi196608-full"; hwaoi = backend.hwaoi
        (exefs / "main").write_bytes(synthetic_module())
        hwaoi.prepare_generated(out, {"exefs_sha256": {"main": "fixture"}})
        hwaoi.save_json(out / "hwaoi-generation.json", {"status": "generating"})
        ran = subprocess.run([sys.executable, str(ROOT / "recomp/gen.py"), "--exefs", str(exefs), "--out", str(out),
                              "--modules", "main", "--chunk-fns", "1", "--jobs", "1"], capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        kept = re.search(r"(\d+) chunks unchanged since they were made", ran.stderr)
        self.kept = int(kept[1]) if kept else 0
        hwaoi.save_json(out / "hwaoi-generation.json", {"status": "pass", "input_sha256": hwaoi.sha256(out / "hwaoi-input.json")})

    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        started = game_folder(Path(folder.name), self.generate); self.game = started.__enter__()
        self.addCleanup(started.__exit__, None, None, None)
        self.run_setup()
        self.chunks = sorted((self.game.generated / "main").glob("main_0*.c"))
        self.good = [p.read_bytes() for p in self.chunks]
        self.times = [p.stat().st_mtime_ns for p in self.chunks]
        self.assertGreaterEqual(len(self.chunks), 3)

    def run_setup(self):
        self.game.calls.clear()
        self.assertEqual(self.game.main(), (0, ""))
        return list(self.game.calls)

    def record(self):
        return cache.read_record(self.game.out / backend.STATE)

    def lose_bytes(self):
        path = self.chunks[1]; st = path.stat()
        path.write_bytes(bytes(st.st_size))
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual((path.stat().st_size, path.stat().st_mtime_ns), (st.st_size, st.st_mtime_ns))
        return path

    def assert_repaired(self, kept=None):
        self.assertEqual([p.read_bytes() for p in self.chunks], self.good)
        self.assertEqual(self.record()["generated_files"]["main/main_0001.c"], cache.digest(self.chunks[1]))
        self.assertEqual(self.kept, len(self.chunks) - 1 if kept is None else kept)
        # Only the damaged chunk is a new file: the objects made from the others stay good
        now = [p.stat().st_mtime_ns for p in self.chunks]
        self.assertEqual([i for i, t in enumerate(now) if t != self.times[i]], [1])
        self.assertEqual(self.run_setup(), ["build"])

    def test_a_chunk_that_lost_its_bytes_is_made_again(self):
        self.lose_bytes()
        self.assertEqual(self.run_setup(), ["generate", "build"])
        self.assert_repaired()

    def test_another_generation_key_checks_the_old_chunks_first(self):
        # An update: no hash is compared to decide that the generator has to run. The bytes themselves are read, also
        # when the hash record (work/file-hashes.json) was written before the power went and answers for them
        path = self.lose_bytes(); st = path.stat()
        record = self.game.out / cache.Hashes.RECORD; known = cache.read_record(record)
        known["files"][os.path.normcase(str(path.resolve()))] = [
            st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, self.record()["generated_files"]["main/main_0001.c"]]
        record.write_text(json.dumps(known))
        self.game.manifest["files"]["source/tools/check_content.py"] = self.game.put(
            "bundle/source/tools/check_content.py", b"of another version")
        self.assertEqual(self.run_setup(), ["generate", "build"])
        self.assert_repaired()

    def test_without_a_record_no_chunk_is_taken_on_trust(self):
        self.lose_bytes()
        (self.game.out / backend.STATE).write_bytes(bytes(600))
        self.assertEqual(self.run_setup(), ["generate", "build"])
        self.assert_repaired(kept=0)

    def test_zeros_that_version_0_4_8_recorded_as_good_are_found(self):
        path = self.lose_bytes()
        state = self.record(); state["generated_files"]["main/main_0001.c"] = cache.digest(path)
        state.pop("generated_checked", None)
        backend.save(self.game.out / backend.STATE, state)
        self.assertEqual(self.run_setup(), ["generate", "build"])
        self.assert_repaired()

    def test_a_generation_that_was_stopped_goes_on(self):
        # Its marker is another one than the last record's: it stays, or the generator refuses the folder for good
        (self.game.generated / "hwaoi-input.json").write_text(
            json.dumps({"exefs_sha256": {"main": "fixture"}, "code_patch_profile": {"sha256": "new"}}))
        (self.game.generated / "hwaoi-generation.json").write_text('{"status": "generating"}')
        self.lose_bytes()
        self.assertEqual(self.run_setup(), ["generate", "build"])
        self.assert_repaired()

    def test_nothing_changed_reads_no_generated_file(self):
        read = []; real = cache.digest
        (self.game.out / cache.Hashes.RECORD).unlink()
        with patch.object(cache.Hashes, "RACY_NS", -10**12), \
             patch.object(cache, "digest", side_effect=lambda p: read.append(Path(p)) or real(p)):
            self.run_setup()
            self.assertTrue(set(self.chunks) <= set(read))
            read.clear()   # the hash record has every file now
            self.assertEqual(self.run_setup(), ["build"])
        self.assertEqual([p for p in read if p.is_relative_to(self.game.generated)], [])


if __name__ == "__main__":
    unittest.main()
