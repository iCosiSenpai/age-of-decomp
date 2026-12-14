"""The characters' lamps on an RX 9070 (GitHub #81): runtime/spirv_shared_uniform.h.

AMD's compiler for RDNA 3 and 4 loses a condition that rests on a word of a compute shader's shared memory
(llvm/llvm-project#215745), and the game's particle update let the lamps die in their first frame. For those drivers
vk_pipeline.c gives every such load an OpGroupNonUniformBroadcastFirst. This compiles the header with a small compute
module and checks the copy: which loads get one, who uses its result, that the rest is word for word the module, and
(with spirv-val installed) that both are valid. It also checks that compute modules go through it where vk_caps.c says
so, which is for LLPC alone. No game, no game data and no Radeon: what AMD's compiler makes of it was looked at by hand
with amdllpc (the header says what was seen).
"""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LOAD, STORE, CHAIN, BROADCAST, CONSTANT, CAPABILITY = 61, 62, 65, 338, 43, 17


def compiler():
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    own = ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe"   # the project's toolchain (Windows)
    return str(own) if os.name == "nt" and own.exists() else shutil.which("clang")


def op(code, *operands):
    return [(len(operands) + 1) << 16 | code, *operands]


def text(s):
    data = s.encode() + b"\0" * (4 - len(s) % 4)
    return struct.unpack(f"<{len(data) // 4}I", data)


# ids of the module below
MAIN, VOID, FN, UINT, LABEL, GLSL, N152, ARRAY, PSHARED, SHARED, PWORD, C0, C3, C151, MIN, AT3, AT_MIN, AT_DYN = range(1, 19)
V3, VMIN, VDYN, SUM, SUM2, FLOAT, PFLOAT, SFLOAT, VFLOAT = range(19, 28)
BOUND = 28


def module(ballot=False, version=0x00010300):
    """uint shared[152]: a = shared[3]; b = shared[min(3, 151)]; c = shared[a]; shared[0] = a + b + c; and a float of it."""
    body = op(CAPABILITY, 1) + (op(CAPABILITY, 64) if ballot else [])
    body += op(11, GLSL, *text("GLSL.std.450")) + op(14, 0, 1) + op(15, 5, MAIN, *text("main")) + op(16, MAIN, 17, 1, 1, 1)
    body += op(19, VOID) + op(33, FN, VOID) + op(21, UINT, 32, 0) + op(22, FLOAT, 32)
    body += op(CONSTANT, UINT, N152, 152) + op(28, ARRAY, UINT, N152) + op(32, PSHARED, 4, ARRAY) + op(32, PWORD, 4, UINT)
    body += op(32, PFLOAT, 4, FLOAT)
    body += op(CONSTANT, UINT, C0, 0) + op(CONSTANT, UINT, C3, 3) + op(CONSTANT, UINT, C151, 151)
    body += op(59, PSHARED, SHARED, 4) + op(59, PFLOAT, SFLOAT, 4)
    body += op(54, VOID, MAIN, 0, FN) + op(248, LABEL)
    body += op(CHAIN, PWORD, AT3, SHARED, C3) + op(LOAD, UINT, V3, AT3)
    body += op(12, UINT, MIN, GLSL, 38, C3, C151) + op(CHAIN, PWORD, AT_MIN, SHARED, MIN) + op(LOAD, UINT, VMIN, AT_MIN)
    body += op(CHAIN, PWORD, AT_DYN, SHARED, V3) + op(LOAD, UINT, VDYN, AT_DYN)
    body += op(LOAD, FLOAT, VFLOAT, SFLOAT)
    body += op(128, UINT, SUM, V3, VMIN) + op(128, UINT, SUM2, SUM, VDYN) + op(STORE, AT3, SUM2)
    body += op(253) + op(56)
    return [0x07230203, version, 0, BOUND, 0] + body


def instructions(words):
    at, out = 5, []
    while at < len(words):
        n = words[at] >> 16
        out.append((words[at] & 0xFFFF, words[at + 1:at + n]))
        at += n
    return out


FIXTURE = r'''
#include <stdio.h>
#include "spirv_shared_uniform.h"
int main(int argc, char **argv) {
    if (argc != 3) return 2;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 2;
    static uint32_t w[1024];
    size_t n = fread(w, 4, 1024, f);
    fclose(f);
    uint64_t out_n = 0;
    uint32_t *o = spirv_shared_uniform(w, n, &out_n);
    f = fopen(argv[2], "wb");
    if (!f) return 2;
    if (o) fwrite(o, 4, (size_t)out_n, f);
    fclose(f);
    free(o);
    return 0;
}
'''


