"""Translator patch 0007 (integer buffer textures keep their numeric type), on an original hand-assembled Maxwell
fragment shader: no game bytes.

Ampere's TLD on a buffer texture of an integer format writes the texels to its registers as integers. Ryujinx declared
every sampled texture with a float sampled type, and the runtime binds the buffer texture's own view (R32_UINT for
HWAoI's light lists, indices and particle data): Vulkan leaves a fetch through a float sampled type from an integer view
undefined (VUID-vkCmdDraw-format-07753, which the validation layer reported in the training field). With the host's
answer "buffer_uint" / "buffer_sint" the texture must be declared with an unsigned / signed 32-bit integer sampled type,
fetched as such, and its texels bitcast to the float registers unchanged; "buffer" stays a float sampled type.
Without the patch the answer is unknown to the translator, which falls back to a 2D texture: no texel buffer at all."""
import glob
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
sys.path.insert(0, str(ROOT / "tools"))
from xlate_smoke import EXIT, PT, SCHED, fragment_code, mov32i  # noqa: E402

EXE = Path(os.environ.get("HWAOI_TEST_XLATE", str(ROOT / "work/build/hwaoi196608/xlate-managed-irbanks/" /
                                                     ("totk_xlate.exe" if os.name == "nt" else "totk_xlate"))))

OP_TYPE_INT, OP_TYPE_FLOAT, OP_TYPE_VECTOR, OP_TYPE_IMAGE, OP_IMAGE_FETCH, OP_BITCAST = 21, 22, 23, 25, 95, 124
DIM_BUFFER = 5


def spirv_val():
    named = os.environ.get("HWAOI_TEST_SPIRV_VAL")
    places = [Path(named)] if named else []
    places += [Path(p) for p in sorted(glob.glob("C:/VulkanSDK/*/Bin/spirv-val.exe"), reverse=True)]
    found = shutil.which("spirv-val")
    places += [Path(found)] if found else []
    return next((p for p in places if p.is_file()), None)


VAL = spirv_val()


def movi(dst, value):
    # MOV32I R<dst>, value (an integer: the buffer element to fetch).
    return 0x0100000000000000 | (value << 20) | (15 << 12) | PT | dst


def tlds_buffer(dest, x, handle):
    # TLDS.LZ.2D R<dest>, R<x>, RZ, handle, R: the form HWAoI's shaders read buffer textures with (the lowerer turns
    # Ampere's TLD.2D.LZ with an RZ Y into it; translator patch 0004 makes it a texel-buffer fetch for a buffer answer).
    return (0xDA00000000000000 | (2 << 53) | (handle << 36) | (255 << 28) | (255 << 20) | (x << 8) | PT | dest)


def program():
    # Combined texture handle of c2 slot 0: c[2]+0x20, in words (Program.cs TexSlot, gfx_shader.c handle_slot).
    ops = [movi(4, 3), mov32i(1, 0.5), mov32i(2, 0.25), mov32i(3, 1.0), tlds_buffer(0, 4, 0x20 // 4), EXIT]
    words = []
    for i in range(0, len(ops), 3):
        batch = ops[i:i + 3]
        words += [SCHED] + batch + [EXIT] * (3 - len(batch))
    return fragment_code()[:80] + struct.pack(f"<{len(words)}Q", *words)


ANSWERS = {"float": "buffer", "uint": "buffer_uint", "sint": "buffer_sint"}


def instructions(data):
    words = struct.unpack(f"<{len(data) // 4}I", data)
    assert words[0] == 0x07230203
    offset = 5
    while offset < len(words):
        count, opcode = words[offset] >> 16, words[offset] & 65535
        assert count and offset + count <= len(words)
        yield opcode, words[offset + 1:offset + count]
        offset += count


def buffer_sampled_types(ops):
    """The sampled type of every texel-buffer image type: 'float', 'uint' or 'sint'."""
    types = {}
    for op, o in ops:
        if op == OP_TYPE_FLOAT:
            types[o[0]] = "float"
        elif op == OP_TYPE_INT:
            types[o[0]] = "sint" if o[2] else "uint"
    return [types.get(o[1]) for op, o in ops if op == OP_TYPE_IMAGE and o[2] == DIM_BUFFER]


def fetch_component(ops):
    """The component type of each OpImageFetch result, and whether that result is bitcast."""
    types, vectors = {}, {}
    for op, o in ops:
        if op == OP_TYPE_FLOAT:
            types[o[0]] = "float"
        elif op == OP_TYPE_INT:
            types[o[0]] = "sint" if o[2] else "uint"
        elif op == OP_TYPE_VECTOR:
            vectors[o[0]] = o[1]
    bitcast = {o[2] for op, o in ops if op == OP_BITCAST}
    return [(types.get(vectors.get(o[0], o[0])), o[1] in bitcast) for op, o in ops if op == OP_IMAGE_FETCH]


@unittest.skipUnless(EXE.is_file(), f"translator not built: {EXE} (py tools/engine.py translator)")
class IntegerBufferTextureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="int-buffer-")
        folder = Path(cls.tmp.name)
        code = folder / "fetch.bin"
        code.write_bytes(program())
        requests = [json.dumps(dict(job=dict(key=key, stage="ps", code=str(code), debug=False, fout={"0": "float"},
                                             tex={"0": answer}), out=str(folder)))
                    for key, answer in ANSWERS.items()]
        cls.result = subprocess.run([str(EXE), "--serve"], input="\n".join(requests) + "\n", capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=60)
        cls.folder = folder

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def module(self, key):
        return list(instructions((self.folder / f"{key}.spv").read_bytes()))

    def test_every_case_translates(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)
        self.assertEqual(self.result.stdout.splitlines(), [f"ok {k}" for k in ANSWERS])

    def test_the_texel_buffer_has_the_answers_numeric_type(self):
        for key in ANSWERS:
            with self.subTest(answer=ANSWERS[key]):
                self.assertEqual(buffer_sampled_types(self.module(key)), [key])

    def test_integer_texels_are_fetched_as_integers_and_kept_as_bits(self):
        for key in ANSWERS:
            with self.subTest(answer=ANSWERS[key]):
                self.assertEqual(fetch_component(self.module(key)), [(key, key != "float")])

    def test_the_modules_validate(self):
        if not VAL:
            self.skipTest("spirv-val not found")
        for key in ANSWERS:
            with self.subTest(answer=ANSWERS[key]):
                r = subprocess.run([str(VAL), "--target-env", "vulkan1.3", str(self.folder / f"{key}.spv")],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
