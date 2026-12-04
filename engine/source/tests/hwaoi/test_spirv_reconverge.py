"""GitHub #64's test switches: maximal reconvergence for chosen compute stages (CS_TEST, CS_TEST_MODE=reconverge).

cs e697777647454fab stops the GPU on NVIDIA's 591 drivers and runs on 621. To learn what the old driver does with it, a
player's run can build that stage's pipeline again without the driver's optimiser (noopt), with the execution mode
MaximallyReconvergesKHR (reconverge, runtime/spirv_reconverge.h) or leave its dispatches out (skip). This compiles
spirv_reconverge.h with a small compute module, checks the copy word by word (and with spirv-val when it is installed),
and checks the runtime's wiring: the device extension only for that mode, the switches read in compute_ready, the
pipeline flag and the known keys. No game and no game data.
"""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
EXT = b"SPV_KHR_maximal_reconvergence\0\0\0"   # 29 characters, the terminator, padding to 8 words


def compiler():
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    own = ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe"   # the project's toolchain (Windows)
    return str(own) if os.name == "nt" and own.exists() else shutil.which("clang")


def op(code, *operands):
    return [(len(operands) + 1) << 16 | code, *operands]


def module(mode=False, entry=True):
    """A compute shader that does nothing: main = 1, void = 2, its function type = 3, the label = 5."""
    body = op(17, 1) + op(17, 61)                        # OpCapability Shader, GroupNonUniform
    body += op(14, 0, 1)                                 # OpMemoryModel Logical GLSL450
    if entry:
        body += op(15, 5, 1, 0x6E69616D, 0)              # OpEntryPoint GLCompute %1 "main"
        body += op(16, 1, 17, 64, 1, 1)                  # OpExecutionMode %1 LocalSize 64 1 1
    if mode:
        body += op(16, 1, 6023)                          # OpExecutionMode %1 MaximallyReconvergesKHR
    body += op(5, 1, 0x6E69616D, 0)                      # OpName %1 "main"
    body += op(19, 2) + op(33, 3, 2)                     # OpTypeVoid %2, OpTypeFunction %3 %2
    body += op(54, 2, 1, 0, 3) + op(248, 5) + op(253) + op(56)   # OpFunction, OpLabel, OpReturn, OpFunctionEnd
    return [0x07230203, 0x00010300, 0, 6, 0] + body


FIXTURE = r'''
#include <stdio.h>
#include "spirv_reconverge.h"
int main(int argc, char **argv) {
    if (argc != 3) return 2;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 2;
    static uint32_t w[256];
    size_t n = fread(w, 4, 256, f);
    fclose(f);
    uint64_t out_n = 0;
    uint32_t *o = spirv_reconverge(w, n, &out_n);
    f = fopen(argv[2], "wb");
    if (!f) return 2;
    if (o) fwrite(o, 4, (size_t)out_n, f);
    fclose(f);
    free(o);
    return 0;
}
'''


class SpirvReconverge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = compiler()
        if not cc:
            raise unittest.SkipTest("no clang (set AOD_TEST_CC)")
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-spirv-reconverge-")
        tmp = Path(cls.tmp.name)
        src, cls.exe = tmp / "rec.c", tmp / ("rec" + (".exe" if os.name == "nt" else ""))
        src.write_text(FIXTURE, encoding="utf-8")
        subprocess.run([cc, "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "runtime"), str(src), "-o",
                        str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def rec(self, words, name):
        tmp = Path(self.tmp.name)
        src, out = tmp / f"{name}.spv", tmp / f"{name}-rec.spv"
        src.write_bytes(struct.pack(f"<{len(words)}I", *words))
        subprocess.run([str(self.exe), str(src), str(out)], check=True)
        data = out.read_bytes()
        return src, out, list(struct.unpack(f"<{len(data) // 4}I", data))

    def test_extension_after_the_capabilities_and_mode_after_the_execution_modes(self):
        words = module()
        src, out, got = self.rec(words, "compute")
        ext = [(9 << 16) | 10, *struct.unpack("<8I", EXT)]
        caps = 5 + 4                                             # the two OpCapability
        modes = words.index((6 << 16) | 16) + 6                   # right after OpExecutionMode LocalSize
        self.assertEqual(got[:caps], words[:caps])
        self.assertEqual(got[caps:caps + 9], ext)
        self.assertEqual(got[caps + 9:modes + 9], words[caps:modes])
        self.assertEqual(got[modes + 9:modes + 12], [(3 << 16) | 16, 1, 6023])
        self.assertEqual(got[modes + 12:], words[modes:])
        self.assertEqual(len(got), len(words) + 12)
        val = shutil.which("spirv-val")
        if val:
            for path in (src, out):
                run = subprocess.run([val, "--target-env", "vulkan1.3", str(path)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, f"{path.name}: {run.stdout}{run.stderr}")

    def test_a_module_with_the_mode_without_an_entry_point_or_not_spirv_goes_as_it_is(self):
        self.assertEqual(self.rec(module(mode=True), "has-mode")[2], [])
        self.assertEqual(self.rec(module(entry=False), "no-entry")[2], [])
        bad = module()
        bad[0] = 0x12345678
        self.assertEqual(self.rec(bad, "not-spirv")[2], [])

    def test_the_runtime_uses_it_only_for_the_chosen_stages(self):
        rt = ROOT / "runtime"
        device = (rt / "vk_device.c").read_text(encoding="utf-8")
        start = device.index('const char *cs_test = cfg_get("TOTK_CS_TEST")')
        self.assertIn('strstr(cs_mode, "reconverge")', device[start:start + 300])
        self.assertIn("VK_KHR_SHADER_MAXIMAL_RECONVERGENCE_EXTENSION_NAME", device[start:start + 400])
        pipeline = (rt / "vk_pipeline.c").read_text(encoding="utf-8")
        start = pipeline.index("static VkPipeline compute_build(")
        body = pipeline[start:pipeline.index("\n}\n", start)]
        self.assertIn("vk_ctx()->has_maximal_reconvergence ? spirv_reconverge(code, words, &rn)", body)
        self.assertIn("ci.flags |= VK_PIPELINE_CREATE_DISABLE_OPTIMIZATION_BIT", body)
        self.assertIn("return compute_build(cs, l, 0);", pipeline)   # every other build: no switch
        draw = (rt / "vk_exec_draw.c").read_text(encoding="utf-8")
        start = draw.index("static VkPipeline compute_ready(")
        body = draw[start:draw.index("\n}\n", start)]
        self.assertIn("unsigned test = cs_test(ex);", body)
        self.assertIn("vk_pipeline_compute_test(*cs, test, info)", body)
        self.assertIn('cfg_get("TOTK_CS_TEST")', draw)
        cfg = (rt / "cfg.c").read_text(encoding="utf-8")
        for key in ('"CS_TEST"', '"CS_TEST_MODE"'):
            self.assertIn(key, cfg)


if __name__ == "__main__":
    unittest.main()