class SpirvSharedUniform(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = compiler()
        if not cc:
            raise unittest.SkipTest("no clang (set AOD_TEST_CC)")
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-spirv-shared-")
        tmp = Path(cls.tmp.name)
        src, cls.exe = tmp / "shared.c", tmp / ("shared" + (".exe" if os.name == "nt" else ""))
        src.write_text(FIXTURE, encoding="utf-8")
        subprocess.run([cc, "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "runtime"), str(src), "-o",
                        str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def rewritten(self, words, name, valid=True):
        tmp = Path(self.tmp.name)
        src, out = tmp / f"{name}.spv", tmp / f"{name}-out.spv"
        src.write_bytes(struct.pack(f"<{len(words)}I", *words))
        subprocess.run([str(self.exe), str(src), str(out)], check=True)
        data = out.read_bytes()
        val = shutil.which("spirv-val")
        for path in (src, out) if val and data and valid else ():
            run = subprocess.run([val, "--target-env", "vulkan1.3", str(path)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, f"{path.name}: {run.stdout}{run.stderr}")
        return list(struct.unpack(f"<{len(data) // 4}I", data))

    def test_loads_of_a_fixed_word_get_a_broadcast(self):
        for ballot in (False, True):
            with self.subTest(ballot=ballot):
                words = module(ballot)
                got = self.rewritten(words, f"shared-{ballot}")
                ins = instructions(got)
                scope = [a for o, a in ins if o == CONSTANT and a[1] == BOUND]
                self.assertEqual(scope, [[UINT, BOUND, 3]])                          # the Subgroup scope
                self.assertEqual([a for o, a in ins if o == CAPABILITY], [[1], [64]])   # Shader, Ballot: once
                casts = {a[1]: a for o, a in ins if o == BROADCAST}
                self.assertEqual(set(casts), {V3, VMIN})                             # not the word at a[...], not the float
                loads = {a[1]: a for o, a in ins if o == LOAD}
                for value, pointer in ((V3, AT3), (VMIN, AT_MIN)):
                    _, _, where, raw = casts[value]
                    self.assertEqual(where, BOUND)
                    self.assertEqual(loads[raw], [UINT, raw, pointer])               # its operand is the load, renamed
                    self.assertGreater(raw, BOUND)
                self.assertEqual(loads[VDYN], [UINT, VDYN, AT_DYN])
                self.assertEqual(got[3], BOUND + 3)                                  # the id bound: the scope, two loads
                # without what was added it is the module word for word
                back = [(o, a) for o, a in ins if o != BROADCAST and not (o == CONSTANT and a[1] == BOUND)
                        and (ballot or (o, a) != (CAPABILITY, [64]))]
                back = [(o, [a[0], {casts[V3][3]: V3, casts[VMIN][3]: VMIN}.get(a[1], a[1]), *a[2:]] if o == LOAD else a)
                        for o, a in back]
                self.assertEqual(back, instructions(words))

    def test_other_modules_go_as_they_are(self):
        bad = module()
        bad[0] = 0x12345678
        self.assertEqual(self.rewritten(bad, "not-spirv"), [])
        self.assertEqual(self.rewritten(module(version=0x00010000), "spirv-1.0"), [])   # no group operations there
        none = [w for w in module()]
        at = none.index(5 << 16 | CHAIN)
        none[at + 4] = V3   # the first word's index no longer a constant; the second one's goes the same way
        cut = none.index(7 << 16 | 12)
        none[cut + 4] = 37   # GLSL.std.450 FMin: not the bound the translator puts on an index
        self.assertEqual(self.rewritten(none, "dynamic"), [])
        # a word by a constant index of what another chain points to: the lanes may each have a row of their own
        rows = module()
        at = rows.index(5 << 16 | CHAIN)
        rows[at + 3] = AT_DYN
        at = rows.index(5 << 16 | CHAIN, at + 5)
        rows[at + 3] = AT_DYN
        self.assertEqual(self.rewritten(rows, "nested", valid=False), [])
        short = module()[:-1]
        short[-1] = 9 << 16 | 253   # an instruction longer than the module
        self.assertEqual(self.rewritten(short, "cut-off"), [])

    def test_the_runtime_uses_it_for_llpc_alone(self):
        pipeline = (ROOT / "runtime/vk_pipeline.c").read_text(encoding="utf-8")
        start = pipeline.index("static VkPipeline compute_build(")
        body = pipeline[start:pipeline.index("\n}\n", start)]
        self.assertIn("vk_caps.shared_uniform ? spirv_shared_uniform(code, words, &un) : NULL", body)
        self.assertEqual(pipeline.count("vkCreateComputePipelines("), 1)   # every compute pipeline is made there
        caps = (ROOT / "runtime/vk_caps.c").read_text(encoding="utf-8")
        self.assertIn('env_u32("TOTK_VK_SHARED_UNIFORM", vk_caps.llpc)', caps)
        self.assertIn('strstr(drv.driverInfo, "LLPC")', caps)
        self.assertIn('"VK_SHARED_UNIFORM"', (ROOT / "runtime/cfg.c").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
