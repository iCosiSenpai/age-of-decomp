"""FP32 denormals flushed to zero in the game's shader modules (runtime/spirv_denorm.h, vk_caps.c ftz32).

The game's shaders are compiled for NVIDIA's GPU, whose 32-bit float instructions flush denormals; the translated
SPIR-V says nothing about them, and Intel's Windows driver then keeps them: the sky's scattering, drawn into the
environment cube when a map loads, gave a blue of 39,936 where NVIDIA gives 80, and every lit surface turned blue. This
compiles spirv_denorm.h with small modules and checks what it adds, word by word (and with spirv-val when it is
installed): the capability, the extension below SPIR-V 1.4, one execution mode per entry point that has none, nothing
when there is nothing to add; and that vk_caps.c and vk_pipeline.c use it as described. No game and no game data.
"""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
EXT = list(struct.unpack("<6I", b"SPV_KHR_float_controls\0\0"))


def compiler():
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    own = ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe"   # the project's toolchain (Windows)
    return str(own) if os.name == "nt" and own.exists() else shutil.which("clang")


def op(code, *operands):
    return [(len(operands) + 1) << 16 | code, *operands]


def module(version=0x00010300, entries=(1,), modes=(), caps=(1,), ext=False):
    """Compute shaders that do nothing: entry points 1.., void = 10, its function type = 11, labels 20.."""
    body = []
    for c in caps:
        body += op(17, c)                                           # OpCapability
    if ext:
        body += op(10, *EXT)                                        # OpExtension "SPV_KHR_float_controls"
    body += op(14, 0, 1)                                            # OpMemoryModel Logical GLSL450
    for e in entries:
        body += op(15, 5, e, 0x306D | e << 8)                          # OpEntryPoint GLCompute %e "m<e>"
    for e in entries:
        body += op(16, e, 17, 1, 1, 1)                              # OpExecutionMode %e LocalSize 1 1 1
    for e, m in modes:
        body += op(16, e, m, 32)                                    # OpExecutionMode %e <denorm mode> 32
    body += op(19, 10) + op(33, 11, 10)                             # OpTypeVoid, OpTypeFunction
    for i, e in enumerate(entries):
        body += op(54, 10, e, 0, 11) + op(248, 20 + i) + op(253) + op(56)
    return [0x07230203, version, 0, 30, 0] + body


FIXTURE = r'''
#include <stdio.h>
#include "spirv_denorm.h"
int main(int argc, char **argv) {
    if (argc != 3) return 2;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 2;
    static uint32_t w[512];
    size_t n = fread(w, 4, 512, f);
    fclose(f);
    uint64_t out_n = 0;
    uint32_t *o = spirv_ftz32(w, n, &out_n);
    f = fopen(argv[2], "wb");
    if (!f) return 2;
    if (o) fwrite(o, 4, (size_t)out_n, f);
    fclose(f);
    free(o);
    return 0;
}
'''


