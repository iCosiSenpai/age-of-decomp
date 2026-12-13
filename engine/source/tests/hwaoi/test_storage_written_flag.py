"""A storage binding counts as written exactly when its shader can store into it.

The runtime binds the buffers of an NVN 2 compute shader with the flags the translator reports: bit 0 makes the range go
back to guest memory at the end of the submission (vk_exec_draw.c ssbo_info, vk_mem_gpu_wrote). Without it the game
never sees what the GPU wrote; with it on a buffer that is only read, the range is copied for nothing. The census of the
game's 340 translated compute shaders (2026-12-13) found the two in step: 633 of 663 bindings are stored to and say so,
the other 30 are read alone and do not. The shaders here are original hand-assembled Maxwell (storage_candidates_fixture):
no game bytes. Checked: a copy's source is not marked and its destination is; so are two possible sources of one load;
a buffer whose content gives the index of a store is a candidate of that store (translator patch 0015 looks for the pointer
in everything the address is made of), is stored to in the SPIR-V and stays marked; and for every binding the flag and
the module's stores agree. The same check fails on a report with one written flag taken away.
"""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import storage_candidates_fixture as fixture  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain
import aod_toolchain  # noqa: E402

EXE = aod_toolchain.XLATE
WRITTEN, GUARDED = 1, 0x80
OP_LOAD, OP_STORE = 61, 62
STORAGE_CLASSES = (2, 12)   # Uniform (a BufferBlock, as the translator declares them) and StorageBuffer


def indexed_store():
    """The word at the pointer c0[4..5] is added to the pointer c0[8..9], and c0[10] is stored there."""
    f = fixture
    return f.pack([f.movc(0, 0, 4), f.movc(1, 0, 5), f.global_memory(False, 2, 0), f.movi(3, 0),
                   f.iaddc(4, 2, 0, 8, cc=True), f.iaddc(5, 3, 0, 9, carry=True), f.movc(6, 0, 10),
                   f.global_memory(True, 6, 4), f.EXIT])


PROGRAMS = {"copy": fixture.shader_bytes(False), "copy_c1_offset": fixture.shader_bytes(True),
            "two_sources": fixture.two_base_bytes(), "indexed_store": indexed_store()}


def stores_and_loads(data):
    """The bindings of the module's storage and uniform blocks it stores to (atomics included), and those it loads."""
    words = struct.unpack(f"<{len(data) // 4}I", data)
    assert words[0] == 0x07230203
    at, binding, blocks, chains, stored, loaded = 5, {}, set(), {}, set(), set()
    while at < len(words):
        count, op = words[at] >> 16, words[at] & 0xffff
        assert count and at + count <= len(words)
        o = words[at + 1:at + count]
        if op == 71 and o[1] == 33:
            binding[o[0]] = o[2]
        elif op == 59 and o[2] in STORAGE_CLASSES:
            blocks.add(o[1])
        elif op in (65, 66):      # OpAccessChain, OpInBoundsAccessChain
            chains[o[1]] = o[2]
        elif op in (OP_LOAD, OP_STORE) or 227 <= op <= 242:
            pointer = o[0] if op in (OP_STORE, 228) else o[2]
            block = chains.get(pointer)
            if block in blocks:
                (loaded if op in (OP_LOAD, 227) else stored).add(binding[block])
        at += count
    return stored, loaded


def disagreements(report, module):
    """Bindings whose flag and whose stores in the module do not agree."""
    stored, _ = stores_and_loads(module)
    return [b["binding"] for b in report["sbufs"] if bool(b["flags"] & WRITTEN) != (b["binding"] in stored)]


@unittest.skipUnless(EXE.is_file() or aod_toolchain.REQUIRE_XLATE,
                     f"translator not built: {EXE} (py tools/engine.py translator)")
class StorageWrittenFlagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="storage-written-")
        cls.folder = folder = Path(cls.tmp.name)
        requests = []
        for name, code in PROGRAMS.items():
            (folder / f"{name}.bin").write_bytes(code)
            job = dict(key=name, stage="cs", code=str(folder / f"{name}.bin"), debug=False, c1=struct.pack("<2I", 32, 0).hex(),
                       local=[1, 1, 1], shared=0, c0=[0, 0, 0, 0], c0_version=2, c0_roots=[12, 0, 0, 0, 0, 0, 0, 0],
                       storage_candidates_version=1)
            requests.append(json.dumps(dict(job=job, out=str(folder))))
        cls.result = subprocess.run([str(EXE), "--serve"], input="\n".join(requests) + "\n", capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=120, env=dict(os.environ))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def shader(self, name):
        return (json.loads((self.folder / f"{name}.res.json").read_text(encoding="utf-8")),
                (self.folder / f"{name}.spv").read_bytes())

    def flags(self, name):
        report, module = self.shader(name)
        for b in report["sbufs"]:
            self.assertTrue(b["flags"] & GUARDED)
        stored, loaded = stores_and_loads(module)
        return {b["cb_offset"]: (b["flags"] & WRITTEN, b["binding"] in stored, b["binding"] in loaded)
                for b in report["sbufs"] if b["cb_slot"] == 0}

    def test_every_case_translates(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)
        self.assertEqual(self.result.stdout.splitlines(), [f"ok {k}" for k in PROGRAMS], self.result.stderr)

    def test_a_buffer_only_read_is_not_marked(self):
        for name, sources in (("copy", (4,)), ("copy_c1_offset", (4,)), ("two_sources", (4, 6))):
            with self.subTest(shader=name):
                flags = self.flags(name)
                self.assertEqual({word: flags[word] for word in sources}, {word: (0, False, True) for word in sources})

    def test_a_buffer_stored_to_is_marked(self):
        for name in PROGRAMS:
            with self.subTest(shader=name):
                written, stored, _ = self.flags(name)[8]
                self.assertEqual((written, stored), (WRITTEN, True))

    def test_a_candidate_of_a_store_stays_marked(self):
        self.assertEqual(self.flags("indexed_store")[4], (WRITTEN, True, True))

    def test_flag_and_stores_agree(self):
        for name in PROGRAMS:
            with self.subTest(shader=name):
                report, module = self.shader(name)
                self.assertEqual(disagreements(report, module), [])
                for b in report["sbufs"]:   # and a written buffer that lost its flag is noticed
                    if b["flags"] & WRITTEN:
                        b["flags"] &= ~WRITTEN
                        self.assertEqual(disagreements(report, module), [b["binding"]])
                        b["flags"] |= WRITTEN


if __name__ == "__main__":
    unittest.main()
