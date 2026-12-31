"""Independent decoding of native-size patches and strict preset/refusal checks."""
import os
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "recomp"))
import hwaoi
import patches


def compiler():
    """A C compiler for the two tests that build a small program: AOD_TEST_CC, the project's toolchain, or clang."""
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    for own in (ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe",        # the project's (Windows)
                aod_toolchain.CLANG):  # the upstream layout
        if os.name == "nt" and own.is_file():
            return str(own)
    return shutil.which("clang")


class A64:
    """Runs a patch site's replacement words (capstone's text of them) on a little guest memory, so that a test sees
    what they do and not only what they are. Only the instructions the sites below use; anything else fails the test."""
    def __init__(self, memory, x=None, v=None):
        self.mem = memory                                  # {address: bytearray}
        self.x = dict(x or {})                             # general registers, 64 bits
        self.v = {n: bytes(q) for n, q in (v or {}).items()}   # vector registers, 16 bytes

    def at(self, address, size):
        for base, block in self.mem.items():
            if base <= address and address + size <= base + len(block):
                return block, address - base
        raise AssertionError(f"access outside the test's memory at {address:#x}")

    def reg(self, name):
        if name in ("wzr", "xzr"):
            return 0
        value = self.x[int(name[1:])]
        return value & (0xffffffff if name[0] == "w" else (1 << 64) - 1)

    def put(self, name, value):
        self.x[int(name[1:])] = value & (0xffffffff if name[0] == "w" else (1 << 64) - 1)

    def lanes(self, name):
        return list(struct.unpack("<4I", self.v[int(name.split(".")[0][1:])]))

    def putv(self, name, lanes):
        self.v[int(name.split(".")[0][1:])] = struct.pack("<4I", *lanes)

    def run(self, text):
        import re
        for line in text:
            op, _, rest = line.partition(" ")
            memory = re.search(r"\[(\w+)(?:, (?:#(-?\w+)|(x\d+)))?\]", rest)
            args = [a.strip() for a in re.sub(r"\[.*", "", rest).split(",") if a.strip()]
            imm = int(args[-1][1:], 0) if args and args[-1].startswith("#") and "." not in args[-1] else None
            size = {"w": 4, "x": 8, "s": 4, "q": 16}
            if op == "swpal":      # swpal w<new>, w<old>, [x<address>]
                block, off = self.at(self.reg(memory.group(1)), 4)
                old = int.from_bytes(block[off:off + 4], "little")
                block[off:off + 4] = self.reg(args[0]).to_bytes(4, "little")
                self.put(args[1], old)
            elif op in ("ldsetal", "ldclral", "casal"):   # w<bits>, w<old>, [x<address>]; casal w<expected>, w<new>
                block, off = self.at(self.reg(memory.group(1)), 4)
                old, a, b = int.from_bytes(block[off:off + 4], "little"), self.reg(args[0]), self.reg(args[1])
                new = old | a if op == "ldsetal" else old & ~a if op == "ldclral" else b if old == a else old
                block[off:off + 4] = new.to_bytes(4, "little")
                got = args[0] if op == "casal" else args[1]
                if got != "wzr":
                    self.put(got, old)
            elif memory:
                address = self.reg(memory.group(1)) + int(memory.group(2) or "0", 0)
                address += self.reg(memory.group(3)) if memory.group(3) else 0
                for a in args:
                    width = {"b": 1, "h": 2}.get(op[-1], size[a[0]])
                    block, off = self.at(address, width)
                    if op.startswith("ld"):
                        data = bytes(block[off:off + width])
                        if a[0] in "sq":
                            self.v[int(a[1:])] = data.ljust(16, b"\0")
                        else:
                            self.put(a, int.from_bytes(data, "little"))
                    else:
                        assert op in ("str", "strh", "stp", "stlr") and a[0] in "wxs", line
                        block[off:off + width] = self.v[int(a[1:])][:4] if a[0] == "s" else self.reg(a).to_bytes(width, "little")
                    address += width
            elif op == "dup":
                self.putv(args[0], [self.reg(args[1])] * 4)
            elif op == "cmeq":
                self.putv(args[0], [0xffffffff * (a == b) for a, b in zip(self.lanes(args[1]), self.lanes(args[2]))])
            elif op == "umaxv":
                self.putv(args[0], [max(self.lanes(args[1])), 0, 0, 0])
            elif op == "fadd" and args[0].endswith(".4s"):
                a, b = (struct.unpack("<4f", self.v[int(n.split(".")[0][1:])]) for n in args[1:])
                self.v[int(args[0].split(".")[0][1:])] = struct.pack("<4f", *(p + q for p, q in zip(a, b)))
            elif op in ("fmul", "fadd", "fsub", "fdiv") and args[0][0] == "s":
                a, b = (struct.unpack("<f", self.v[int(n[1:])][:4])[0] for n in args[1:])
                self.v[int(args[0][1:])] = struct.pack("<f", a * b if op == "fmul" else a + b if op == "fadd" else a - b
                                                       if op == "fsub" else a / b).ljust(16, b"\0")
            elif op == "scvtf":
                n = self.reg(args[1])
                self.v[int(args[0][1:])] = struct.pack("<f", n - (n >> 31 << 32)).ljust(16, b"\0")
            elif op == "bsl":   # 8 bytes: the mask's bits choose the second register's, the others the third's
                mask, a, b = (int.from_bytes(self.v[int(n.split(".")[0][1:])][:8], "little") for n in args)
                self.v[int(args[0].split(".")[0][1:])] = (mask & a | ~mask & b).to_bytes(8, "little").ljust(16, b"\0")
            elif op in ("orr", "and") and args[0][0] == "v":   # 16 bytes, or 8 with the upper ones cleared
                lanes = [a | b if op == "orr" else a & b for a, b in zip(self.lanes(args[1]), self.lanes(args[2]))]
                self.putv(args[0], lanes[:2] + [0, 0] if args[0].endswith(".8b") else lanes)
            elif op == "fmov" and args[1].startswith("#"):
                self.v[int(args[0][1:])] = struct.pack("<f", float(args[1][1:])).ljust(16, b"\0")
            elif op == "fmov" and args[0][0] == "w":
                self.put(args[0], int.from_bytes(self.v[int(args[1][1:])][:4], "little"))
            elif op == "fmov" and args[1][0] == "w":
                self.v[int(args[0][1:])] = self.reg(args[1]).to_bytes(4, "little").ljust(16, b"\0")
            elif op == "clz":
                self.put(args[0], (32 if args[1][0] == "w" else 64) - self.reg(args[1]).bit_length())
            elif op == "neg":
                self.put(args[0], -self.reg(args[1]))
            elif op == "mov" and imm is not None:
                self.put(args[0], imm)
            elif op == "adrp":
                self.put(args[0], imm)
            elif op == "movk":     # movk w10, #0x203, lsl #16
                shift = int(args[2][5:]) if len(args) > 2 else 0
                part = int(args[1][1:], 0)
                self.put(args[0], self.reg(args[0]) & ~(0xffff << shift) | part << shift)
            elif op == "addv":
                self.putv(args[0], [sum(self.lanes(args[1])) & 0xffffffff, 0, 0, 0])
            elif op == "fabs":
                self.v[int(args[0][1:])] = struct.pack("<f", abs(struct.unpack("<f", self.v[int(args[1][1:])][:4])[0])).ljust(16, b"\0")
            elif op == "madd":
                self.put(args[0], self.reg(args[1]) * self.reg(args[2]) + self.reg(args[3]))
            elif op == "nop":
                pass
            elif op in ("add", "sub", "and", "orr", "eor", "lsr", "bic"):
                a, b = self.reg(args[1]), int(args[2][1:], 0) if args[2].startswith("#") else self.reg(args[2])
                if args[-1].startswith("lsl #"):
                    b <<= int(args[-1][5:])
                self.put(args[0], {"add": a + b, "sub": a - b, "and": a & b, "orr": a | b, "eor": a ^ b,
                                   "lsr": a >> b, "bic": a & ~b}[op])
            else:
                raise AssertionError(f"the test's interpreter does not know: {line}")