class SpirvDenorm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = compiler()
        if not cc:
            raise unittest.SkipTest("no clang (set AOD_TEST_CC)")
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-spirv-denorm-")
        tmp = Path(cls.tmp.name)
        src, cls.exe = tmp / "ftz.c", tmp / ("ftz" + (".exe" if os.name == "nt" else ""))
        src.write_text(FIXTURE, encoding="utf-8")
        subprocess.run([cc, "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "runtime"), str(src), "-o",
                        str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def ftz(self, words, name):
        tmp = Path(self.tmp.name)
        src, out = tmp / f"{name}.spv", tmp / f"{name}-ftz.spv"
        src.write_bytes(struct.pack(f"<{len(words)}I", *words))
        subprocess.run([str(self.exe), str(src), str(out)], check=True)
        data = out.read_bytes()
        got = list(struct.unpack(f"<{len(data) // 4}I", data))
        val = shutil.which("spirv-val")
        if val and got:
            for path in (src, out):
                run = subprocess.run([val, "--target-env", "vulkan1.3", str(path)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, f"{path.name}: {run.stdout}{run.stderr}")
        return got

    def test_spirv_1_3_gets_the_capability_the_extension_and_the_mode(self):
        words = module()
        got = self.ftz(words, "v13")
        caps_end = 5 + 2                                            # one OpCapability Shader
        self.assertEqual(got[:caps_end], words[:caps_end])
        self.assertEqual(got[caps_end:caps_end + 2], op(17, 4465))  # OpCapability DenormFlushToZero
        self.assertEqual(got[caps_end + 2:caps_end + 9], op(10, *EXT))
        modes_end = words.index(op(16, 1, 17, 1, 1, 1)[0], 5) + 6   # after OpExecutionMode %1 LocalSize
        self.assertEqual(got[caps_end + 9:modes_end + 9], words[caps_end:modes_end])
        self.assertEqual(got[modes_end + 9:modes_end + 13], op(16, 1, 4460, 32))
        self.assertEqual(got[modes_end + 13:], words[modes_end:])
        self.assertEqual(len(got), len(words) + 13)

    def test_spirv_1_4_needs_no_extension_and_every_entry_gets_a_mode(self):
        words = module(version=0x00010400, entries=(1, 2))
        got = self.ftz(words, "v14")
        self.assertNotIn(op(10, *EXT)[1], got)
        self.assertEqual(got.count((4 << 16) | 16), 2)              # two DenormFlushToZero (LocalSize is six words)
        for e in (1, 2):
            at = [i for i in range(5, len(got)) if got[i:i + 4] == op(16, e, 4460, 32)]
            self.assertEqual(len(at), 1)
        self.assertEqual(len(got), len(words) + 2 + 8)

    def test_an_entry_with_its_own_mode_keeps_it_and_nothing_is_added_twice(self):
        words = module(entries=(1, 2), modes=((1, 4459),), caps=(1, 4464, 4465), ext=True)   # %1 asks to keep them
        got = self.ftz(words, "own")
        self.assertEqual(len(got), len(words) + 4)                  # only %2's mode: no capability, no extension
        self.assertEqual([got[i:i + 4] for i in range(5, len(got)) if got[i] == (4 << 16) | 16 and got[i + 2] in (4459, 4460)],
                         [op(16, 1, 4459, 32), op(16, 2, 4460, 32)])
        self.assertEqual(self.ftz(module(modes=((1, 4460),), caps=(1, 4465), ext=True), "done"), [])

    def test_not_spirv_or_no_entry_point_goes_as_it_is(self):
        bad = module()
        bad[0] = 0x12345678
        self.assertEqual(self.ftz(bad, "bad"), [])
        self.assertEqual(self.ftz(module(entries=()), "none"), [])

    def test_vk_caps_decides_it_and_vk_pipeline_applies_it_to_every_module(self):
        caps = (ROOT / "runtime/vk_caps.c").read_text(encoding="utf-8")
        self.assertIn("vk_caps.ftz32 = ftz_want && ftz_ok;", caps)
        self.assertIn("drv.driverID == VK_DRIVER_ID_INTEL_PROPRIETARY_WINDOWS", caps)   # auto: Intel's own driver
        self.assertIn('cfg_get("TOTK_FTZ")', caps)
        for word in ('"off"', '"false"', '"no"'):                     # the words cfg_bool reads as off
            self.assertIn(f'strcasecmp(fz, {word})', caps)
        self.assertIn('"FTZ"', (ROOT / "runtime/cfg.c").read_text(encoding="utf-8"))
        pipeline = (ROOT / "runtime/vk_pipeline.c").read_text(encoding="utf-8")
        start = pipeline.index("static VkShaderModule make_module_linked(")
        body = pipeline[start:pipeline.index("\n}\n", start)]
        self.assertIn("vk_caps.ftz32 ? spirv_ftz32(w, words, &ftz_n) : NULL", body)
        self.assertEqual(pipeline.count("vkCreateShaderModule("), 1)   # every module of the game is made there


if __name__ == "__main__":
    unittest.main()
