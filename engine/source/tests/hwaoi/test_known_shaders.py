"""Shaders the game is known to use are prepared when it registers them (runtime/vk_known.c, Age of Decomp), and the tool
that makes their list from what the game recorded in play (tools/known_shaders.py)."""
from pathlib import Path
import hashlib
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
sys.path.insert(0, str(ROOT / "tools"))
import known_shaders as tool  # noqa: E402


def filled(size, at):
    out = bytearray(size)
    for place, value in at.items():
        out[int(place[1:])] = value
    return bytes(out)


def answers(**at):
    return filled(tool.PACKED, at)


def state(**at):
    return filled(tool.STATE_END - tool.STATE, at)


class KnownShadersTests(unittest.TestCase):
    @unittest.skipUnless(CC.is_file() and (aod_toolchain.GPU_DEPS / "include/vulkan/vulkan.h").is_file(),
                         "C compiler and the Vulkan headers required (aod_toolchain)")
    def test_both_halves_of_a_draw_are_prepared_once(self):
        with tempfile.TemporaryDirectory(prefix="aod-known-") as temporary:
            folder = Path(temporary)

            def build(uses):
                (folder / "list.h").write_text(tool.render(uses), encoding="utf-8")
                done = subprocess.run(
                    [str(CC), "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-I", str(folder), "-I",
                     str(ROOT / "runtime"), "-I", str(aod_toolchain.GPU_DEPS / "include"),
                     "-I", str(aod_toolchain.GPU_DEPS / "include/vma"), '-DVK_KNOWN_LIST="list.h"',
                     str(ROOT / "tests/hwaoi/known_shaders_fixture.c"),
                     str(ROOT / "runtime/vk_known.c"), "-o", str(folder / "fixture.exe")],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

            def run(*args):
                done = subprocess.run([str(folder / "fixture.exe"), *args], capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                return done.stdout.split()
            build({(((tool.CS, 1), answers()), None, None)})
            ids = [int(x, 16) for x in run("hashes")]
            self.assertEqual(len(set(ids)), 4)
            vs, fs, other, cs = (tool.VS, ids[0]), (tool.FS, ids[1]), (tool.FS, ids[2]), (tool.CS, ids[3])
            build({((vs, answers(_96=1)), (fs, answers(_3=3)), None), ((vs, answers(_96=1)), (fs, answers(_3=4)), None),
                   ((vs, answers()), (other, answers(_3=3)), state(_0=0x7a, _32=0x82, _36=1, _43=2)), ((cs, answers(_0=8)), None, None)})
            self.assertIn("checked", run())
            self.assertIn("off", run("off"))

    def test_the_tool_joins_the_recorded_files_and_adds_to_the_list(self):
        code = [hashlib.sha256(b"code %d" % i).digest() for i in range(4)]
        ids = [hashlib.sha256(b"input %d" % i).digest() for i in range(5)]
        state = [answers(_96=2), answers(_3=3, _136=1), answers(_3=4), answers(_140=8, _147=0), answers(_1=1)]
        stage = [tool.VS, tool.FS, tool.FS, tool.CS, tool.FS]
        with tempfile.TemporaryDirectory(prefix="aod-known-tool-") as temporary:
            folder = Path(temporary)
            rows = b"".join(struct.pack("<I", stage[i]) + code[min(i, 3) if i != 4 else 1] + ids[i] + state[i] + b"\0" for i in range(5))
            (folder / "shader-answers.bin").write_bytes(b"TOTKSANS" + struct.pack("<II", 2, tool.ANSWER) + rows)
            keys = [(ids[0], ids[1], 1), (ids[0], ids[2], 1), (ids[0], bytes(32), 0), (ids[0], ids[1], 1), (ids[0], b"x" * 32, 1)]
            whole = bytes(16) + globals()["state"](_0=0x7a, _43=2, _300=7)
            (folder / "pipeline-keys.bin").write_bytes(
                b"TOTKPKEY" + struct.pack("<II", 3, 424) + b"".join(v + f + struct.pack("<II", h, 0) + bytes(424 - 72) for v, f, h in keys) +
                ids[0] + ids[1] + struct.pack("<II", 1, 0) + whole)
            # The vertex stage is registered twice with different control blocks, and the first one is enough; fragment 2 not
            # at all in this start.
            (folder / "map.txt").write_text("".join(f"{k:016x} {s} {c.hex()}\n" for k, s, c in (
                (7, tool.VS, code[0]), (9, tool.VS, code[0]), (5, tool.FS, code[1]), (3, tool.CS, code[3]), (1, tool.FS, b"y" * 32))))
            names = tool.read_maps([folder / "map.txt"])
            uses, lost = tool.read_build(folder, names)
            v7, f5 = ((tool.VS, 7), state[0]), ((tool.FS, 5), state[1])
            self.assertEqual(uses, {(v7, f5, None), (v7, f5, whole[16:]), (v7, None, None), (((tool.CS, 3), state[3]), None, None)})
            self.assertEqual(lost, 2)
            # A second start, into another battle: it has vertex 9 only, and fragment 2, which it registers as 11 and 12.
            (folder / "two.txt").write_text("".join(f"{k:016x} {s} {c.hex()}\n" for k, s, c in (
                (9, tool.VS, code[0]), (12, tool.FS, code[2]), (11, tool.FS, code[2]))))
            both = tool.read_maps([folder / "map.txt", folder / "two.txt"])
            self.assertEqual((both[tool.VS, code[0]], both[tool.FS, code[2]], both[tool.FS, code[1]]), ([9], [11, 12], [5]))
            text = tool.render(uses)
            self.assertEqual(tool.read_list(text), uses)
            more = uses | {(v7, ((tool.FS, 2), state[4]), None)}
            self.assertEqual(tool.read_list(tool.render(tool.read_list(text) | more)), more)

    def test_the_list_in_the_repository_is_sound_and_holds_numbers_only(self):
        text = tool.LIST.read_text(encoding="utf-8")
        uses = tool.read_list(text)
        self.assertEqual(tool.render(uses), text)          # sorted ids, as vk_known.c searches them
        self.assertGreater(len(uses), 400)
        self.assertNotIn('"', text)
        self.assertLess(len(text), 1 << 20)
        self.assertTrue(all(a[0][0] in (tool.VS, tool.CS) and (b is None or (a[0][0] == tool.VS and b[0][0] == tool.FS)) for a, b, _state in uses))


if __name__ == "__main__":
    unittest.main()