class DisplaySettingsTests(unittest.TestCase):
    def table(self):
        return patches.load(ROOT / "recomp/patches-hwaoi196608-display.txt",
                            [("main", 0x7000000000, 0x29a0000), ("sdk", 0x7002c00000, 0xff0000)])

    def test_hash_and_every_displaced_instruction_are_required(self):
        table = self.table()
        words = {off: row[2] for off, row in table.sites["main"].items()}
        class Module:
            sha256 = json.loads(hwaoi.PROFILE.read_text())["modules"]["main"]
            def code(self, address, length):
                return struct.pack("<I", words[address])
        module = Module()
        with patch("hwrecomp.nso.Nso", return_value=module):
            self.assertTrue(hwaoi.display_profile(Path("unused")).is_file())
            for address in words:
                words[address] ^= 1
                with self.assertRaisesRegex(ValueError, "instruction mismatch"):
                    hwaoi.display_profile(Path("unused"))
                words[address] ^= 1
            module.sha256 = "0" * 64
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                hwaoi.display_profile(Path("unused"))

    def test_page_loads_and_region_depth(self):
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        dis.detail = True
        table = self.table()
        rows = table.for_module("main", 0x7000000000)
        def instructions(off):
            # Every replacement is lifted at the original PC by the generator.
            return [next(dis.disasm(struct.pack("<I", w), 0x7000000000 + off))
                    for w in rows[0x7000000000 + off][1]]
        expected = {0x1af1cf4: ("x9", 0x80), 0x1af34a4: ("x9", 0x80),
                    0x1af1b20: ("x10", 0x88), 0x1af1cf0: ("x8", 0x88),
                    0x1af3318: ("x8", 0x88), 0x1af332c: ("x8", 0x88),
                    0x1af3338: ("w8", 0x8c), 0x1af4170: ("w3", 0x88),
                    0x1af4174: ("w4", 0x8c), 0x1e62d68: ("w1", 0x88),
                    0x1e62d6c: ("w2", 0x8c), 0x1e62d8c: ("w1", 0x88),
                    0x1e62d90: ("w2", 0x8c), 0x1e63780: ("x8", 0x88), 0x19eb098: ("x12", 0x98),
                    0x1af1af8: ("x9", 0xa0),
                    # the presented window's size (GitHub #8, 32:9): the three writers of descriptor +0x1ac
                    0x6fd25c: ("x13", 0x90), 0x6fd974: ("x10", 0x90), 0x19eb054: ("x11", 0x90)}
        for off, (register, offset) in expected.items():
            first, load, *_ = instructions(off)
            self.assertEqual(first.mnemonic, "adrp")
            self.assertEqual(first.operands[1].imm, table.page)
            self.assertEqual(load.mnemonic, "ldr")
            self.assertEqual(load.reg_name(load.operands[0].reg), register)
            self.assertEqual(load.operands[1].mem.disp, offset)
            self.assertEqual(load.reg_name(load.operands[1].mem.base), "x" + register[1:])
        shift = instructions(0x1af332c)[2]
        self.assertEqual((shift.mnemonic, shift.operands[2].imm), ("lsl", 32))
        self.assertNotIn(0x1af3348, table.sites["main"])  # retain depth=1, not packed height
        for off in (0x1af1d00, 0x1af34b0, 0x1af1b28, 0x1af1cfc, 0x1af3324, 0x1e6378c, 0x19eb09c,
                    0x1af1afc, 0x1af1b00, 0x6fd260, 0x6fd978, 0x19eb060):
            self.assertEqual(instructions(off)[0].mnemonic, "nop")

    def test_ui_canvas_sites_load_the_canvas_size(self):
        # Field decoding from the A64 encodings: ADRP, LDR (immediate, unsigned offset, 64-bit), LDP (SIMD&FP, 32-bit,
        # signed offset). Each site must take its operand from page +0xa8 in place of the original load.
        table = self.table()
        rows = table.for_module("main", 0x7000000000)
        canvas = {off: row for off, row in table.sites["main"].items() if table.sets[row[0]][0] == "hwaoi_ui_canvas"}
        self.assertEqual(set(canvas), {0x576ff8, 0xadd844, 0xadd874})
        # The recorder's quads, rectangles and lines are sets of their own (GitHub #23), switched off with the canvas.
        quads = {off for off, row in table.sites["main"].items() if table.sets[row[0]][0] == "hwaoi_ui_quads"}
        self.assertEqual(quads, {0xaf42e4, 0xaf42e8, 0xaf42ec, 0xaf42f0})
        self.assertIn(("hwaoi_ui_quads", "TOTK_UI_QUADS"), [(name, env) for name, env, _ in table.sets])
        shapes = {off for off, row in table.sites["main"].items() if table.sets[row[0]][0] == "hwaoi_ui_shapes"}
        self.assertEqual(shapes, {0xaf43d8, 0xaf43e0, 0xaf43e8, 0xaf43f0, 0xaf43f8, 0xaf4400, 0xaf4408, 0xaf4410,
                                  0xaf3b74})
        self.assertIn(("hwaoi_ui_shapes", "TOTK_UI_SHAPES"), [(name, env) for name, env, _ in table.sets])
        patches_c = (Path(__file__).resolve().parents[2] / "runtime/patches.c").read_text(encoding="utf-8")
        self.assertIn('canvas_parts[] = {"hwaoi_ui_quads", "hwaoi_ui_shapes", "hwaoi_ui_text",', patches_c)
        self.assertIn('"hwaoi_wide_parked", "hwaoi_wide_fade", "hwaoi_wide_frame",', patches_c)
        self.assertIn('"hwaoi_wide_cover", "hwaoi_wide_onscreen"};', patches_c)
        self.assertIn('if (canvas >= 0 && part >= 0 && !rt_patch_on[canvas]) rt_patch_on[part] = 0;', patches_c)
        def adrp_target(pc, word):
            self.assertEqual(word & 0x9f000000, 0x90000000)
            imm = ((word >> 5) & 0x7ffff) << 2 | (word >> 29) & 3
            imm -= (imm >> 20 & 1) << 21
            return (pc & ~0xfff) + (imm << 12), word & 31
        expected = {0x576ff8: ("ldr", 25, (25,), 0xf9400119), 0xadd844: ("ldp", 9, (0, 1), 0x2d400680),
                    0xadd874: ("ldp", 9, (1, 2), 0x2d400a81)}
        for off, (kind, base, dest, original) in expected.items():
            self.assertEqual(canvas[off][2], original)
            adrp, load = rows[0x7000000000 + off][1]
            target, reg = adrp_target(0x7000000000 + off, adrp)
            self.assertEqual((target, reg), (table.page, base))
            self.assertEqual((load >> 5) & 31, base)
            if kind == "ldr":
                self.assertEqual(load & 0xffc00000, 0xf9400000)
                self.assertEqual(((load >> 10) & 0xfff) * 8, 0xa8)
                self.assertEqual((load & 31,), dest)
            else:
                self.assertEqual(load & 0xffc00000, 0x2d400000)
                self.assertEqual(((load >> 15) & 0x7f) * 4, 0xa8)
                self.assertEqual((load & 31, (load >> 10) & 31), dest)

    def test_ui_text_layout_scale_stays_one(self):
        # GitHub #23: main+b2ce14 lays text panes out in the shared text texture with k = output / layer size, two
        # FDIV (scalar, single) into s8 (x) and s9 (y). The set replaces each by FMOV (scalar, immediate) of 1.0 into
        # the same register, nothing else; it is switched off with the canvas like the recorder's sets.
        table = self.table()
        rows = table.for_module("main", 0x7000000000)
        self.assertIn(("hwaoi_ui_text", "TOTK_UI_TEXT"), [(name, env) for name, env, _ in table.sets])
        text = {off: row for off, row in table.sites["main"].items() if table.sets[row[0]][0] == "hwaoi_ui_text"}
        self.assertEqual(set(text), {0xb2cedc, 0xb2cee4})
        for off, (rd, rn, rm) in {0xb2cedc: (8, 2, 1), 0xb2cee4: (9, 1, 0)}.items():
            original = text[off][2]
            self.assertEqual(original & 0xffe0fc00, 0x1e201800)                      # FDIV Sd, Sn, Sm
            self.assertEqual((original & 31, (original >> 5) & 31, (original >> 16) & 31), (rd, rn, rm))
            words = rows[0x7000000000 + off][1]
            self.assertEqual(len(words), 1)
            self.assertEqual(words[0] & 0xffe01fe0, 0x1e201000)                      # FMOV Sd, #imm
            self.assertEqual(((words[0] >> 13) & 0xff, words[0] & 31), (0x70, rd))    # imm8 0x70 = 1.0

    def test_ui_canvas_primitive_corners_scale_by_page_factor(self):
        # main+af42dc copies a 2D primitive's four corners (ldp/stp of x8..x11). The patch loads them as two q
        # registers, multiplies by the f32 at page +0xb8, adds {dx, 0, dx, 0} from page +0xc0 (the corners are placed
        # for a 1920-wide screen: res_init's hwaoi_display_quad_offset) and stores them; the displaced copies become nops.
        table = self.table()
        rows = table.for_module("main", 0x7000000000)
        words = rows[0x7000000000 + 0xaf42e4][1]
        self.assertEqual(table.sites["main"][0xaf42e4][2], 0xa9402448)
        ldp, adrp, ldr, ldq, mul0, mul1, add0, add1, stp = words
        self.assertEqual(ldp & 0xffc00000, 0xad400000)                       # LDP q, q, [x2]
        self.assertEqual(((ldp >> 5) & 31, ldp & 31, (ldp >> 10) & 31, (ldp >> 15) & 0x7f), (2, 0, 1, 0))
        self.assertEqual(adrp & 0x9f00001f, 0x90000009)
        imm = ((adrp >> 5) & 0x7ffff) << 2 | (adrp >> 29) & 3
        imm -= (imm >> 20 & 1) << 21
        self.assertEqual(((0x7000000000 + 0xaf42e4) & ~0xfff) + (imm << 12), table.page)
        self.assertEqual(ldr & 0xffc00000, 0xbd400000)                       # LDR s, [x9, #imm]
        self.assertEqual(((ldr >> 5) & 31, ldr & 31, ((ldr >> 10) & 0xfff) * 4), (9, 2, 0xb8))
        self.assertEqual(ldq & 0xffc00000, 0x3dc00000)                       # LDR q3, [x9, #0xc0]
        self.assertEqual(((ldq >> 5) & 31, ldq & 31, ((ldq >> 10) & 0xfff) * 16), (9, 3, 0xc0))
        for word, reg in ((mul0, 0), (mul1, 1)):                             # FMUL v.4s, v.4s, v2.s[0]
            self.assertEqual(word & 0xffe0fc00, 0x4f809000)
            self.assertEqual((word & 31, (word >> 5) & 31, (word >> 16) & 15, (word >> 11) & 1, (word >> 21) & 1),
                             (reg, reg, 2, 0, 0))
        for word, reg in ((add0, 0), (add1, 1)):                             # FADD v.4s, v.4s, v3.4s
            self.assertEqual(word & 0xffe0fc00, 0x4e20d400)
            self.assertEqual((word & 31, (word >> 5) & 31, (word >> 16) & 31), (reg, reg, 3))
        self.assertEqual(stp & 0xffc00000, 0xad000000)                       # STP q, q, [x1]
        self.assertEqual(((stp >> 5) & 31, stp & 31, (stp >> 10) & 31, (stp >> 15) & 0x7f), (1, 0, 1, 0))
        for off, original in ((0xaf42e8, 0xa9412c4a), (0xaf42ec, 0xa9012c2a), (0xaf42f0, 0xa9002428)):
            self.assertEqual(table.sites["main"][off][2], original)
            self.assertEqual(rows[0x7000000000 + off][1], [0xd503201f])

    def test_ui_canvas_rectangles_and_lines_scale_by_page_factor(self):
        # main+af43d0 turns a rectangle (x0 y0 x1 y1 at x2) into four corners at x1 with eight ldr s0 / str s0 pairs:
        # each load is followed by FMUL s0, s0, s2, with s2 the f32 at page +0xb8 loaded before the first one, and an x
        # by FADD s0, s0, s3, the dx at page +0xc0 (GitHub #136: without it the zoomed minimap's dots stood left of it at
        # 21:9). The stores stay the original's. main+af3b24 (a line) multiplies its five kept arguments s12..s8 where the
        # batch has a target and moves both x (s12, s10), before the instruction it displaces.
        table = self.table()
        rows = table.for_module("main", 0x7000000000)

        def page_load(pc, adrp, scale, dx, regs):
            self.assertEqual(adrp & 0x9f00001f, 0x90000009)                  # ADRP x9
            imm = ((adrp >> 5) & 0x7ffff) << 2 | (adrp >> 29) & 3
            imm -= (imm >> 20 & 1) << 21
            self.assertEqual((pc & ~0xfff) + (imm << 12), table.page)
            for ldr, reg, at in ((scale, regs[0], 0xb8), (dx, regs[1], 0xc0)):
                self.assertEqual(ldr & 0xffc00000, 0xbd400000)               # LDR s<reg>, [x9, #at]
                self.assertEqual(((ldr >> 5) & 31, ldr & 31, ((ldr >> 10) & 0xfff) * 4), (9, reg, at))

        def three(word, kind):                                               # F<op> s<d>, s<n>, s<m> -> (d, n, m)
            self.assertEqual(word & 0xffe0fc00, kind)
            return word & 31, (word >> 5) & 31, (word >> 16) & 31
        fmul, fadd = (lambda w: three(w, 0x1e200800)), (lambda w: three(w, 0x1e202800))

        loads = {0xaf43d8: 0, 0xaf43e0: 4, 0xaf43e8: 8, 0xaf43f0: 4, 0xaf43f8: 0, 0xaf4400: 12, 0xaf4408: 8, 0xaf4410: 12}
        for off, disp in loads.items():
            original = table.sites["main"][off][2]
            self.assertEqual(original & 0xffc003ff, 0xbd400040)              # LDR s0, [x2, #disp]
            self.assertEqual(((original >> 10) & 0xfff) * 4, disp)
            words = rows[0x7000000000 + off][1]
            if off == 0xaf43d8:
                page_load(0x7000000000 + off, *words[:3], (2, 3))
                words = words[3:]
            self.assertEqual(len(words), 3 if disp in (0, 8) else 2)         # an x moves, a y does not
            self.assertEqual(words[0], original)
            self.assertEqual(fmul(words[1]), (0, 0, 2))
            if disp in (0, 8):
                self.assertEqual(fadd(words[2]), (0, 0, 3))
        words = rows[0x7000000000 + 0xaf3b74][1]
        self.assertEqual(table.sites["main"][0xaf3b74][2], 0xf94202a8)       # LDR x8, [x21, #0x400]
        self.assertEqual(len(words), 11)
        page_load(0x7000000000 + 0xaf3b74, *words[:3], (16, 17))
        self.assertEqual([fmul(w) for w in words[3:8]], [(r, r, 16) for r in (12, 11, 10, 9, 8)])
        self.assertEqual([fadd(w) for w in words[8:10]], [(12, 12, 17), (10, 10, 17)])
        self.assertEqual(words[10], 0xf94202a8)

    def test_confirm_swap_asks_for_the_other_action(self):
        """hwaoi_confirm: the game's button check (main+141debc) reads the row of action 10 (back) when the game asks
        for 9 (confirm) and the row of 9 for 10; every other action keeps its own row."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        index = [name for name, _, _ in table.sets].index("hwaoi_confirm")
        self.assertEqual(table.sets[index], ("hwaoi_confirm", "TOTK_CONFIRM_SWAP", 0))
        k, words, original = table.sites["main"][0x141ded4]
        self.assertEqual((k, original), (index, 0x51000428))   # sub w8, w1, #1 after the prologue
        self.assertEqual(words[-1], original)                  # the original instruction runs last
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = [f"{i.mnemonic} {i.op_str}" for w in words for i in dis.disasm(struct.pack("<I", w), 0x700141ded4)]
        self.assertEqual(text, ["and w8, w1, #0xff", "sub w8, w8, #9", "lsr w8, w8, #1", "clz w8, w8",
                                "lsr w8, w8, #5", "orr w8, w8, w8, lsl #1", "eor w1, w1, w8", "sub w8, w1, #1"])

        def asked(action):   # those instructions on the action in w1
            t = (((action & 0xff) - 9) & 0xffffffff) >> 1
            one = (32 if t == 0 else 32 - t.bit_length()) >> 5
            return action ^ (one | one << 1)
        self.assertEqual([asked(a) for a in (9, 10)], [10, 9])
        self.assertEqual(asked(0x109) & 0xff, 10)   # the check reads the action as a byte (uxtb)
        self.assertEqual([asked(a) for a in (0, 1, 8, 11, 17, 18, 19, 26, 99)], [0, 1, 8, 11, 17, 18, 19, 26, 99])

    def test_guide_icons_read_through_the_menus_and_the_battles_tables(self):
        """hwaoi_guide in the button guides (main+15d52c0; GitHub #18, #20): the icon code read at main+15d641c goes
        through the menus' table (page +0x500) or, for the labels only battle guides show (a 1 at page +0x400 + label),
        the battle's (page +0x600). With the tables runtime/ov_input.c guide_icons writes: the menus swap ^00 and ^01
        while they confirm with the bottom button, and a battle button moved by BATTLE_* shows the button that does it;
        dodge and the special move keep their buttons when only the menus swap."""
        import re
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        names = [name for name, _, _ in table.sets]
        self.assertIn("hwaoi_guide", names)
        index = names.index("hwaoi_guide")
        self.assertEqual(table.sets[index], ("hwaoi_guide", "TOTK_GUIDE_ICONS", 0))
        k, _, original = table.sites["main"][0x15d641c]
        self.assertEqual((k, original), (index, 0x39400108))   # ldrb w8, [x8]: the icon row's code
        _, words = table.for_module("main", 0x7000000000)[0x70015d641c]
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = [f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                for i in dis.disasm(struct.pack("<I", w), 0x70015d641c + 4 * n)]
        self.assertEqual(text[0], "ldrb w8, [x8]")             # the load runs first
        self.assertEqual(text[1].split(",")[0], "adrp x9")
        self.assertEqual(int(text[1].split("#")[1], 16), table.page)
        self.assertEqual(text[2:], ["add x9, x9, #0x400", "and w10, w28, #0xff", "ldrb w10, [x9, w10, uxtw]",
                                    "add x9, x9, #0x100", "add x9, x9, x10, lsl #8", "ldrb w8, [x9, w8, uxtw]"])

        # the runtime's tables, from its source
        src = (ROOT / "runtime/ov_input.c").read_text(encoding="utf-8")
        body = src[src.index("static void guide_icons(int confirm)"):]
        labels = [int(v) for v in re.search(r"battle_labels\[\] = \{([^}]*)\}", body).group(1).split(",")]
        codes = {b: int(c, 16) for b, c in re.findall(r"\{B_(\w+), (0x[0-9a-f]+)\}", body.split("};")[1])}
        self.assertEqual(codes, {"A": 0, "B": 1, "X": 2, "Y": 3, "L": 4, "R": 7, "ZL": 5, "ZR": 8})
        self.assertTrue({16, 62} <= set(labels) and not {2, 3, 4, 18} & set(labels))   # Dodge, Special move; menus'

        def shown(code, label, confirm=False, moves=None):   # those instructions on the tables the runtime writes
            page = bytearray(0x700)
            for lab in labels:
                page[0x400 + lab] = 1
            page[0x500:0x600] = bytes(range(256))
            if confirm:
                page[0x500], page[0x501] = 1, 0
            page[0x600:0x700] = bytes(range(256))
            for b, to in (moves or {}).items():
                page[0x600 + codes[b]] = codes[to]
            x9 = 0x400
            w10 = page[x9 + (label & 0xff)]
            return page[x9 + 0x100 + (w10 << 8) + code]
        # the menus confirm with the bottom button: Choose, Back, Next, Cancel swap; Dodge and Special move stay
        self.assertEqual([shown(0, 18, True), shown(1, 2, True), shown(0, 4, True), shown(1, 3, True)], [1, 0, 1, 0])
        self.assertEqual([shown(1, 16, True), shown(0, 62, True)], [1, 0])
        self.assertEqual([shown(c, 18, True) for c in (2, 3, 0x0a, 0x3a, 0xff)], [2, 3, 0x0a, 0x3a, 0xff])
        # battle buttons of their own: the special move on R, R's special actions on A; menus keep theirs
        moves = {"A": "R", "R": "A"}
        self.assertEqual([shown(0, 62, moves=moves), shown(7, 65, moves=moves), shown(1, 16, moves=moves)],
                         [7, 0, 1])
        self.assertEqual([shown(0, 18, moves=moves), shown(7, 18, moves=moves)], [0, 7])
        # both: the battle's moves and the menus' swap each on their own labels
        self.assertEqual([shown(0, 62, True, moves), shown(0, 18, True, moves)], [7, 1])

    def test_confirm_swap_turns_the_map_hints(self):
        """hwaoi_confirm on the world map's cursor hints (GitHub #18: "^00 Enter" beside a place): main+18eaa1c gives
        main+15621ec(icon, &label) icon 0 (A) through five `mov w0, wzr`; while the set is on they give 1 (B)."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        index = [name for name, _, _ in table.sets].index("hwaoi_confirm")
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        for at in (0x18eb224, 0x18eb304, 0x18eb4a0, 0x18eb974, 0x18ebc28):
            with self.subTest(site=hex(at)):
                self.assertIn(at, table.sites["main"])
                k, words, original = table.sites["main"][at]
                self.assertEqual((k, original), (index, 0x2a1f03e0))   # mov w0, wzr
                text = [f"{i.mnemonic} {i.op_str}" for w in words for i in dis.disasm(struct.pack("<I", w), at)]
                self.assertEqual(text, ["mov w0, #1"])

    def test_confirm_swap_moves_the_controls_panel_labels(self):
        """hwaoi_confirm in the controls panels (GitHub #18: Options > Controls showed "Choose" beside A and "Back"
        beside B with the menus confirming on B): main+155c6ac(action), the button a label goes beside, answers 9 with
        the button of 10 and 10 with the button of 9, like the button check; other actions keep theirs."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        index = [name for name, _, _ in table.sets].index("hwaoi_confirm")
        self.assertIn(0x155c6bc, table.sites["main"])
        k, words, original = table.sites["main"][0x155c6bc]
        self.assertEqual((k, original), (index, 0x2a0003f3))   # mov w19, w0: the action, before main+141ea94
        self.assertEqual(words[-1], original)                  # the original instruction runs last
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = [f"{i.mnemonic} {i.op_str}" for w in words for i in dis.disasm(struct.pack("<I", w), 0x700155c6bc)]
        self.assertEqual(text, ["sub w8, w0, #9", "lsr w8, w8, #1", "clz w8, w8", "lsr w8, w8, #5",
                                "orr w8, w8, w8, lsl #1", "eor w0, w0, w8", "mov w19, w0"])

        def asked(action):   # those instructions on the action in w0 (its callers load it with ldrb)
            t = ((action - 9) & 0xffffffff) >> 1
            one = (32 if t == 0 else 32 - t.bit_length()) >> 5
            return action ^ (one | one << 1)
        self.assertEqual([asked(a) for a in (9, 10)], [10, 9])
        self.assertEqual([asked(a) for a in (0, 1, 8, 11, 12, 35, 59, 99, 255)], [0, 1, 8, 11, 12, 35, 59, 99, 255])

    def test_battle_buttons_read_the_battle_rows_through_the_page(self):
        """hwaoi_battle (GitHub #20): at main+141dfa4 the button check loads a row's pad button (ldrb w9, [x21]); for
        a row of the battle groups 0x2d and 0x2f it is read through the 32 bytes at page +0x200, other rows keep it."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        names = [name for name, _, _ in table.sets]
        self.assertIn("hwaoi_battle", names)
        index = names.index("hwaoi_battle")
        self.assertEqual(table.sets[index], ("hwaoi_battle", "TOTK_BATTLE_BINDS", 0))
        k, _, original = table.sites["main"][0x141dfa4]
        self.assertEqual((k, original), (index, 0x394002a9))   # ldrb w9, [x21]: the row's pad button
        _, words = table.for_module("main", 0x7000000000)[0x700141dfa4]
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = [f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                for i in dis.disasm(struct.pack("<I", w), 0x700141dfa4 + 4 * n)]
        page = table.page
        self.assertEqual(text[:6], ["ldrb w9, [x21]", "ldrb w10, [x21, #1]", "sub w10, w10, #0x2d",
                                    "and w10, w10, #0xfffffffd", "clz w10, w10", "lsr w10, w10, #5"])
        self.assertEqual(text[6].split(",")[0], "adrp x11")
        self.assertEqual(int(text[6].split("#")[1], 16), page)
        self.assertEqual(text[7:], ["add x11, x11, #0x200", "ldrb w11, [x11, w9, uxtw]", "sub w11, w11, w9",
                                    "madd w9, w11, w10, w9"])

        def read(button, group, remap):   # those instructions on a row (byte 0 button, byte 1 group)
            battle = (32 if ((group - 0x2d) & 0xfffffffd) == 0 else 32 - ((group - 0x2d) & 0xfffffffd).bit_length()) >> 5
            return (button + (remap[button] - button) * battle) & 0xffffffff
        remap = list(range(32))
        remap[7], remap[11] = 11, 13   # the battle's B (dodge) on R, its R (abilities) on ZR
        self.assertEqual([read(7, 0x2d, remap), read(11, 0x2d, remap), read(11, 0x2f, remap)], [11, 13, 13])
        self.assertEqual([read(7, 0x01, remap), read(9, 0x01, remap), read(7, 0x0d, remap)], [7, 9, 7])   # menus keep B
        self.assertEqual([read(b, 0x2d, list(range(32))) for b in range(27)], list(range(27)))

    def test_camera_speed_scales_the_turn_rate_where_the_stick_readers_save_it(self):
        """hwaoi_camera_speed (GitHub #19): main+1e9d320 (across) and main+1e9d700 (up and down) save the turn rate the
        battle cameras give them (`fmov s9, s0` / `fmov s8, s0`); the set saves it times the float at page +0x220."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        names = [name for name, _, _ in table.sets]
        self.assertIn("hwaoi_camera_speed", names)
        index = names.index("hwaoi_camera_speed")
        self.assertEqual(table.sets[index], ("hwaoi_camera_speed", "TOTK_CAMERA_SPEED_PATCH", 0))
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        for at, original, reg in ((0x1e9d348, 0x1e204009, "s9"), (0x1e9d72c, 0x1e204008, "s8")):
            with self.subTest(site=hex(at)):
                k, _, was = table.sites["main"][at]
                self.assertEqual((k, was), (index, original))
                self.assertEqual([f"{i.mnemonic} {i.op_str}" for i in dis.disasm(struct.pack("<I", was), at)],
                                 [f"fmov {reg}, s0"])
                _, words = table.for_module("main", 0x7000000000)[0x7000000000 + at]
                text = [f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                        for i in dis.disasm(struct.pack("<I", w), 0x7000000000 + at + 4 * n)]
                self.assertEqual(len(text), 3)
                self.assertEqual(text[0].split(",")[0], "adrp x9")
                self.assertEqual(int(text[0].split("#")[1], 16), table.page)
                self.assertEqual(text[1:], ["ldr s1, [x9, #0x220]", f"fmul {reg}, s0, s1"])

    def test_infinite_rupees_leaves_out_the_store_of_every_spend(self):
        """aod_cheat_rupees (GitHub #65): the 9 inlined rupee spends of main (`subs w9, w9, wN`, a floor at 0, the cap
        9,999,999, then `str w9, [x8, #8]`) lose their store; off unless CHEAT_RUPEES is on, and nothing else moves."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        names = [name for name, _, _ in table.sets]
        self.assertIn("aod_cheat_rupees", names)
        index = names.index("aod_cheat_rupees")
        self.assertEqual(table.sets[index], ("aod_cheat_rupees", "TOTK_CHEAT_RUPEES", 0))
        spends = [0x132dbec, 0x1451f70, 0x1465698, 0x1465ad8, 0x1471284, 0x1471ed4, 0x14726d4, 0x147bcf8, 0x14fdbcc]
        self.assertEqual(sorted(at for at, row in table.sites["main"].items() if row[0] == index), spends)
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        for at in spends:
            with self.subTest(site=hex(at)):
                _, _, was = table.sites["main"][at]
                self.assertEqual([f"{i.mnemonic} {i.op_str}" for i in dis.disasm(struct.pack("<I", was), at)],
                                 ["str w9, [x8, #8]"])
                _, words = table.for_module("main", 0x7000000000)[0x7000000000 + at]
                self.assertEqual([f"{i.mnemonic}" for n, w in enumerate(words)
                                  for i in dis.disasm(struct.pack("<I", w), 0x7000000000 + at + 4 * n)], ["nop"])
        meta = (ROOT / "runtime/cfg.c").read_text(encoding="utf-8")
        self.assertIn('{"CHEAT_RUPEES", "0", "0|1", RESTART}', meta)   # off unless the player turns it on

    def test_infinite_health_keeps_the_players_team_at_its_maximum(self):
        """aod_cheat_health (GitHub #65): the health setter main+11c59a0 (x0 = a unit's entry, health f32 at +0x4c,
        maximum at +0x54) stores the maximum at its exit for a unit a player controls, and at its other exit only when
        w10, the unit's kind in the list of the player's team, is 3 or less (4 = outside it: enemies keep their
        health). The choice uses no flags; off unless CHEAT_HEALTH is on."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        names = [name for name, _, _ in table.sets]
        self.assertIn("aod_cheat_health", names)
        index = names.index("aod_cheat_health")
        self.assertEqual(table.sets[index], ("aod_cheat_health", "TOTK_CHEAT_HEALTH", 0))
        stores = {0x11c59e8: ["mov w10, #4", "cmp w8, w9"],   # w10 = outside the team before the early branch
                  0x11c5b48: ["ldr s0, [x0, #0x54]", "str s0, [x0, #0x4c]"],
                  0x11c5b50: ["lsr w11, w10, #2", "clz w11, w11", "lsr w11, w11, #5", "neg w11, w11", "fmov w12, s0",
                              "ldr w13, [x0, #0x54]", "and w13, w13, w11", "bic w12, w12, w11", "orr w12, w12, w13",
                              "fmov s0, w12", "str s0, [x0, #0x4c]"]}
        self.assertEqual(sorted(at for at, row in table.sites["main"].items() if row[0] == index), sorted(stores))
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        for at, want in stores.items():
            with self.subTest(site=hex(at)):
                _, _, was = table.sites["main"][at]
                self.assertEqual([f"{i.mnemonic} {i.op_str}" for i in dis.disasm(struct.pack("<I", was), at)],
                                 ["cmp w8, w9" if at == 0x11c59e8 else "str s0, [x0, #0x4c]"])
                _, words = table.for_module("main", 0x7000000000)[0x7000000000 + at]
                self.assertEqual([f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                                  for i in dis.disasm(struct.pack("<I", w), 0x7000000000 + at + 4 * n)], want)
        # The mask: all ones for a kind of 3 or less, nothing for 4 and every larger 32-bit kind.
        for kind in (0, 1, 2, 3, 4, 5, 255, 0xffffffff):
            with self.subTest(kind=kind):
                shifted = kind >> 2
                clz = 32 if shifted == 0 else 32 - shifted.bit_length()
                self.assertEqual((-(clz >> 5)) & 0xffffffff, 0xffffffff if kind <= 3 else 0)
        meta = (ROOT / "runtime/cfg.c").read_text(encoding="utf-8")
        self.assertIn('{"CHEAT_HEALTH", "0", "0|1", RESTART}', meta)   # off unless the player turns it on

    def test_infinite_battery_keeps_the_battery_at_a_device_spend(self):
        """aod_cheat_battery (GitHub #65): the device cost function main+11c9c90 reads the player's battery into s1 at its
        start and stores max(battery - cost, 0) (capped) with `str s2, [x9, #0xfc]` at main+11c9e94; the set stores
        max(that, s1) instead, so a spend leaves the battery and an increase still lands. No flags; off unless
        CHEAT_BATTERY is on."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        names = [name for name, _, _ in table.sets]
        self.assertIn("aod_cheat_battery", names)
        index = names.index("aod_cheat_battery")
        self.assertEqual(table.sets[index], ("aod_cheat_battery", "TOTK_CHEAT_BATTERY", 0))
        self.assertEqual(sorted(at for at, row in table.sites["main"].items() if row[0] == index), [0x11c9e94])
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        _, _, was = table.sites["main"][0x11c9e94]
        self.assertEqual([f"{i.mnemonic} {i.op_str}" for i in dis.disasm(struct.pack("<I", was), 0x11c9e94)],
                         ["str s2, [x9, #0xfc]"])
        _, words = table.for_module("main", 0x7000000000)[0x7000000000 + 0x11c9e94]
        self.assertEqual([f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                          for i in dis.disasm(struct.pack("<I", w), 0x70011c9e94 + 4 * n)],
                         ["fmaxnm s2, s2, s1", "str s2, [x9, #0xfc]"])
        meta = (ROOT / "runtime/cfg.c").read_text(encoding="utf-8")
        self.assertIn('{"CHEAT_BATTERY", "0", "0|1", RESTART}', meta)   # off unless the player turns it on

    def test_materials_and_experience_count_several_times(self):
        """aod_cheat_materials and aod_cheat_exp (GitHub #189): what a player gets counts as often as the page's word says, at
        the one place that adds materials (before the cap) and where a battle hands experience to its two functions."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        names = [name for name, _, _ in table.sets]
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        sp, frame = "mov x0, sp", "sub x0, x29, #0x50"
        rows = {"aod_cheat_materials": ("TOTK_CHEAT_MATERIALS", {0x132dd08: (
                    "add w12, w12, w20, uxth", ["ldr w13, [x13, #0x224]", "and w14, w20, #0xffff", "madd w12, w14, w13, w12"])}),
                "aod_cheat_exp": ("TOTK_CHEAT_EXP", {at: (own, ["ldr w9, [x9, #0x228]", "mul w1, w1, w9", own]) for at, own in (
                    (0x11e5a80, sp), (0x11e5a90, sp), (0x11e5f78, sp), (0x11e5f88, sp), (0x11fa644, frame), (0x11fa654, frame))})}
        meta = (ROOT / "runtime/cfg.c").read_text(encoding="utf-8")
        for name, (env, sites) in rows.items():
            index = names.index(name)
            self.assertEqual(table.sets[index], (name, env, 0))
            self.assertEqual(sorted(at for at, row in table.sites["main"].items() if row[0] == index), sorted(sites))
            self.assertIn('{"%s", "0", "0|2|5|10", RESTART}' % env[5:], meta)
            for at, (own, want) in sites.items():
                with self.subTest(site=hex(at)):
                    _, _, was = table.sites["main"][at]
                    self.assertEqual([f"{i.mnemonic} {i.op_str}" for i in dis.disasm(struct.pack("<I", was), at)], [own])
                    _, words = table.for_module("main", 0x7000000000)[0x7000000000 + at]
                    text = [f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                            for i in dis.disasm(struct.pack("<I", w), 0x7000000000 + at + 4 * n)]
                    self.assertEqual(int(text[0].split("#")[1], 16), table.page)
                    self.assertEqual(text[1:], want)

    def test_two_players_can_have_one_players_rate_and_enemies(self):
        """aod_coop_60 and aod_coop_enemies (GitHub #140): where a battle is set up (main+11b00c0) the number of players picks
        the update interval, 1 or 2 ticks, and which of the mission's two limits of enemies it reads; each set takes the
        value for one player, and both are off unless the player turns them on."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table, dis = self.table(), Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = lambda words: [f"{i.mnemonic} {i.op_str}" for w in words for i in dis.disasm(struct.pack("<I", w), 0)]
        names = [name for name, _, _ in table.sets]
        meta = (ROOT / "runtime/cfg.c").read_text(encoding="utf-8")
        for name, key, at, was, now in (("aod_coop_60", "COOP_60", 0x11b059c, "cinc w14, w14, hi", "mov w14, #1"),
                                        ("aod_coop_enemies", "COOP_ENEMIES", 0x11b05a4, "csel x10, x16, x15, hi", "mov x10, x15")):
            index = names.index(name)
            self.assertEqual(table.sets[index], (name, "TOTK_" + key, 0))
            self.assertEqual([off for off, row in table.sites["main"].items() if row[0] == index], [at])
            self.assertEqual(text([table.sites["main"][at][2]]), [was])
            self.assertEqual(text(table.for_module("main", 0x7000000000)[0x7000000000 + at][1]), [now])
            self.assertIn(f'{{"{key}", "0", "0|1", RESTART}}', meta)

    def test_hud_edges_move_the_battle_screens_side_parts(self):
        """hwaoi_hud_edges (GitHub #44): where a pane's matrix is built (main+affbc0), the anchor's x in s3 at
        main+affe80 gets dx to the right or left for a child of the battle screen's root (a NULL_root with 59 parts)
        or of the minimap's container (a NULL_all_inout with 11 children) whose visual centre is more than T from the
        middle; others keep theirs. The block at page +0x700 is what runtime/resolution.c res_hud_live writes."""
        import re
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        names = [name for name, _, _ in table.sets]
        self.assertIn("hwaoi_hud_edges", names)
        index = names.index("hwaoi_hud_edges")
        self.assertEqual(table.sets[index], ("hwaoi_hud_edges", "TOTK_HUD_EDGES", 0))
        k, _, original = table.sites["main"][0xaffe80]
        self.assertEqual((k, original), (index, 0x6e0c04a3))   # mov v3.s[1], v5.s[0]: the anchor's y beside its x
        _, words = table.for_module("main", 0x7000000000)[0x7000affe80]
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = [f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                for i in dis.disasm(struct.pack("<I", w), 0x7000affe80 + 4 * n)]
        self.assertEqual(text[0].split(",")[0], "adrp x11")
        self.assertEqual(int(text[0].split("#")[1], 16), table.page)
        self.assertEqual(text[1:], [
            "add x11, x11, #0x700", "ldr w9, [x10, #0xc0]", "ldr w12, [x10, #0x40]", "ldr w13, [x11, #0x10]",
            "eor w13, w9, w13", "ldr w14, [x11, #0x14]", "eor w14, w12, w14", "orr w13, w13, w14", "clz w13, w13",
            "lsr w13, w13, #5", "ldr w14, [x11, #0x18]", "eor w9, w9, w14", "ldr w14, [x11, #0x1c]",
            "eor w12, w12, w14", "orr w9, w9, w12", "clz w9, w9", "lsr w9, w9, #5", "orr w9, w9, w13",
            "scvtf s18, w9", "ldr s19, [x11]", "fmul s18, s18, s19", "ldr x12, [x19, #0xe8]",
            "ldr s16, [x12, #0x30]", "ldrsh w12, [x19, #0xf0]", "scvtf s17, w12", "ldrb w12, [x19, #0x10c]",
            "lsr w12, w12, #4", "mov w13, #1", "sub w12, w13, w12", "scvtf s19, w12", "fmul s19, s19, s17",
            "fmov s17, #0.50000000", "fmadd s16, s19, s17, s16", "ldr s17, [x11, #4]", "fsub s19, s16, s17",
            "fadd s16, s16, s17", "ldr s17, [x11, #8]", "fmul s19, s19, s17", "fnmul s16, s16, s17",
            "fmov s17, #1.00000000", "fminnm s19, s19, s17", "fminnm s16, s16, s17", "movi d17, #0000000000000000",
            "fmaxnm s19, s19, s17", "fmaxnm s16, s16, s17", "fsub s19, s19, s16", "fmadd s3, s19, s18, s3",
            "mov v3.s[1], v5.s[0]"])

        # the runtime's block, from its source
        src = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        body = src[src.index("static void res_hud_live(void)"):]
        block = re.search(r"hud = \{\s*dx, ([0-9.]+)f, ([0-9.]+)f, 0\.0f, (0x[0-9a-f]+)u, (\d+),[^\n]*\n\s*"
                          r"(0x[0-9a-f]+)u, (\d+)\}", body)
        threshold, steep = float(block.group(1)), float(block.group(2))
        parents = [(int(block.group(3), 16), int(block.group(4))), (int(block.group(5), 16), int(block.group(6)))]
        self.assertEqual((threshold, parents), (300.0, [(0x3a8b6d26, 59), (0x7585dfb3, 11)]))
        root_hash, root_children = parents[0]

        def anchor_x(x, width, origin, dx, parent_hash=root_hash, parent_children=root_children, s3=0.0):
            """those instructions: s3 + side * dx for the battle screen's child at x of this width and own anchor."""
            cond = 1.0 if (parent_hash, parent_children) in parents else 0.0
            centre = x + (1 - origin) * width * 0.5
            right = max(min((centre - threshold) * steep, 1.0), 0.0)
            left = max(min(-(centre + threshold) * steep, 1.0), 0.0)
            return s3 + (right - left) * cond * dx
        dx = 330.0   # 3440x1440: a 2580-unit canvas
        self.assertEqual(anchor_x(-842, 132, 1, dx), -dx)    # 03_battle_parts_main_gauge_00, anchored at its centre
        self.assertEqual(anchor_x(-960, 980, 0, dx), -dx)    # main_vmes, anchored at its left edge: centre -470
        self.assertEqual(anchor_x(960, 416, 2, dx), dx)      # win_rupee, anchored at its right edge: centre 752
        self.assertEqual(anchor_x(-452, 904, 0, dx), 0.0)    # main_vmes_air: its centre is the middle
        self.assertEqual(anchor_x(0, 1920, 1, dx), 0.0)      # the full-screen parts (ko count, ...)
        self.assertEqual(anchor_x(178, 96, 1, dx), 0.0)      # action_cooltime, near the middle
        self.assertEqual(anchor_x(-842, 132, 1, 0.0), 0.0)   # 16:9 or HUD_POSITION=middle
        self.assertEqual(anchor_x(-842, 132, 1, dx, parent_children=28), 0.0)   # another layout's root
        self.assertEqual(anchor_x(-842, 132, 1, dx, parent_hash=0xf16e3ba5), 0.0)   # under a scl_root, not a NULL_root
        minimap = dict(parent_hash=0x7585dfb3, parent_children=11)   # the minimap's NULL_all_inout
        self.assertEqual(anchor_x(750, 50, 1, dx, **minimap), dx)        # NULL_minimap_l / _s: its frames
        self.assertEqual(anchor_x(0, 640, 1, dx, **minimap), 0.0)        # NULL_minimap_pause: the pause screen's map
        self.assertEqual(anchor_x(750, 50, 1, dx, parent_hash=0x7585dfb3, parent_children=2), 0.0)   # other inouts

    def wide_set(self, name, env, site, original):
        """A wide-canvas set's words at its site, disassembled; the second word is the adrp to the patch page."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        index = [row[0] for row in table.sets].index(name)
        self.assertEqual(table.sets[index], (name, env, 1))
        k, _, word = table.sites["main"][site]
        self.assertEqual((k, word), (index, original))
        _, words = table.for_module("main", 0x7000000000)[0x7000000000 + site]
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = [f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                for i in dis.disasm(struct.pack("<I", w), 0x7000000000 + site + 4 * n)]
        self.assertEqual(len(text), len(words))
        adrp = next(t for t in text if t.startswith("adrp"))
        self.assertEqual(int(adrp.split("#")[1], 16), table.page)
        return table, [t for t in text if t is not adrp]

    def test_menu_pictures_are_read_as_they_were_written(self):
        """GitHub #98: the picture a menu's 3D view draws into is read through its sRGB view when its render target
        writes sRGB (main+1c98b68, set hwaoi_display). The site's words run here on a small memory of their own: the
        resource with its picture, a linear one, one without a sRGB view, and nothing loaded."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table, site = self.table(), 0x1c98b68
        k, _, word = table.sites["main"][site]
        self.assertEqual((table.sets[k][0], word), ("hwaoi_display", 0xf94016e8))
        _, words = table.for_module("main", 0x7000000000)[0x7000000000 + site]
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = [f"{i.mnemonic} {i.op_str}" for n, w in enumerate(words)
                for i in dis.disasm(struct.pack("<I", w), 0x7000000000 + site + 4 * n)]
        self.assertEqual(len(text), len(words))
        self.assertEqual(text[1], f"adrp x13, #{table.page:#x}")
        del text[1]

        def run(obj=True, reads=True, texture=True, target=True, mode=1, srgb=0x7100, flags=0x0400):
            """x23's resource -> its object -> what it hands out to read (+0xb0) and the texture (+0xb8), whose render
            target (+0x50) has the colour mode: the flags afterwards. Nothing else may change."""
            memory = {a: bytearray(0x100) for a in (0x1000, 0x2000, 0x3000, 0x4000, 0x6000)}
            memory[self.PAGE] = bytearray(0x1000)
            put = lambda a, form, value: struct.pack_into(form, memory[a & ~0xfff], a & 0xfff, value)
            put(0x1028, "<Q", 0x2000 if obj else 0)
            put(0x20b0, "<Q", 0x3000 if reads else 0)
            put(0x20b8, "<Q", 0x4000 if texture else 0)
            put(0x3010, "<Q", srgb)
            put(0x3032, "<H", flags)
            put(0x4050, "<Q", 0x6000 if target else 0)
            put(0x606c, "<I", mode)
            before = {a: bytes(b) for a, b in memory.items()}
            cpu = A64(memory, {13: self.PAGE, 23: 0x1000})
            cpu.run(text)
            self.assertEqual(cpu.x[8], 0x2000 if obj else 0)       # what the original instruction loads
            after = struct.unpack_from("<H", memory[0x3000], 0x32)[0]
            put(0x3032, "<H", flags)
            self.assertEqual({a: bytes(b) for a, b in memory.items()}, before)
            return after
        self.assertEqual((run(), run(flags=0x8400)), (0x8400, 0x8400))
        self.assertEqual([run(mode=0), run(mode=2), run(srgb=0), run(target=False), run(texture=False), run(reads=False),
                          run(obj=False)], [0x0400] * 7)

    def test_wide_culling_opens_only_the_left_and_right_planes(self):
        """hwaoi_wide_cull (GitHub #103, #85): before each of the six calls that build the game's culling frustum from
        its scene view's matrix (main+952c44), x1 becomes a copy of the matrix with its clip x scaled by page +0x740."""
        sites = [0x1e9954c, 0x1e99bb0, 0x1e99f14, 0x1e9a120, 0x1e9a3b4, 0x1eabef4]
        for site in sites:
            table, text = self.wide_set("hwaoi_wide_cull", "TOTK_WIDE_CULL", site, 0x53010502)
            self.assertEqual(text, [
                "ubfx w2, w8, #1, #1", "ldr q20, [x9, #0x740]", "ldp q16, q17, [x1]", "ldp q18, q19, [x1, #0x20]",
                "sub x1, sp, #0x40", "fmul v16.4s, v16.4s, v20.4s", "fmul v17.4s, v17.4s, v20.4s",
                "fmul v18.4s, v18.4s, v20.4s", "fmul v19.4s, v19.4s, v20.4s", "stp q16, q17, [x1]",
                "stp q18, q19, [x1, #0x20]"])
        index = [row[0] for row in table.sets].index("hwaoi_wide_cull")
        self.assertEqual(sorted(off for off, row in table.sites["main"].items() if row[0] == index), sites)

        # main+952c44's planes, outside above 0: left -w - x, right x - w, bottom -w - y, top y - w
        def outside(point, s, aspect=16 / 9, focal=1 / 0.373885):   # 41 degrees, the battle's
            x, y, depth = point
            clip = (s * x * focal / aspect, y * focal, depth)
            return [-clip[2] - clip[0] > 0, clip[0] - clip[2] > 0, -clip[2] - clip[1] > 0, clip[1] - clip[2] > 0]
        for width, height, s in ((1920, 1080, 1.0), (3440, 1440, 2560 / 3440), (5120, 1440, 0.5)):
            edge = width / height * 0.373885   # tan of half the picture's width, at depth 1
            self.assertFalse(any(outside((0.999 * edge, 0, 1), s)))
            self.assertTrue(outside((1.001 * edge, 0, 1), s)[1])
            self.assertTrue(outside((-1.001 * edge, 0, 1), s)[0])
            self.assertEqual(outside((0, 0.38, 1), s), outside((0, 0.38, 1), 1.0))   # above the picture: as it was
        source = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        self.assertIn("factor[4] = {s, 1.0f, 1.0f, 1.0f};", source)
        self.assertIn("memcpy(page + 0x740, factor, sizeof factor);", source)
        self.assertIn("if (s == 1.0f) rt_patch_disable(set);", source)

    def wide_block(self):
        """runtime/resolution.c wide_panes_page's block at page +0x750, for a canvas width."""
        import re
        source = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        body = source[source.index("static void wide_panes_page("):]
        body = body[:body.index("\n}\n")]
        self.assertIn("memcpy(page + 0x750, &block, sizeof block);", body)
        for name in ("hwaoi_wide_parked", "hwaoi_wide_fade"):
            self.assertIn(f'rt_patch_disable(rt_patch_set("{name}"));', body)
        row = re.search(r"\{\(\(float\)canvas_w - 1920\.0f\) \* 0\.5f, ([0-9.]+)f, ([0-9.]+)f, 0\.0f, (0x[0-9a-f]+)ull, 0,\s*"
                        r"(0x[0-9a-f]+)u, (\d+), 1\.0f, \(float\)canvas_w / 1920\.0f\}", body)
        return [float(row.group(1)), float(row.group(2))] + [int(row.group(n), 0) for n in (3, 4, 5)]

    def test_parked_render_targets_leave_a_wider_canvas(self):
        """hwaoi_wide_parked (GitHub #104): where a pane's matrix is built, a render-target pane wholly past the 16:9
        screen's left or right edge moves out by half the canvas's extra width; every other pane keeps its place."""
        _, text = self.wide_set("hwaoi_wide_parked", "TOTK_WIDE_PARKED", 0xaffe84, 0x1e2e1004)
        self.assertEqual(text, [
            "add x11, x11, #0x750", "ldr x9, [x19]", "ldr x12, [x11, #0x10]", "eor x9, x9, x12", "clz x9, x9",
            "lsr x9, x9, #6", "scvtf s18, w9", "ldr s19, [x11]", "fmul s18, s18, s19", "ldr x12, [x19, #0xe8]",
            "ldr s16, [x12, #0x30]", "fadd s16, s16, s3", "ldrsh w12, [x19, #0xf0]", "scvtf s17, w12",
            "fmov s19, #0.50000000", "fmul s17, s17, s19", "ldrb w12, [x19, #0x10c]", "lsr w12, w12, #4", "mov w13, #1",
            "sub w12, w13, w12", "scvtf s19, w12", "fmadd s16, s19, s17, s16", "ldr s19, [x11, #4]",
            "fadd s20, s16, s17", "fadd s20, s20, s19", "fsub s21, s16, s17", "fsub s21, s21, s19", "ldr s19, [x11, #8]",
            "fnmul s20, s20, s19", "fmul s21, s21, s19", "fmov s19, #1.00000000", "fminnm s20, s20, s19",
            "fminnm s21, s21, s19", "movi d19, #0000000000000000", "fmaxnm s20, s20, s19", "fmaxnm s21, s21, s19",
            "fsub s21, s21, s20", "fmul s16, s21, s18", "fadd v3.4s, v3.4s, v16.4s", "fmov s4, #1.00000000"])
        edge, steep, target, _, _ = self.wide_block()
        self.assertEqual(target, 0x7002762370)

        def moved(x, width, canvas, cls=0x7002762370, origin=1):
            """those instructions: how far the pane at x of this width, class and own anchor moves."""
            half = width * 0.5
            centre = x + (1 - origin) * half
            left = max(min(-(centre + half + edge) * steep, 1.0), 0.0)
            right = max(min((centre - half - edge) * steep, 1.0), 0.0)
            return (right - left) * (1.0 if cls == target else 0.0) * (canvas - 1920) / 2
        parked = [(-1244, 560), (-1789, 1614), (-1500, 1000), (-1500, 700), (-1420, 900), (-1417, 700), (-1408, 786),
                  (-1400, 868), (-1400, 736), (-1350, 674), (-1200, 430)]   # the menus' lists, read in the game
        for canvas in (2560, 2580, 2592, 3840):
            for x, width in parked:
                self.assertEqual(moved(x, width, canvas), -(canvas - 1920) / 2)
                self.assertLessEqual(x + moved(x, width, canvas) + width / 2, -canvas / 2)   # out of the picture
            self.assertEqual(moved(1244, 560, canvas), (canvas - 1920) / 2)
            for x, width in ((798, 1500), (-633, 300), (0, 600), (-763, 290), (0, 1920), (950, 200)):
                self.assertEqual(moved(x, width, canvas), 0.0)      # the button guide, the tabs' glows, shadows
            self.assertEqual(moved(-1244, 560, canvas, cls=0x7002761c68), 0.0)   # a picture pane there
        self.assertEqual(moved(-1244, 560, 1920), 0.0)

    def test_the_fade_covers_a_wider_canvas(self):
        """hwaoi_wide_fade (GitHub #103): the 1920-wide PIC_fade gets the canvas's width, where a pane's own matrix is
        built (main+affc9c, its scale x in s6); any other name or width keeps its scale."""
        _, text = self.wide_set("hwaoi_wide_fade", "TOTK_WIDE_FADE", 0xaffc9c, 0x2d5ed666)
        self.assertEqual(text, [
            "ldp s6, s21, [x19, #0xf4]", "add x11, x11, #0x770", "ldr w12, [x19, #0xc0]", "ldr w13, [x11]",
            "eor w12, w12, w13", "ldrh w13, [x19, #0xf0]", "ldr w14, [x11, #4]", "eor w13, w13, w14", "orr w12, w12, w13",
            "clz w12, w12", "lsr w12, w12, #5", "add x11, x11, #8", "ldr s22, [x11, x12, lsl #2]", "fmul s6, s6, s22"])
        self.assertEqual(self.wide_block()[3:], [0xd19a5ef1, 1920])

    def test_a_loading_that_ends_at_once_is_not_missed(self):
        """hwaoi_load_signal: the game starts the task that loads and only then clears the flag the task sets at its end.
        Here the task ends before the thread that started it goes on: with the game's own order the flag stays 0 and the
        loading screen for ever; the set clears it before the start, so what the task said stays."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        index = [row[0] for row in table.sets].index("hwaoi_load_signal")
        self.assertEqual(table.sets[index], ("hwaoi_load_signal", "TOTK_LOAD_SIGNAL", 1))
        self.assertIn('"LOAD_SIGNAL",', (ROOT / "runtime/cfg.c").read_text(encoding="utf-8"))
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)

        def text(site, words):
            return [f"{i.mnemonic} {i.op_str}".strip() for n, w in enumerate(words)
                    for i in dis.disasm(struct.pack("<I", w), 0x7000000000 + site)]
        GLOBALS, POINTER, STATE, TASK = 0x9000000000, 0x9100000000, 0x9200000000, 0x9300000000
        FLAG = GLOBALS + 0x2036c18
        starts = {0x154fd20: 0x154fd48, 0x1548448: 0x1548470}     # where the task gets its argument: the late clear
        self.assertEqual({off for off, row in table.sites["main"].items() if row[0] == index},
                         {*starts, *starts.values()})
        for start, late in starts.items():
            _, before, handed = table.sites["main"][start]
            _, after, clear = table.sites["main"][late]
            self.assertEqual((handed, clear), (0xf9002673, 0xb8ff8108))   # str x19, [x19, #0x48]; swpal wzr, w8, [x8]

            def loading(first, second, ends_at_once):
                """The flag after a loading whose start runs first, whose late clear runs second."""
                state = bytearray(0x200)
                memory = {0x700284e590: bytearray(struct.pack("<Q", POINTER)), POINTER: bytearray(struct.pack("<Q", GLOBALS)),
                          FLAG: bytearray(struct.pack("<I", 1)), STATE: state}     # 1: from the loading before this one
                cpu = A64(memory, {8: TASK, 19: STATE})
                cpu.run(text(start, first))
                self.assertEqual(struct.unpack_from("<Q", state, 0x48)[0], STATE)  # the task has its argument
                self.assertEqual((cpu.x[8], cpu.x[19]), (TASK, STATE))
                if ends_at_once:                                   # the task's own `swpal w9 = 1` on another processor
                    memory[FLAG][:] = struct.pack("<I", 1)
                cpu.x[8] = FLAG
                cpu.run(text(late, second))
                if not ends_at_once:
                    self.assertEqual(memory[FLAG], bytes(4))       # nobody ends the loading screen before the task does
                    memory[FLAG][:] = struct.pack("<I", 1)
                return struct.unpack("<I", memory[FLAG])[0]
            for at_once in (False, True):
                self.assertEqual(loading(before, after, at_once), 1)
            self.assertEqual(loading([handed], [clear], False), 1)
            self.assertEqual(loading([handed], [clear], True), 0)  # the game's own order: the "finished" is lost

    def set_texts(self, name, env):
        """{address: (the site's replacement, the game's own instruction)} of a set, as capstone's text."""
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        table = self.table()
        index = [row[0] for row in table.sets].index(name)
        self.assertEqual(table.sets[index], (name, "TOTK_" + env, 1))
        self.assertIn(f'"{env}",', (ROOT / "runtime/cfg.c").read_text(encoding="utf-8"))
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        text = lambda site, words: [f"{i.mnemonic} {i.op_str}".strip() for w in words
                                    for i in dis.disasm(struct.pack("<I", w), 0x7000000000 + site)]
        return {site: (text(site, row[1]), text(site, [row[2]])) for site, row in table.sites["main"].items() if row[0] == index}

    def test_the_games_own_races_keep_what_the_other_thread_wrote(self):
        """hwaoi_races: a worker's order to quit, given while it is being woken, and the bits two threads change in one
        word at the same time. Each is played with the game's own instruction too, where the other's write is lost."""
        sites = self.set_texts("hwaoi_races", "GAME_RACES")
        number = lambda block: struct.unpack("<I", block)[0]
        wake = sites.pop(0x1e646e8)
        WORKER, QUIT = 0x9000000000, 3

        def woken(store, before, order_at):
            """The worker's state after it was woken in `before`; the order to quit comes before step order_at."""
            state = bytearray(struct.pack("<I", before))
            cpu = A64({WORKER + 8: state}, {19: WORKER})
            for n, step in enumerate((["ldr w8, [x19, #8]"], ["mov w8, #2"], store, [])):
                if n == order_at:
                    state[:] = struct.pack("<I", QUIT)
                if n and cpu.x[8] == QUIT:                 # its own test, which skips the store
                    continue
                cpu.run(step)
            return number(state)
        for before in (1, 2):                              # waiting for its first request, or after one
            self.assertEqual([woken(wake[0], before, at) for at in (None, 0, 1, 2, 3)], [2, 3, 3, 3, 3])
            self.assertEqual([woken(wake[1], before, at) for at in (None, 0, 1, 2, 3)], [2, 3, 2, 2, 3])   # lost: it hangs
        # The flags word: how each place reads it, its bit, and whether it clears it.
        WORD = 0x9100000000 + 0x1a248c8
        places = {0x11a3418: ("w10", "x8", "x9", 4, 0), 0x1dc17cc: ("w10", "x8", "x9", 0x10, 0), 0x1dc17ec: ("w10", "x8", None, 0x10, 1),
                  0x1dcb71c: ("w12", "x10", "x11", 8, 0), 0x1df310c: ("w11", "x10", "x9", 8, 0), 0x1df34ec: ("w11", "x8", "x10", 8, 0)}
        self.assertEqual(set(places), set(sites))
        task = {0x1dc17cc, 0x1dc17ec}                      # main+1dc13c0; the others are its starter's thread

        def start(memory, site):
            value, base, index, bit, clears = places[site]
            cpu = A64(memory, {int(base[1:]): 0x9100000000} if index else {int(base[1:]): WORD})
            if index:
                cpu.x[int(index[1:])] = 0x1a248c8
            cpu.run([f"ldr {value}, [{base}{', ' + index if index else ''}]",
                     f"and w9, {value}, #{0xffffffff ^ bit:#x}" if clears else f"orr {value}, {value}, #{bit:#x}"])
            return cpu
        for first in sites:
            for second in sites:
                if (first in task) == (second in task):
                    continue
                for which in (0, 1):
                    block = bytearray(struct.pack("<I", 0x101 | (0x10 if places[first][4] or places[second][4] else 0)))
                    want = number(block)
                    for site in (first, second):
                        want = want & ~places[site][3] if places[site][4] else want | places[site][3]
                    cpus = [start({WORD: block}, site) for site in (first, second)]   # both have read the word
                    for cpu, site in zip(cpus, (first, second)):
                        cpu.run(sites[site][which])
                    (self.assertEqual if which == 0 else self.assertNotEqual)(number(block), want, f"{first:#x} {second:#x}")

    def test_nothing_is_left_to_load_only_when_the_last_request_is_done(self):
        """hwaoi_load_idle: the loading thread takes the last request out of its queue while another thread asks whether
        everything is loaded. Every order of the two threads' steps is played at every place that asks."""
        sites = self.set_texts("hwaoi_load_idle", "LOAD_IDLE")
        MANAGER, RING, FLAG, FUNCTION = 0x9000000000, 0x9100000000, 0x9200000000, 0x7000000000
        QUEUE, BUSY, COUNT = MANAGER + 0x480c8, MANAGER + 0x30070, RING + 0x10020
        take, wait = 0x19df32c, 0x14d6044
        # where the queue is, where the count goes and what holds its place in the ring
        asks = {0xe0fac4: (22, 22, 9), 0xe49790: (21, 21, 9), 0xe49a38: (22, 22, 9), 0xe49b88: (19, 8, 9), 0xe4aa50: (19, 8, 9),
                0xe4ab84: (19, 8, 9), wait: (25, 25, 24), 0x14e0c48: (21, 21, 9), 0x154b534: (22, 22, 9), 0x19b4f10: (19, 8, 9),
                0x1af5a08: (21, 21, 9)}
        self.assertEqual(set(sites), {take, *asks})

        def orders(threads, memory, facts):
            """Plays every order of the threads' steps; the results of each order that ends. A step is a list of
            instructions or a function of (cpu, facts); "lock" and "unlock" are the queue's lock."""
            ends = []

            def go(at, cpus, memory, facts, owner):
                moved = False
                for t, steps in enumerate(threads):
                    if at[t] == len(steps) or (steps[at[t]] == "lock" and owner is not None):
                        continue
                    moved = True
                    mem = {a: bytearray(b) for a, b in memory.items()}
                    now = [A64(mem, c.x) for c in cpus]
                    known, step, held = dict(facts), steps[at[t]], owner
                    if step == "lock":
                        held = t
                    elif step == "unlock":
                        held = None
                    elif callable(step):
                        step(now[t], known)
                    else:
                        now[t].run(step)
                    go([a + (i == t) for i, a in enumerate(at)], now, mem, known, held)
                if not moved:
                    ends.append(facts)
            go([0] * len(threads), [A64({}, c) for c in facts.pop("registers")], memory, facts, None)
            return ends

        def says(cpu, facts, count):
            facts["count"] = cpu.x[count] & 0xffffffffffffffff
            facts["left"] = facts["request"] != "done"     # as it is when the count has been read, under the lock

        def play(place, which, function=FUNCTION):
            """Orders in which the place says "all loaded" with the request still to be done."""
            queue, count, index = asks[place]
            loading = ["lock", sites[take][which], lambda cpu, facts: facts.update(request="taken" if function else "done"),
                       "unlock"] + ([["mov w8, #0", "casal w8, w25, [x23]"],
                                     lambda cpu, facts: facts.update(request="done"), ["swpal wzr, w8, [x23]"]] if function else [])
            asking = [["mov w8, #0", "casal w8, wzr, [x9]"], lambda cpu, facts: facts.update(busy=cpu.x[8]), "lock",
                      lambda cpu, facts: cpu.x.update({8: RING, index: 0x10020}),
                      sites[place][which], lambda cpu, facts: says(cpu, facts, count), "unlock"]
            memory = {COUNT - 8: bytearray(struct.pack("<QQ", 7, 1)), BUSY: bytearray(4), FLAG: bytearray(struct.pack("<I", 1))}
            ends = orders([loading, asking], memory, {"request": "queued", "registers": [
                {8: COUNT - 8, 9: 0, 10: 8, 23: BUSY, 25: 1, 26: function}, {9: BUSY, queue: QUEUE, 21: FLAG} if queue != 21 else
                {9: BUSY, 21: QUEUE}]})
            self.assertGreater(len(ends), 8)
            self.assertTrue(any(not e["left"] and not e["count"] and e["busy"] != 1 for e in ends))   # it does say so in the end
            return [e for e in ends if e["left"] and not e["count"] and e["busy"] != 1]
        for place in asks:
            with self.subTest(place=hex(place)):
                self.assertEqual(play(place, 0), [])
                self.assertTrue(play(place, 1))            # the game's own order: the request is overlooked
        # The thread's own site alone closes nothing: a place that read busy before it was raised still misses the request.
        both = sites[0x19b4f10]
        sites[0x19b4f10] = (both[1], both[1])
        self.assertTrue(play(0x19b4f10, 0))
        # A request without a function is over once it is taken, and does not leave the thread busy for ever.
        self.assertEqual(play(0xe4aa50, 0, function=0), [])

        # main+14d5fa0 waits for the loading task's flag too, which the task sets after its last request.
        def last_request(which):
            task = ["lock", ["ldr x9, [x8, #8]", "add x9, x9, #1", "str x9, [x8, #8]"],
                    lambda cpu, facts: facts.update(request="queued"), "unlock", ["swpal w21, w8, [x20]"]]
            waiting = ["lock", lambda cpu, facts: cpu.x.update({8: RING}), sites[wait][which],
                       lambda cpu, facts: says(cpu, facts, 25), "unlock",
                       ["mov w8, #0", "casal w8, wzr, [x21]"], lambda cpu, facts: facts.update(flag=cpu.x[8])]
            memory = {COUNT - 8: bytearray(16), BUSY: bytearray(4), FLAG: bytearray(4)}
            ends = orders([task, waiting], memory, {"request": "none", "registers": [
                {8: COUNT - 8, 20: FLAG, 21: 1}, {21: FLAG, 24: 0x10020, 25: QUEUE}]})
            return [e for e in ends if not e["count"] and e["flag"]]
        self.assertEqual(last_request(0), [])
        self.assertTrue(last_request(1))

    PAGE, PANE, PARENT, MATRIX, CONTEXT = 0x10000, 0x20000, 0x30000, 0x40000, 0x50000

    def map_page(self, canvas_w):
        """The patch page with runtime/resolution.c wide_panes_page's block at +0x780 for a canvas width."""
        import re
        source = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        body = source[source.index("static void wide_panes_page("):]
        body = body[:body.index("\n}\n")]
        for name in ("hwaoi_wide_parked", "hwaoi_wide_fade", "hwaoi_wide_frame", "hwaoi_wide_menu", "hwaoi_wide_cover",
                     "hwaoi_wide_onscreen"):
            self.assertIn(f'rt_patch_disable(rt_patch_set("{name}"));', body)   # at 16:9 the game's own code runs
        self.assertIn("struct { float dx, wide; uint32_t frame, covered, corner[4], part[8], parent[4], cover[4], "
                      "strip, side, map, unused; }", body)
        self.assertIn("memcpy(page + 0x780, &map, sizeof map);", body)
        block = re.sub(r"//.*", "", body[body.index(" map = {"):body.index("memcpy(page + 0x780")])
        hashes = [int(h, 16) for h in re.findall(r"0x([0-9a-f]{8})u", block)]
        self.assertEqual(len(hashes), 4 + 8 + 4 + 4 + 3)
        frames = int(re.search(r"#define MAP_FRAMES (\d+)", source).group(1))
        page = bytearray(0x1000)
        struct.pack_into("<2f2I23II", page, 0x780, (canvas_w - 1920) / 2, canvas_w / 1920, frames, 0, *hashes, 0)
        self.assertIn("struct { uint32_t part[8]; float wide, shade, unused[2]; uint32_t left[4]; }", body)
        self.assertIn("((float)canvas_w * 0.5f - 168.0f) / 792.0f, ((float)canvas_w * 0.5f - 360.0f) / 600.0f, "
                      "{0.0f, 0.0f},", body)
        self.assertIn("memcpy(page + 0x8c0, &ready, sizeof ready);", body)
        block = re.sub(r"//.*", "", body[body.index(" ready = {"):body.index("memcpy(page + 0x8c0")])
        hashes = [int(h, 16) for h in re.findall(r"0x([0-9a-f]{8})u", block)]
        self.assertEqual(len(hashes), 8 + 4)
        struct.pack_into("<8I4f4I", page, 0x8c0, *hashes[:8], (canvas_w / 2 - 168) / 792, (canvas_w / 2 - 360) / 600,
                         0.0, 0.0, *hashes[8:])
        self.assertIn("struct { uint32_t part[16], under[4], parent[4]; float wide; uint32_t strip, extra, cover; }", body)
        self.assertIn("(float)canvas_w / 1920.0f, 1920u | 220u << 16, canvas_w - 1920u, 0x900306d6u};", body)
        self.assertIn("memcpy(page + 0x900, &menu, sizeof menu);", body)
        block = re.sub(r"//.*", "", body[body.index(" menu = {"):body.index("memcpy(page + 0x900")])
        lists = [[int(h, 16) for h in re.findall(r"0x([0-9a-f]{8})u", part)] for part in re.findall(r"\{([^{}]*)\}", block)[:3]]
        self.assertTrue(len(lists[0]) <= 16 and 0 not in lists[0] and [len(names) for names in lists[1:]] == [4, 4])
        struct.pack_into("<24If3I", page, 0x900, *lists[0], *[0] * (16 - len(lists[0])), *lists[1], *lists[2], canvas_w / 1920,
                         1920 | 220 << 16, canvas_w - 1920, 0x900306d6)
        self.assertIn("struct { uint32_t part[4], parent[4]; float side[4], dx; uint32_t strip; }", body)
        self.assertIn("{1.0f, -1.0f, -1.0f}, ((float)canvas_w - 1920.0f) * 0.5f, 0x8e0fd16cu};", body)
        self.assertIn("memcpy(page + 0x970, &shade, sizeof shade);", body)
        block = re.sub(r"//.*", "", body[body.index(" shade = {"):body.index("memcpy(page + 0x970")])
        lists = [[int(h, 16) for h in re.findall(r"0x([0-9a-f]{8})u", part)] for part in re.findall(r"\{([^{}]*)\}", block)[:2]]
        self.assertEqual([len(names) for names in lists], [3, 3])
        struct.pack_into("<8I5fI", page, 0x970, *lists[0], 0, *lists[1], 0, 1.0, -1.0, -1.0, 0.0, (canvas_w - 1920) / 2,
                         0x8e0fd16c)
        return page, frames

    def pane(self, name_hash, parent=None, alpha=255, children=0, width=1920):
        pane = bytearray(0x210)
        struct.pack_into("<h", pane, 0xf0, width)
        struct.pack_into("<I", pane, 0x38, children)
        struct.pack_into("<I", pane, 0xc0, name_hash)
        struct.pack_into("<Q", pane, 0xd0, parent or 0)
        pane[0x113] = alpha
        return pane

    # name hashes read in the running game
    MAP = {"NULL_lt": 0x09988680, "NULL_rt": 0x46fdea06, "NULL_lb": 0xbbc35ed2, "NULL_rb": 0xf928c258,
           "strip": 0x731798d4, "NULL_frame_side": 0xa7e08fbf, "NULL_frame_updown": 0x774f2699,
           "NULL_appline": 0x8aef819d, "PIC_appline_u": 0xc173c2ca, "PIC_appline_sh_d": 0xb6576819,
           "PIC_scanning_line": 0x14010fb3, "PIC_main_parts_eff_sheikahblue": 0xd8cabc49, "WIN_glow_blue": 0x00d73117,
           "shop": 0x900306d6, "PIC_bg_minus": 0x785aacab, "PIC_bg_sky": 0x974f56dc, "NULL_worldmap_size": 0x9290be5e,
           "PIC_fade": 0xd19a5ef1, "NULL_root": 0x3a8b6d26, "PIC_base_header": 0x8f0666da, "PIC_base": 0xe0f89d86,
           "PIC_bg_btl_preparation": 0x0e614eed, "WIN_base_bk": 0xbf0b258c, "PIC_base_green": 0xafd2ec8a,
           "PIC_base_zonau": 0xf5db3c94, "PIC_eff_wave_00": 0xc2b6e189, "PIC_eff_wave_01": 0xa448bf68,
           "PIC_cmn_bg_gra_l": 0x77ef0219, "NULL_top": 0x8755109d, "BLUR_capture": 0x9aad57ae,
           "PIC_ktglkids_scl_capture_plane_full_rgba8": 0x2a8c059e, "PIC_ktglkids_scl_capture_plane_full_rgba8_2": 0x5000b3cb,
           "PIC_cmn_parts": 0x1e5d24b0, "PIC_base_tabmenu": 0xa1a24e7b, "PIC_base_keyguide": 0x0f153dea,
           "pic_downside": 0x88d67ace, "pic_upside": 0x96eda447, "NULL_mask": 0x3e38929c, "NULL_keyguide": 0x9877416b,
           "NULL_all": 0x11896829, "PIC_bg_star": 0xa58f3329, "PIC_bg_star_eff": 0xf239e583, "BLUR_still_facilities": 0x291e13b0,
           "PIC_rendertarget_base": 0x33e289ac, "WIN_base": 0xe0fd9e74, "PIC_cmn_parts_black": 0xad193fb0,
           "PIC_cmn_parts_green": 0x5d6f982c, "NULL_base": 0x3e9b6017, "NULL_inout": 0x627c9b91,
           "RT_rendertarget_base": 0x8e0fd16c}

    def test_the_maps_frame_stands_at_the_edges_of_a_wider_canvas(self):
        """hwaoi_wide_frame (GitHub #104): the parts at the sides of the world map's frame, the corners of letters and
        the layers' strip move to the canvas's edges, the parts as wide as the screen get the canvas's width."""
        _, move = self.wide_set("hwaoi_wide_frame", "TOTK_WIDE_FRAME", 0xaffe8c, 0xf9407149)
        _, scale = self.wide_set("hwaoi_wide_frame", "TOTK_WIDE_FRAME", 0xaffca0, 0xb9003d09)
        self.assertEqual(move[-1], "ldr x9, [x10, #0xe0]")        # the original instructions stay
        self.assertEqual(scale[-1], "str w9, [x8, #0x3c]")

        def place(name, parent, x, canvas, anchor=0.0):
            """Where a pane lands that stands at x: its own matrix says x - anchor, its anchor adds the rest (v3)."""
            parent_pane, pane = self.pane(self.MAP.get(parent, 0x11896829)), self.pane(self.MAP.get(name, 0x12345678),
                                                                                       self.PARENT)   # NULL_all
            struct.pack_into("<Q", parent_pane, 0xe0, 0x1234)
            struct.pack_into("<Q", pane, 0xe8, self.MATRIX)
            own = bytearray(0x40)
            struct.pack_into("<f", own, 0x30, x - anchor)
            cpu = A64({self.PAGE: self.map_page(canvas)[0], self.PARENT: parent_pane, self.PANE: pane, self.MATRIX: own},
                      {11: self.PAGE, 10: self.PARENT, 19: self.PANE}, {3: struct.pack("<4f", anchor, 7.0, 0.0, 1.0)})
            cpu.run(move)
            self.assertEqual(cpu.x[9], 0x1234)
            moved = struct.unpack("<4f", cpu.v[3])
            self.assertEqual(moved[1:], (7.0, 0.0, 1.0))
            return x - anchor + moved[0]

        def width(name, parent, canvas, units=1920):
            root = parent is None
            matrix = bytearray(0x40)
            cpu = A64({self.PAGE: self.map_page(canvas)[0], self.PARENT: self.pane(self.MAP.get(parent, 0x11896829)),
                       self.PANE: self.pane(self.MAP.get(name, 0x12345678), None if root else self.PARENT, width=units),
                       self.MATRIX: matrix},
                      {8: self.MATRIX, 9: 0x3f800000, 11: self.PAGE, 19: self.PANE},
                      {6: struct.pack("<f", 1.0).ljust(16, b"\0")})
            cpu.run(scale)
            self.assertEqual((cpu.x[8], matrix[0x3c:0x40]), (self.MATRIX, struct.pack("<f", 1.0)))
            return struct.unpack("<f", cpu.v[6][:4])[0]

        for canvas in (2560, 2580, 2592, 3840):
            dx = (canvas - 1920) / 2
            for x in (-960.0, 960.0):
                edge = -canvas / 2 if x < 0 else canvas / 2
                self.assertEqual(place("a stone", "NULL_frame_side", x, canvas), edge)
                self.assertEqual(place("a stone", "NULL_frame_side", x, canvas, anchor=x), edge)   # at the parent's side
            for name, x in (("NULL_lt", -960.0), ("NULL_lb", -960.0), ("NULL_rt", 960.0), ("NULL_rb", 960.0),
                            ("strip", -960.0)):
                self.assertEqual(place(name, "NULL_all", x, canvas), x + (dx if x > 0 else -dx))
            for name, parent in (("another", "NULL_all"), ("PIC_fade", "NULL_root"), ("NULL_frame_side", "NULL_all"),
                                 ("another", "strip"), ("PIC_appline_u", "NULL_all")):
                self.assertEqual(place(name, parent, -960.0, canvas), -960.0)
            for name, parent in (("a bar", "NULL_frame_updown"), ("a ripple", "NULL_appline"), ("PIC_appline_u", "NULL_all"),
                                 ("PIC_appline_sh_d", "NULL_all"), ("PIC_scanning_line", "NULL_all"),
                                 ("PIC_main_parts_eff_sheikahblue", "NULL_all"), ("WIN_glow_blue", "NULL_all")):
                self.assertAlmostEqual(width(name, parent, canvas), canvas / 1920, places=6)
            for name, parent in (("a stone", "NULL_frame_side"), ("NULL_frame_updown", "NULL_all"), ("another", None),
                                 ("PIC_fade", "NULL_root")):
                self.assertEqual(width(name, parent, canvas), 1.0)
            # the preparations before a battle, and the shade behind the map's lists: read in the game as (x, width)
            for name, x, units in (("PIC_base_header", 0, 1920), ("PIC_base", 0, 1920), ("PIC_bg_btl_preparation", -168, 1584),
                                   ("WIN_base_bk", 0, 1962), ("PIC_base_green", 0, 1920), ("PIC_base_zonau", 0, 2048),
                                   ("PIC_eff_wave_00", 0, 2048), ("PIC_eff_wave_01", 0, 2048)):
                half = units / 2 * width(name, "NULL_top", canvas, units)
                self.assertLessEqual(x - half, -canvas / 2 + 1e-3)          # from the left edge
                self.assertGreater(x + half, 900 if units == 1584 else canvas / 2)
            for name, units in (("PIC_base", 256), ("PIC_base", 1500), ("WIN_base_bk", 260), ("another", 1920)):
                self.assertEqual(width(name, "NULL_btn", canvas, units), 1.0)
            left = place("PIC_cmn_bg_gra_l", "NULL_bg", -960.0, canvas)     # its left edge, and its right one as it was
            self.assertEqual(left, -canvas / 2)
            self.assertAlmostEqual(left + 600 * width("PIC_cmn_bg_gra_l", "NULL_bg", canvas, 600), -360.0, places=3)
        self.assertEqual((place("NULL_lt", "NULL_all", -960.0, 1920), width("PIC_appline_u", "NULL_all", 1920)),
                         (-960.0, 1.0))

    def test_a_menus_background_and_bars_fill_a_wider_canvas(self):
        """hwaoi_wide_menu (GitHub #139): the copy of the last picture a menu shows blurred behind itself, its shade, the
        bars above and below, the effect that turns a page and the pictures behind the map's menus get the canvas's
        width, a shop's its height too; panes of other layouts with the same names, narrower ones and everything else
        keep theirs."""
        _, words = self.wide_set("hwaoi_wide_menu", "TOTK_WIDE_MENU", 0xaffca4, 0xf9001917)
        self.assertEqual(words[-1], "str x23, [x8, #0x30]")       # the original instruction stays
        patches_c = (ROOT / "runtime/patches.c").read_text(encoding="utf-8")
        self.assertIn('"hwaoi_wide_menu", "hwaoi_wide_cover", "hwaoi_wide_onscreen"};', patches_c)   # off with the canvas

        def width(name, parent, canvas, units=1920, scale=1.0):
            matrix = bytearray(0x40)
            cpu = A64({self.PAGE: self.map_page(canvas)[0], self.PARENT: self.pane(self.MAP.get(parent, 0x12345679)),
                       self.PANE: self.pane(self.MAP.get(name, 0x12345678), self.PARENT if parent else None, width=units),
                       self.MATRIX: matrix},
                      {8: self.MATRIX, 11: self.PAGE, 19: self.PANE, 23: 0x3f800000},
                      {6: struct.pack("<f", scale).ljust(16, b"\0"), 21: struct.pack("<f", 0.75).ljust(16, b"\0")})
            cpu.run(words)
            self.assertEqual((cpu.x[8], cpu.x[19], cpu.x[23]), (self.MATRIX, self.PANE, 0x3f800000))
            self.assertEqual(matrix[0x30:0x38], struct.pack("<Q", 0x3f800000))
            wide, high = (struct.unpack("<f", cpu.v[r][:4])[0] for r in (6, 21))
            self.assertAlmostEqual(high, 0.75 * (wide / scale if name == "shop" else 1.0), places=5)
            return wide
        capture = "PIC_ktglkids_scl_capture_plane_full_rgba8"
        for canvas in (2560, 2580, 2592, 3840):
            for name, parent in ((capture, "NULL_top"), ("BLUR_capture", "NULL_top"), ("PIC_cmn_parts", "NULL_top"),
                                 (capture + "_2", "NULL_top"), ("PIC_base_tabmenu", "NULL_all"),
                                 ("PIC_base_keyguide", "NULL_keyguide"), ("pic_downside", "NULL_top"), ("pic_upside", "NULL_top"),
                                 ("PIC_bg_star", "NULL_all"), ("PIC_bg_star_eff", "NULL_all"), ("BLUR_still_facilities", None),
                                 ("shop", "NULL_all"), ("PIC_rendertarget_base", "NULL_all")):
                self.assertAlmostEqual(width(name, parent, canvas) * 1920, canvas, places=3)
                self.assertAlmostEqual(width(name, parent, canvas, scale=0.5) * 1920, canvas / 2, places=3)
                self.assertEqual(width(name, parent, canvas, units=560), 1.0)
            # a character panel's mask, the page effect's own copy (its parent is widened), other panes, a root
            for name, parent in (("PIC_cmn_parts", "NULL_mask"), (capture, "pic_downside"), ("PIC_cmn_parts", None),
                                 ("PIC_cmn_parts", "NULL_all"), ("another", "NULL_top"), ("another", None),
                                 ("NULL_top", "NULL_root")):
                self.assertEqual(width(name, parent, canvas), 1.0)
        self.assertEqual(width("BLUR_capture", "NULL_top", 1920), 1.0)

    def test_a_shade_that_ends_at_the_screens_edge_goes_on_to_the_canvass(self):
        """hwaoi_wide_menu (GitHub #139): the aside quests' panel and the gallery's strip, as high as the screen, end where
        a 16:9 picture ends; their outer end moves to the canvas's edge and the inner one stays, whatever their pivot."""
        _, scale = self.wide_set("hwaoi_wide_menu", "TOTK_WIDE_MENU", 0xaffca8, 0xbd003908)
        _, move = self.wide_set("hwaoi_wide_menu", "TOTK_WIDE_MENU", 0xaffe90, 0x4e141fe3)
        self.assertEqual((scale[-1], move[-1]), ("str s8, [x8, #0x38]", "mov v3.s[2], wzr"))   # the originals stay
        f = lambda *x: struct.pack("<%df" % len(x), *x).ljust(16, b"\0")

        def ends(name, parent, left, right, canvas, pivot, height=1080, own=1.0):
            """Where a pane that spans left..right around its pivot (0 left, 1 middle, 2 right) ends on this canvas."""
            pane = self.pane(self.MAP.get(name, 0x12345678), self.PARENT if parent else None, width=int(right - left))
            struct.pack_into("<h", pane, 0xf2, height)
            pane[0x10c] = pivot << 4 | 1
            memory = {self.PAGE: self.map_page(canvas)[0], self.PARENT: self.pane(self.MAP.get(parent, 0x12345679)),
                      self.PANE: pane, self.MATRIX: bytearray(0x40)}
            cpu = A64(memory, {8: self.MATRIX, 11: self.PAGE, 19: self.PANE}, {6: f(own), 8: f(1.0)})
            cpu.run(scale)
            wide = struct.unpack("<f", cpu.v[6][:4])[0]
            at = left + (right - left) * pivot / 2
            cpu = A64(memory, {11: self.PAGE, 19: self.PANE}, {3: f(at, 7.0, 3.0, 1.0)})
            cpu.run([*move[:-1], "nop"])
            at, y = struct.unpack("<2f", cpu.v[3][:8])
            self.assertEqual(y, 7.0)
            width = (right - left) * wide
            return round(at - width * pivot / 2, 2), round(at + width * (2 - pivot) / 2, 2)
        for canvas in (2560, 2580, 2592, 3840):
            dx = (canvas - 1920) / 2
            for pivot in (0, 1, 2):
                self.assertEqual(ends("WIN_base", "NULL_base", 20, 964, canvas, pivot), (20, 964 + dx))
                for name in ("PIC_cmn_parts_black", "PIC_cmn_parts_green"):
                    self.assertEqual(ends(name, "NULL_inout", -960, -672, canvas, pivot), (-960 - dx, -672))
                # a menu's window of the same name, the same name elsewhere, another pane, a root
                self.assertEqual(ends("WIN_base", "NULL_base", 20, 964, canvas, pivot, height=600), (20, 964))
                for name, parent in (("WIN_base", "NULL_all"), ("PIC_cmn_parts_black", "NULL_all"), ("WIN_base", "NULL_inout"),
                                     ("another", "NULL_base"), ("another", None), ("WIN_base", None)):
                    self.assertEqual(ends(name, parent, 20, 964, canvas, pivot), (20, 964))
        self.assertEqual(ends("WIN_base", "NULL_base", 20, 964, 1920, 1), (20, 964))

    def test_the_abilities_strip_has_a_target_as_wide_as_the_canvas(self):
        """hwaoi_wide_menu (GitHub #139): the layout factory's width of a render target, kept at main+ae64d8 for its
        texture, is the canvas's for the one of 1920x220, the strip behind the abilities' list. Its pane, set to 1920 again
        by the layout, gets the same width where its matrix is built, before hwaoi_wide_parked (main+affe84) takes it for a
        pane parked left of the screen, which had moved the strip."""
        _, matrix = self.wide_set("hwaoi_wide_menu", "TOTK_WIDE_MENU", 0xaffca8, 0xbd003908)

        def pane_width(name, width, canvas):
            pane = self.pane(self.MAP.get(name, 0x12345678), None, width=width)
            struct.pack_into("<h", pane, 0xf2, 220)
            cpu = A64({self.PAGE: self.map_page(canvas)[0], self.PANE: pane, self.MATRIX: bytearray(0x40)},
                      {8: self.MATRIX, 11: self.PAGE, 19: self.PANE},
                      {6: struct.pack("<f", 1.0).ljust(16, b"\0"), 8: struct.pack("<f", 1.0).ljust(16, b"\0")})
            cpu.run(line.replace("ldur ", "ldr ") for line in matrix)
            self.assertEqual(struct.unpack("<f", cpu.v[6][:4])[0], 1.0)      # its scale stays: what it holds follows it
            return struct.unpack_from("<h", pane, 0xf0)[0]
        for canvas in (2560, 2580, 2592, 3840):
            self.assertEqual(pane_width("RT_rendertarget_base", 1920, canvas), canvas)
            self.assertEqual(pane_width("RT_rendertarget_base", canvas, canvas), canvas)      # built again: once is enough
            for name, width in (("another", 1920), ("RT_rendertarget_base", 960), ("PIC_rendertarget_base", 1920)):
                self.assertEqual(pane_width(name, width, canvas), width)
        self.assertEqual(pane_width("RT_rendertarget_base", 1920, 1920), 1920)
        _, words = self.wide_set("hwaoi_wide_menu", "TOTK_WIDE_MENU", 0xae64d8, 0xb81b03b8)
        self.assertEqual(words[-1], "stur w24, [x29, #-0x50]")   # the original instruction stays

        def kept(width, height, canvas):
            FRAME = 0x60000
            frame = bytearray(0x100)
            struct.pack_into("<I", frame, 0xa0, height)      # kept by the instruction nine before; w25 is a pointer by now
            cpu = A64({self.PAGE: self.map_page(canvas)[0], FRAME: frame},
                      {11: self.PAGE, 24: width, 25: 0x1eaec3990, 29: FRAME + 0x100})
            cpu.run(line.replace("ldur ", "ldr ").replace("stur ", "str ") for line in words)
            self.assertEqual(cpu.x[25], 0x1eaec3990)
            return struct.unpack_from("<I", frame, 0xb0)[0]
        for canvas in (2560, 2580, 2592, 3840):
            self.assertEqual(kept(1920, 220, canvas), canvas)
            for size in ((1920, 200), (1920, 320), (1740, 200), (1764, 892), (220, 1920), (560, 760)):   # others in the game
                self.assertEqual(kept(*size, canvas), size[0])
        self.assertEqual(kept(1920, 220, 1920), 1920)

    def test_a_marker_counts_as_on_the_screen_up_to_the_canvass_edges(self):
        """hwaoi_wide_onscreen (GitHub #104): the two bounds of x a marker's place is compared with move out by half the
        canvas's extra width, so the map's pointer beside the strip of layers shows where the strip stands."""
        site = lambda address, original: self.wide_set("hwaoi_wide_onscreen", "TOTK_WIDE_ONSCREEN", address, original)[1]
        # main+160fd1c: the left bound is made of v2 (0) into v3, the right one of v4 (1920, main+1610444) into v0; in
        # main+161056c of v1 into v2, and of v3 (main+16106cc) into v0. The marker's margin is in v0 before both.
        tests = [(site(0x16103f8, 0x1e203843), 2, 3, site(0x1610448, 0x1e242800), 4),
                 (site(0x1610690, 0x1e203822), 1, 2, site(0x16106d0, 0x1e232800), 3)]
        f = lambda x: struct.pack("<f", x).ljust(16, b"\0")

        def bounds(canvas, margin):
            found = set()
            for left, zero, low, right, width in tests:
                cpu = A64({self.PAGE: self.map_page(canvas)[0]}, {9: self.PAGE, 10: self.PAGE},
                          {0: f(margin), zero: f(0.0)})
                cpu.run(left)
                bound = struct.unpack("<f", cpu.v[low][:4])[0]
                cpu.v[width] = f(1920.0)
                cpu.run(right)
                found.add((bound, struct.unpack("<f", cpu.v[0][:4])[0]))
            self.assertEqual(len(found), 1)     # both functions ask the same
            return found.pop()
        self.assertEqual(bounds(1920, 40.0), (-40.0, 1960.0))     # the game's own
        for canvas in (2560, 2580, 2592, 3840):
            dx = (canvas - 1920) / 2
            self.assertEqual(bounds(canvas, 40.0), (-40.0 - dx, 1960.0 + dx))
            pointer = 960 - 707 - dx        # beside the strip, read in the game at 16:9's x -707 from the middle
            self.assertTrue(bounds(canvas, 0.0)[0] <= pointer <= bounds(canvas, 0.0)[1])

    def test_the_map_is_left_out_behind_a_full_screen_picture(self):
        """hwaoi_wide_cover (GitHub #104): while a shop's or the dispenser's picture is drawn at full opacity, the world
        map's pane has no children to draw, and a few frames after the last one it has them again."""
        _, mark = self.wide_set("hwaoi_wide_cover", "TOTK_WIDE_COVER", 0xb04548, 0xb9010408)
        _, children = self.wide_set("hwaoi_wide_cover", "TOTK_WIDE_COVER", 0xafe400, 0xb9403ab6)
        self.assertEqual(mark[0], "str w8, [x0, #0x104]")         # the original instructions stay
        self.assertEqual(children[0], "ldr w22, [x21, #0x38]")
        source = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        self.assertIn("(uint32_t *)(void *)(page + 0x788), (uint32_t)present + MAP_FRAMES, __ATOMIC_RELAXED);", source)
        self.assertIn("    res_frame(n);\n", (ROOT / "runtime/boot.c").read_text(encoding="utf-8"))
        page, frames = self.map_page(3840)
        self.assertEqual(frames, 4)

        def draw(name, present, alpha=255):
            struct.pack_into("<I", page, 0x788, present + frames)
            pane = self.pane(self.MAP.get(name, 0x12345678), alpha=alpha)
            cpu = A64({self.PAGE: page, self.PANE: pane}, {0: self.PANE, 8: 0x1b1ad, 9: 0x1b18d, 10: self.PAGE})
            cpu.run(mark)
            self.assertEqual(struct.unpack_from("<I", pane, 0x104)[0], 0x1b1ad)
            self.assertEqual((cpu.x[0], cpu.x[8], cpu.x[9]), (self.PANE, 0x1b1ad, 0x1b18d))

        def count(name, present, n=1):
            struct.pack_into("<I", page, 0x788, present + frames)
            cpu = A64({self.PAGE: page, self.PANE: self.pane(self.MAP.get(name, 0x12345678), children=n)},
                      {9: self.PAGE, 21: self.PANE})
            cpu.run(children)
            return cpu.x[22]

        for present in range(6):                                  # no picture yet, from the first frame on
            self.assertEqual(count("NULL_worldmap_size", present), 1)
        for picture in ("shop", "PIC_bg_minus", "PIC_bg_sky"):
            page[:] = self.map_page(3840)[0]
            draw("PIC_fade", 100), draw("another", 100), draw(picture, 100, alpha=254), draw(picture, 100, alpha=0)
            self.assertEqual(count("NULL_worldmap_size", 100), 1)   # another picture, or this one still fading in
            for present in range(100, 130):
                draw(picture, present)
                self.assertEqual(count("NULL_worldmap_size", present + 1), 0)
                self.assertEqual(count("another", present + 1, 28), 28)
            self.assertEqual([count("NULL_worldmap_size", 129 + k) for k in range(1, 6)], [0, 0, 0, 1, 1])

    def test_field_of_view_scales_the_angle_where_it_is_read(self):
        # GitHub #21: the camera keeps its vertical view angle at +0x1f1c. Each site keeps the original load, loads the
        # factor (res_fov_live: TOTK_FOV / 100, 1.0 from res_init) into a free register through a scratch register and
        # multiplies: the frustum main+2cf234 (ldr s0, [x20, #0x1f1c], x8 and s1, the f32 at page +0x3c) and the camera
        # update's copy for the projection main+2e74bc (ldr s0, [x19, #0x1f1c]) for the battle view's cameras only.
        table = self.table()
        rows = table.for_module("main", 0x7000000000)
        named = {name: env for name, env, _ in table.sets}
        self.assertEqual(named.get("fov"), "TOTK_FOV_PATCH")
        self.assertNotIn("fov_view", named)
        fov_sites = sorted(off for off, (k, _, _) in table.sites["main"].items() if table.sets[k][0] == "fov")
        self.assertEqual(fov_sites, [0x2cf234, 0x2cf474, 0x2e74bc, 0x84acf8])
        # The scene view's projection (the units' labels): main+84acd0's read of the angle, ldr s0, [x19, #0x148], scaled
        # when [[x29] + 8] is the return address at page +0xd0, without flags: the factor at page +0xe0 or 1.0 at +0xe4.
        k, words, original = table.sites["main"][0x84acf8]
        self.assertEqual(original, 0xbd400000 | (0x148 // 4) << 10 | 19 << 5)
        words = rows[0x7000000000 + 0x84acf8][1]
        self.assertEqual(words[0], original)
        self.assertEqual((words[1] & 0x9f000000, words[1] & 31), (0x90000000, 9))
        imm = ((words[1] >> 5) & 0x7ffff) << 2 | (words[1] >> 29) & 3
        imm -= (1 << 21) if imm & (1 << 20) else 0
        self.assertEqual(((0x7000000000 + 0x84acf8) & ~0xfff) + (imm << 12), table.page)
        self.assertEqual(words[2:], [0xf94003aa, 0xf940054a, 0xf940692b,   # ldr x10, [x29]; ldr x10, [x10, #8]; ldr x11, [x9, #0xd0]
                                     0xca0b014c, 0xcb0c03ed, 0xaa0d018c,   # eor x12, x10, x11; neg x13, x12; orr x12, x12, x13
                                     0xd37ffd8c, 0x91038129, 0xbc6c7931,   # lsr x12, x12, #63; add x9, x9, #0xe0; ldr s17, [x9, x12, lsl #2]
                                     0x1e310800])                          # fmul s0, s0, s17
        source = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        self.assertIn("uint64_t scene_view_return = 0x7001e93e60ull;", source)
        self.assertGreaterEqual(source.count("fov_view_page("), 3)
        self.assertIn("float view_factor[2] = {k, 1.0f};", source)
        # The setter main+2cf3a0: the original reads the aspect (ldr s0, [x19, #0x1f20]) and the angle in s8 is scaled.
        k, words, original = table.sites["main"][0x2cf474]
        self.assertEqual(original, 0xbd400000 | (0x1f20 // 4) << 10 | 19 << 5)
        words = rows[0x7000000000 + 0x2cf474][1]
        self.assertEqual((len(words), words[0]), (4, original))
        self.assertEqual((words[1] & 0x9f000000, words[1] & 31), (0x90000000, 9))
        imm = ((words[1] >> 5) & 0x7ffff) << 2 | (words[1] >> 29) & 3
        imm -= (1 << 21) if imm & (1 << 20) else 0
        self.assertEqual(((0x7000000000 + 0x2cf474) & ~0xfff) + (imm << 12), table.page)
        self.assertEqual(words[2], 0xbd400000 | (0x3c // 4) << 10 | 9 << 5 | 16)   # LDR s16, [x9, #0x3c]
        self.assertEqual(words[3], 0x1e200800 | 16 << 16 | 8 << 5 | 8)              # FMUL s8, s8, s16
        # The camera update main+2e74bc: scaled when [[x29] + 8], the return address of the virtual +0x478's frame, is
        # one of the battle view's six calls (main+1e99bcc at page +0xd8 .. +0x764), without flags: the factor at page
        # +0xe0 or 1.0 at +0xe4 (the Plus menu's 3D model and the world map have cameras of the same class).
        k, words, original = table.sites["main"][0x2e74bc]
        self.assertEqual(original, 0xbd400000 | (0x1f1c // 4) << 10 | 19 << 5)   # LDR s0, [x19, #0x1f1c]
        words = rows[0x7000000000 + 0x2e74bc][1]
        self.assertEqual(words[0], original)
        self.assertEqual((words[1] & 0x9f000000, words[1] & 31), (0x90000000, 9))
        imm = ((words[1] >> 5) & 0x7ffff) << 2 | (words[1] >> 29) & 3
        imm -= (1 << 21) if imm & (1 << 20) else 0
        self.assertEqual(((0x7000000000 + 0x2e74bc) & ~0xfff) + (imm << 12), table.page)
        self.assertEqual(words[2:], [0xf94003aa, 0xf940054a, 0xf9406d2b,   # ldr x10, [x29]; ldr x10, [x10, #8]; ldr x11, [x9, #0xd8]
                                     0xcb0b014a, 0xd280ec8c, 0xcb0a018c,   # sub x10, x10, x11; mov x12, #0x764; sub x12, x12, x10
                                     0xaa0a018c, 0xd37ffd8c, 0x91038129,   # orr x12, x12, x10; lsr x12, x12, #63; add x9, x9, #0xe0
                                     0xbc6c7931, 0x1e310800])              # ldr s17, [x9, x12, lsl #2]; fmul s0, s0, s17
        mask = (1 << 64) - 1

        def row(ret):   # the table row those instructions pick for a return address: 0 = the factor, 1 = 1.0
            d = (ret - 0x7001e99bcc) & mask
            return ((0x764 - d) & mask | d) >> 63
        self.assertEqual([row(r) for r in (0x7001e99bcc, 0x7001e99d68, 0x7001e99f50, 0x7001e9a008, 0x7001e9a208,
                                           0x7001e9a330)], [0] * 6)                     # the battle view's six calls
        self.assertEqual([row(r) for r in (0x70004f2840, 0x70019cf2e4, 0x7001e99bc8, 0x7001e9a334, 0, mask)],
                         [1] * 6)                     # the Plus menu, the world map, just outside, nonsense
        self.assertIn("battle_view_first = 0x7001e99bccull", source)
        self.assertIn("memcpy(page + 0xd8, &battle_view_first, sizeof battle_view_first);", source)
        for off, (base, scratch, factor) in {0x2cf234: (20, 8, 1)}.items():
            k, words, original = table.sites["main"][off]
            self.assertEqual(original, 0xbd400000 | (0x1f1c // 4) << 10 | base << 5)     # LDR s0, [x<base>, #0x1f1c]
            words = rows[0x7000000000 + off][1]
            self.assertEqual(len(words), 4)
            self.assertEqual(words[0], original)
            adrp = words[1]
            self.assertEqual((adrp & 0x9f000000, adrp & 31), (0x90000000, scratch))
            imm = ((adrp >> 5) & 0x7ffff) << 2 | (adrp >> 29) & 3
            imm -= (1 << 21) if imm & (1 << 20) else 0
            self.assertEqual(((0x7000000000 + off) & ~0xfff) + (imm << 12), table.page)
            self.assertEqual(words[2], 0xbd400000 | (0x3c // 4) << 10 | scratch << 5 | factor)  # LDR s<f>, [x<sc>, #0x3c]
            self.assertEqual(words[3], 0x1e200800 | factor << 16)                               # FMUL s0, s0, s<f>
        text = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        self.assertIn("memcpy((uint8_t *)rt_patch_page() + 60, &k, sizeof k)", text)
        self.assertGreaterEqual(text.count("memcpy(page + 60, &fov_factor") + text.count("memcpy(own_page + 60, &fov_factor"), 2)

    def test_native_presets_and_invalid_forms(self):
        cc = compiler()
        if not cc:
            self.skipTest("no C compiler: set AOD_TEST_CC to clang")
        source = r'''
#include <assert.h>
#include "hwaoi_display.h"
int main(void) {
 const char *names[]={"1280x720","1920x1080","2560x1440","3840x2160","2560x1080","3440x1440","3840x1600","5120x1440","5120x2160"};
 unsigned widths[]={1280,1920,2560,3840,2560,3440,3840,5120,5120}, heights[]={720,1080,1440,2160,1080,1440,1600,1440,2160};
 unsigned canvas_widths[]={1920,1920,1920,1920,2560,2580,2592,3840,2560};   // 1080 high, the output's shape
 unsigned size[2], canvas[2], window[2]; float scale;
 for(unsigned i=0;i<9;i++) { assert(hwaoi_display_size(names[i],size));
  hwaoi_display_window(size,window);   // the game's own 3840x2160 while the output fits in it, else as wide as the output
  assert(window[0]==(i<7?3840:5120) && window[1]==2160 && window[0]>=size[0] && window[1]>=size[1]);
  assert(size[0]==widths[i] && size[1]==heights[i]);
  hwaoi_display_canvas(size,canvas,&scale);
  assert(canvas[0]==canvas_widths[i] && canvas[1]==1080);
  assert(scale==(float)heights[i]/1080.0f);   // canvas units to pixels, the same on both axes
  assert(canvas[0]*scale>size[0]-1.0f && canvas[0]*scale<size[0]+1.0f);
  float dx=hwaoi_display_quad_offset(size,scale), want=i<4?0.0f:(size[0]-1920.0f*scale)/2;   // quads placed for 1920
  assert(dx>want-0.01f && dx<want+0.01f); }
 { unsigned uw[2]={2560,1080},uw3[2]={3440,1440},uw32[2]={5120,1440}; assert(hwaoi_display_quad_offset(uw,1.0f)==320.0f);
   float d3=hwaoi_display_quad_offset(uw3,1440.0f/1080.0f); assert(d3>439.9f&&d3<440.1f);
   float d32=hwaoi_display_quad_offset(uw32,1440.0f/1080.0f); assert(d32>1279.9f&&d32<1280.1f); }
 { unsigned tall[2]={3840,2400},w2[2]; hwaoi_display_window(tall,w2); assert(w2[0]==3840&&w2[1]==2400); }
 unsigned odd[2]={2561,1080}; hwaoi_display_canvas(odd,canvas,&scale); assert(canvas[0]==2562);   // even widths
 unsigned none[2]={0,0}; hwaoi_display_canvas(none,canvas,&scale); assert(canvas[0]==1920&&canvas[1]==1080&&scale==1.0f);
 const char *bad[]={0,"","1920X1080","1920x1080extra","3840x2161","5120x2161","-1920x1080"," 1920x1080"};
 for(unsigned i=0;i<sizeof bad/sizeof *bad;i++) {size[0]=111;size[1]=222;
  assert(!hwaoi_display_size(bad[i],size));assert(size[0]==111&&size[1]==222);}
 unsigned output[2],scene[2];uint64_t child,parent,extra;
 assert(hwaoi_display_dimensions("3840x2160",NULL,output,scene));
 assert(hwaoi_display_pool_plan(scene,NULL,NULL,&child,&parent,&extra));
 assert(child==0x1c0100000ull&&parent==0x1d8c05008ull&&extra==0x9d200000ull);
 assert(hwaoi_display_dimensions("3840x2160","1920x1080",output,scene));
 assert(hwaoi_display_pool_plan(scene,NULL,NULL,&child,&parent,&extra));
 assert(child==0x122f00000ull&&parent==0x13ba05008ull&&!extra);
 assert(!hwaoi_display_dimensions("1920x1080","3840x2160",output,scene));
 for(unsigned i=0;i<2;i++) {
  assert(hwaoi_display_dimensions(names[i],NULL,output,scene));
  assert(hwaoi_display_pool_plan(scene,NULL,NULL,&child,&parent,&extra));assert(!extra&&child==0x122f00000ull);
 }
 assert(hwaoi_display_dimensions(names[2],NULL,output,scene));   // 1440p: 838 MiB per extra 1080p of pixels
 assert(hwaoi_display_pool_plan(scene,NULL,NULL,&child,&parent,&extra));
 assert(child==0x14ba00000ull&&parent==0x164505008ull&&extra==0x28c00000ull);
 assert(hwaoi_display_pool_plan(scene,NULL,"1",&child,&parent,&extra)&&extra==0x5d200000ull);
 scene[0]=3840;scene[1]=2160;
 assert(hwaoi_display_pool_plan(scene,NULL,"0",&child,&parent,&extra)&&!extra);
 assert(hwaoi_display_pool_plan(scene,NULL,"5120",&child,&parent,&extra));
 assert(child==0x140000000ull&&parent==0x158b05008ull&&extra==0x1d200000ull);
 // 32:9: the scene's 2141 MiB and the 5120x2160 window's 32 MiB (three textures, 4 bytes a pixel) above the base
 assert(hwaoi_display_dimensions("5120x1440",NULL,output,scene));
 hwaoi_display_window(output,window);
 assert(hwaoi_display_pool_plan(scene,window,NULL,&child,&parent,&extra));
 assert(child==0x1aac00000ull&&parent==0x1c3705008ull&&extra==0x87e00000ull);
 // 5120x2160, the largest: 3631 MiB and the window's 32, with room left under the guest heap's 13 GiB
 assert(hwaoi_display_dimensions("5120x2160",NULL,output,scene));
 hwaoi_display_window(output,window);
 assert(window[0]==5120&&window[1]==2160);
 assert(hwaoi_display_pool_plan(scene,window,NULL,&child,&parent,&extra));
 assert(child==(8318ull<<20)&&extra==(3664ull<<20)&&(9ull<<30)+extra<(13ull<<30));
 unsigned game_window[2]={3840,2160};   // the game's own window adds nothing
 assert(hwaoi_display_dimensions("3840x2160",NULL,output,scene));
 assert(hwaoi_display_pool_plan(scene,game_window,NULL,&child,&parent,&extra)&&child==0x1c0100000ull);
 // what the game culls with: 1 at every 16:9 size, the picture's share of the width beyond it
 for(unsigned i=0;i<3;i++){assert(hwaoi_display_dimensions(names[i],NULL,output,scene));assert(hwaoi_display_cull_scale(output)==1.0f);}
 assert(hwaoi_display_dimensions("3840x2160",NULL,output,scene));assert(hwaoi_display_cull_scale(output)==1.0f);
 assert(hwaoi_display_dimensions("2560x1080",NULL,output,scene));assert(hwaoi_display_cull_scale(output)==0.75f);
 assert(hwaoi_display_dimensions("5120x1440",NULL,output,scene));assert(hwaoi_display_cull_scale(output)==0.5f);
 assert(hwaoi_display_dimensions("3440x1440",NULL,output,scene));
 assert(hwaoi_display_cull_scale(output)>0.74418f&&hwaoi_display_cull_scale(output)<0.74419f);
 scene[0]=3840;scene[1]=2160;
 const char *invalid[]={"","2","yes","+1"};
 for(unsigned i=0;i<4;i++){child=1;parent=2;extra=3;assert(!hwaoi_display_pool_plan(scene,NULL,invalid[i],&child,&parent,&extra));
  assert(child==1&&parent==2&&extra==3);}
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "display.c"; path.write_text(source)
            exe = path.with_suffix(".exe")
            subprocess.run([str(cc), "-O2", "-I", str(ROOT / "runtime"), str(path), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_application_growth_is_profile_scoped(self):
        cc = compiler()
        if not cc:
            self.skipTest("no C compiler: set AOD_TEST_CC to clang")
        sys.path.insert(0, str(ROOT / "tests"))
        from nvn2_compute_c0_test import function
        text = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        policy = (function(text, "static const char *output_setting(") + "\n" +
                  function(text, "uint64_t res_heap_extra_bytes("))
        source = r'''
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include "hwaoi_display.h"
#define RT_TARGET_HWAOI 1
static const char *resolution="1920x1080",*native,*experiment,*scene_override,*render_scale="100";
static const char *auto_pick="1920x1080";
static const char *auto_output(void){return auto_pick;}          /* what OUTPUT_RES=auto picked for the screen */
static int profile=1,foreign_heap_reads;
static int rt_patch_set(const char *name){assert(!strcmp(name,"hwaoi_display"));return profile?0:-1;}
static const char *cfg_value(const char *name){
 if(!strcmp(name,"TOTK_RENDER_SCALE"))return render_scale;
 assert(!strcmp(name,"TOTK_OUTPUT_RES"));return resolution;
}
static const char *cfg_get(const char *name){
 if(!strcmp(name,"TOTK_NATIVE_1080"))return native;
 if(!strcmp(name,"TOTK_SCENE_RES"))return scene_override;
 assert(!strcmp(name,"TOTK_DISPLAY_POOL_TEST"));return experiment;
}
static void rt_fatal(const char *fmt,...){(void)fmt;exit(73);}
static uint64_t res_heap_extra_kib(void){foreign_heap_reads++;return 42;}
''' + policy + r'''
int main(int argc,char **argv){
 assert(argc==2);if(!strcmp(argv[1],"bad")){resolution="3840x2161";res_heap_extra_bytes();return 1;}
 assert(!res_heap_extra_bytes());resolution="2560x1440";assert(res_heap_extra_bytes()==0x28c00000ull);
 resolution="3840x2160";assert(res_heap_extra_bytes()==0x9d200000ull);
 resolution="5120x1440";assert(res_heap_extra_bytes()==0x87e00000ull);   /* 32:9: the scene's and the window's */
 resolution="3840x2160";
 resolution="auto";assert(!res_heap_extra_bytes());                /* auto: the growth of the size it picked */
 auto_pick="2560x1440";assert(res_heap_extra_bytes()==0x28c00000ull);resolution="3840x2160";
 scene_override="1920x1080";assert(!res_heap_extra_bytes());scene_override=NULL;
 native="0";assert(!res_heap_extra_bytes());native=NULL;
 render_scale="game";assert(!res_heap_extra_bytes());              /* the game's own 3D resolution: no native growth */
 native="1";assert(res_heap_extra_bytes()==0x9d200000ull);native=NULL;render_scale="100";   /* forced on wins */
 profile=0;assert(!res_heap_extra_bytes());
 assert(!foreign_heap_reads);
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capacity.c"; path.write_text(source)
            exe = path.with_suffix(".exe")
            built = subprocess.run([cc, "-O2", "-I", str(ROOT / "runtime"), str(path), "-o", str(exe)],
                                   capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            subprocess.run([str(exe), "good"], check=True)
            self.assertEqual(subprocess.run([str(exe), "bad"], capture_output=True).returncode, 73)

    def test_original_child_and_parent_capacities_match_observed_pools(self):
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        dis = Cs(CS_ARCH_ARM64, CS_MODE_ARM); dis.detail = True
        table = self.table()
        def wide_constant(offsets):
            value = 0
            for off in offsets:
                word = table.sites["main"][off][2]
                ins = next(dis.disasm(struct.pack("<I", word), off))
                if ins.mnemonic == "mov":
                    value = ins.operands[1].imm
                else:
                    self.assertEqual(ins.mnemonic, "movk")
                    shift = ins.operands[1].shift.value
                    value = value & ~(0xffff << shift) | ins.operands[1].imm << shift
            return value
        child = wide_constant((0x19eb098, 0x19eb09c))
        parent = wide_constant((0x1af1af8, 0x1af1afc, 0x1af1b00))
        self.assertEqual(child, 4655 * 1024 * 1024)
        self.assertEqual(parent, (4655 + 45 + 350) * 1024 * 1024 + 0x5008)
        self.assertEqual(parent - child, 395 * 1024 * 1024 + 0x5008)
        # The presented window (GitHub #8, 32:9): each writer of the descriptor's largest window packs {3840, 2160}, and
        # res_init writes page +0x90 for them
        for pair in ((0x6fd25c, 0x6fd260), (0x6fd974, 0x6fd978), (0x19eb054, 0x19eb060)):
            self.assertEqual(wide_constant(pair), 2160 << 32 | 3840)
        text = (ROOT / "runtime/resolution.c").read_text(encoding="utf-8")
        self.assertIn("memcpy(page + 0x90, &window_dimensions, sizeof window_dimensions);", text)


if __name__ == "__main__":
    unittest.main()
