"""Cold pipeline builds for a developer PC (TOTK_PIPELINE_COLD, GitHub #83 and #85).

On a player's first start after an update every shader is new to the graphics driver, and some of the game's compute
shaders then take it seconds; a developer PC has them in its driver's disk cache. With TOTK_PIPELINE_COLD=1 every
module vk_pipeline.c gives the driver carries one more constant, unused, of a value new to the process
(runtime/spirv_cold.h), so no cache has seen it. This compiles spirv_cold.h with a small compute module, checks the
copy word by word (and with spirv-val when it is installed), and checks that vk_pipeline.c applies it to every module
and leaves pipeline-cache.bin alone then. No game and no game data.
"""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
VALUE = 0x5A17C01D


def compiler():
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    own = ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe"   # the project's toolchain (Windows)
    return str(own) if os.name == "nt" and own.exists() else shutil.which("clang")


def op(code, *operands):
    return [(len(operands) + 1) << 16 | code, *operands]


def module(with_int=True):
    """A compute shader that does nothing: main = 1, void = 2, its function type = 3, uint = 4, the label = 5."""
    body = (op(17, 1)                                    # OpCapability Shader
            + op(14, 0, 1)                               # OpMemoryModel Logical GLSL450
            + op(15, 5, 1, 0x6E69616D, 0)                # OpEntryPoint GLCompute %1 "main"
            + op(16, 1, 17, 1, 1, 1)                     # OpExecutionMode %1 LocalSize 1 1 1
            + op(19, 2)                                  # OpTypeVoid %2
            + op(33, 3, 2))                              # OpTypeFunction %3 %2
    if with_int:
        body += op(21, 4, 32, 0)                         # OpTypeInt %4 32 0
    body += op(54, 2, 1, 0, 3) + op(248, 5) + op(253) + op(56)   # OpFunction, OpLabel, OpReturn, OpFunctionEnd
    return [0x07230203, 0x00010000, 0, 6, 0] + body


FIXTURE = r'''
#include <stdio.h>
#include "spirv_cold.h"
int main(int argc, char **argv) {
    if (argc != 3) return 2;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 2;
    static uint32_t w[256];
    size_t n = fread(w, 4, 256, f);
    fclose(f);
    uint64_t out_n = 0;
    uint32_t *o = spirv_cold(w, n, 0x5A17C01Du, &out_n);
    f = fopen(argv[2], "wb");
    if (!f) return 2;
    if (o) fwrite(o, 4, (size_t)out_n, f);
    fclose(f);
    free(o);
    return 0;
}
'''


class SpirvCold(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = compiler()
        if not cc:
            raise unittest.SkipTest("no clang (set AOD_TEST_CC)")
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-spirv-cold-")
        tmp = Path(cls.tmp.name)
        src, cls.exe = tmp / "cold.c", tmp / ("cold" + (".exe" if os.name == "nt" else ""))
        src.write_text(FIXTURE, encoding="utf-8")
        subprocess.run([cc, "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "runtime"), str(src), "-o",
                        str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def cold(self, words, name):
        tmp = Path(self.tmp.name)
        src, out = tmp / f"{name}.spv", tmp / f"{name}-cold.spv"
        src.write_bytes(struct.pack(f"<{len(words)}I", *words))
        subprocess.run([str(self.exe), str(src), str(out)], check=True)
        data = out.read_bytes()
        return src, out, list(struct.unpack(f"<{len(data) // 4}I", data))

    def test_a_constant_follows_the_32_bit_int_type(self):
        words = module()
        src, out, got = self.cold(words, "compute")
        at = words.index((4 << 16) | 21) + 4                     # right after OpTypeInt %4 32 0
        self.assertEqual(got[:3], words[:3])
        self.assertEqual(got[3], words[3] + 1)                   # the id bound
        self.assertEqual(got[4:at], words[4:at])
        self.assertEqual(got[at:at + 4], [(4 << 16) | 43, 4, words[3], VALUE])   # OpConstant %uint %6 VALUE
        self.assertEqual(got[at + 4:], words[at:])
        val = shutil.which("spirv-val")
        if val:
            for path in (src, out):
                run = subprocess.run([val, str(path)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, f"{path.name}: {run.stdout}{run.stderr}")

    def test_without_an_int_type_or_spirv_the_module_goes_as_it_is(self):
        self.assertEqual(self.cold(module(with_int=False), "no-int")[2], [])
        bad = module()
        bad[0] = 0x12345678
        self.assertEqual(self.cold(bad, "not-spirv")[2], [])

    def test_vk_pipeline_applies_it_to_every_module_and_leaves_the_cache_file(self):
        pipeline = (ROOT / "runtime/vk_pipeline.c").read_text(encoding="utf-8")
        start = pipeline.index("static VkShaderModule make_module_linked(")
        body = pipeline[start:pipeline.index("\n}\n", start)]
        self.assertIn("spirv_cold(w, words, P.cold, &cold_n)", body)
        self.assertEqual(pipeline.count("vkCreateShaderModule("), 1)   # every module is made there
        start = pipeline.index("static void cache_path_init(void) {")
        self.assertIn("if (P.cold) {", pipeline[start:start + 200])
        self.assertIn('cfg_get("TOTK_PIPELINE_COLD")', pipeline)
        self.assertIn('"PIPELINE_COLD"', (ROOT / "runtime/cfg.c").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
