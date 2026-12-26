"""The generator lifts again only the chunks whose inputs changed (recomp/gen.py chunk-cache.json).

On the real game (2026-12-26): removing one patch site lifted 1 chunk of 362 in 3.3 s instead of 27.8 s, and the
result was byte for byte the full generation's; putting it back gave the original files again.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "recomp")]
import gen  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
