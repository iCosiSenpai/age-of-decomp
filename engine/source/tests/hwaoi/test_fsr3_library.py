"""The FSR 3.1 library the game has on Linux (engine/fsr3, AMD's MIT sources): made by `python tools/engine.py fsr3`, a DLL on
Windows. Its sources are checked everywhere, the library where it was built.

- The five entry points runtime/vk_ffx.c takes from it, and the version it names.
- Bindings: every kind of register has its own range, and the samplers' is where AMD's Vulkan backend looks for them.
- Memory: never the uncached types Mesa lists last for AMD cards, and some memory where every type is visible to the
  processor (Mesa's driver for Intel graphics, lavapipe): AMD's own search failed at both.
- A picture on a local Vulkan device through the game's own code (test_fsr_reactive_gpu.py's scene): near the true one, and
  without a word from the validation layer, which would name a descriptor, layout or format that does not fit.
- On Windows the picture is the one of AMD's own library, to a step of 255."""
import ctypes
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402
import test_fsr_reactive_gpu as scene  # noqa: E402

FSR3 = aod_toolchain.REPO / "engine/fsr3"
LIB = aod_toolchain.FSR3
ENTRIES = "ffxCreateContext", "ffxDestroyContext", "ffxConfigure", "ffxQuery", "ffxDispatch"
sys.path.insert(0, str(FSR3))
import shaders  # noqa: E402

LOCAL, VISIBLE, COHERENT, CACHED, LAZY, PROTECTED, AMD = 1, 2, 4, 8, 16, 32, 0x40 | 0x80
# propertyFlags as the drivers list them -> (the type for device memory, the one for memory the processor writes)
MEMORY = {
    "Mesa, AMD": ([LOCAL, LOCAL, VISIBLE | COHERENT, VISIBLE | COHERENT, LOCAL | VISIBLE | COHERENT, LOCAL | VISIBLE | COHERENT,
                   VISIBLE | COHERENT | CACHED, VISIBLE | COHERENT | CACHED, LOCAL | AMD, VISIBLE | COHERENT | AMD,
                   LOCAL | VISIBLE | COHERENT | AMD, VISIBLE | COHERENT | CACHED | AMD], 0, 2),
    "Mesa, Intel graphics": ([LOCAL | VISIBLE | COHERENT, LOCAL | VISIBLE | COHERENT | CACHED], 0, 0),
    "lavapipe": ([LOCAL | VISIBLE | COHERENT | CACHED], 0, 0),
    "NVIDIA": ([0, LOCAL, VISIBLE | COHERENT, VISIBLE | COHERENT | CACHED, LOCAL | VISIBLE | COHERENT], 1, 2),
    "protected and lazy last": ([VISIBLE, VISIBLE | COHERENT, LOCAL, LOCAL | PROTECTED, LOCAL | LAZY], 2, 1),
}


class SourceTests(unittest.TestCase):
    def test_the_samplers_are_where_the_backend_looks(self):
        backend = (FSR3 / "sdk/backend/vk/ffx_vk.cpp").read_text(encoding="utf-8")
        self.assertEqual(int(re.search(r"SAMPLER_BINDING_SHIFT\s*=?\s*(\d+)", backend)[1]), shaders.SHIFT["s"])
        registers = "".join(f.read_text(encoding="utf-8") for f in (FSR3 / "sdk/upscalers/fsr3/internal/shaders").glob("*.hlsl"))
        most = max(map(int, re.findall(r"#define FSR3UPSCALER_BIND_\w+\s+(\d+)", registers)))
        self.assertGreater(most, 5)
        starts = sorted(shaders.SHIFT.values())
        self.assertGreater(min(b - a for a, b in zip(starts, starts[1:])), most)

    def test_every_file_of_amds_says_mit(self):
        for f in (FSR3 / "sdk").rglob("*"):
            if f.is_file():
                head = f.read_text(encoding="utf-8")[:1500]
                self.assertIn("Permission is hereby granted, free of charge", head, f)
                self.assertRegex(head, r"Copyright \(C\) 20\d\d Advanced Micro Devices", f)

    @unittest.skipUnless(aod_toolchain.gpu_fixtures(), "compiler and Vulkan headers required")
    def test_the_memory_it_takes(self):
        text = (FSR3 / "sdk/backend/vk/ffx_vk.cpp").read_text(encoding="utf-8")
        a = text.index("uint32_t findMemoryTypeIndex(")
        cases = "".join("{%d,{%s},%d,%d}," % (len(t), ",".join(map(str, t)), device, seen) for t, device, seen in MEMORY.values())
        source = """#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>
#include <stdint.h>
#include <stdio.h>
#define FFX_ASSERT(x)
struct Case { uint32_t n; VkMemoryPropertyFlags f[16]; uint32_t device, seen; };
static const Case cases[] = {%s};
static const Case* now;
static void vkGetPhysicalDeviceMemoryProperties(VkPhysicalDevice, VkPhysicalDeviceMemoryProperties* p)
{ *p = {}; p->memoryTypeCount = now->n; for (uint32_t i = 0; i < now->n; i++) p->memoryTypes[i].propertyFlags = now->f[i]; }
%s
int main() {
    int bad = 0;
    for (const Case& c : cases) {
        now = &c;
        VkMemoryRequirements all = {1, 1, ~0u};
        VkMemoryPropertyFlags got = 0;
        uint32_t d = findMemoryTypeIndex((VkPhysicalDevice)1, all, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, got);
        if (d != c.device || got != c.f[d]) bad++, printf("case %%d: device memory from type %%d\\n", (int)(&c - cases), (int)d);
        uint32_t s = findMemoryTypeIndex((VkPhysicalDevice)1, all, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT, got);
        if (s != c.seen || got != c.f[s]) bad++, printf("case %%d: visible memory from type %%d\\n", (int)(&c - cases), (int)s);
    }
    VkMemoryRequirements none = {1, 1, 0};
    VkMemoryPropertyFlags got = 0;
    return bad || findMemoryTypeIndex((VkPhysicalDevice)1, none, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, got) != UINT32_MAX;
}
""" % (cases, text[a:text.index("\n}\n", a) + 3])
        with tempfile.TemporaryDirectory(prefix="aod-fsr3-") as tmp:
            (Path(tmp) / "memory.cpp").write_text(source, encoding="utf-8")
            exe = Path(tmp) / ("memory" + aod_toolchain.EXE)
            p = subprocess.run([str(aod_toolchain.GPU_CXX), "-std=c++20", "-w", "-I", str(aod_toolchain.GPU_DEPS / "include"), "memory.cpp",
                                *(["-static"] if os.name == "nt" else []), "-o", str(exe)], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr[:2000])
            p = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + str(list(MEMORY)))


@unittest.skipUnless(LIB.is_file(), "the FSR 3.1 library is not built here (python tools/engine.py fsr3)")
class LibraryTests(unittest.TestCase):
    def test_the_entry_points_and_the_version(self):
        class Header(ctypes.Structure):
            pass
        Header._fields_ = [("type", ctypes.c_uint64), ("next", ctypes.POINTER(Header))]

        class Versions(ctypes.Structure):   # ffxQueryDescGetVersions
            _fields_ = [("header", Header), ("create", ctypes.c_uint64), ("device", ctypes.c_void_p), ("count", ctypes.POINTER(ctypes.c_uint64)),
                        ("ids", ctypes.POINTER(ctypes.c_uint64)), ("names", ctypes.POINTER(ctypes.c_char_p))]
        try:
            lib = ctypes.CDLL(str(LIB))
        except OSError as e:
            if aod_toolchain.REQUIRE_VULKAN:
                raise
            self.skipTest(f"no Vulkan loader here ({e})")
        for name in ENTRIES:
            self.assertTrue(hasattr(lib, name), name)
        count, ids, names = ctypes.c_uint64(4), (ctypes.c_uint64 * 4)(), (ctypes.c_char_p * 4)()
        q = Versions(Header(4), 0x10000, None, ctypes.pointer(count), ids, names)
        self.assertEqual(lib.ffxQuery(None, ctypes.byref(q)), 0)
        self.assertEqual((count.value, names[0]), (1, b"3.1.6"))
        self.assertNotEqual(lib.ffxCreateContext(None, None, None), 0)
        self.assertNotEqual(lib.ffxDispatch(None, None), 0)


@unittest.skipUnless(LIB.is_file() and aod_toolchain.gpu_fixtures(), "the FSR 3.1 library or a Vulkan compiler is not here")
class PictureTests(unittest.TestCase):
    setUpClass = classmethod(scene.FsrMovingThingsTests.setUpClass.__func__)
    tearDownClass = classmethod(scene.FsrMovingThingsTests.tearDownClass.__func__)

    def run_scene(self, own=True, **more):
        env = {k: v for k, v in aod_toolchain.vulkan_env().items() if k != "HWAOI_FSR_LIB"} | more
        if own:
            env["HWAOI_FSR_LIB"] = str(LIB)
        return subprocess.run([str(self.folder / ("fixture" + aod_toolchain.EXE)), "14", "1"], cwd=self.folder, env=env, capture_output=True,
                              text=True, timeout=120)

    def test_the_picture_and_what_vulkan_says_of_it(self):
        p = self.run_scene(VK_INSTANCE_LAYERS="VK_LAYER_KHRONOS_validation")
        if p.returncode and "vkCreateInstance" in p.stdout + p.stderr:
            self.assertFalse(aod_toolchain.REQUIRE_VULKAN, "no validation layer: " + p.stderr[-300:])
            p = self.run_scene()   # a PC without the layer: the picture alone
            aod_toolchain.skip_without_vulkan(self, p)
        said = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, said[:3000])
        self.assertIn("with 3.1.6", said)
        self.assertNotRegex(said, "VUID-|SYNC-|Validation (Error|Warning)", said[:3000])
        errors = {k: float(v) for k, v in re.findall(r"^(\w+) error (\S+)", said, re.M)}
        for kind, most in (("ground", 5.5), ("grass", 11), ("figures", 19), ("name", 34)):   # of 255 steps, on lavapipe 4.3, 9.1, 15.6, 28.8
            self.assertLess(errors[kind], most, errors)

    @unittest.skipUnless(os.name == "nt" and scene.FSR, "AMD's own library is not here (HWAOI_TEST_FSR)")
    def test_the_picture_is_that_of_amds_library(self):
        pictures = []
        for own in (True, False):
            p = self.run_scene(own, AOD_PICTURE=str(self.folder / "picture"))
            aod_toolchain.skip_without_vulkan(self, p)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            data = (self.folder / "picture").read_bytes()
            pictures.append(struct.unpack(f"<{len(data) // 2}e", data))
        ours, theirs = pictures
        far = sum(abs(a - b) > 1 / 255 for a, b in zip(ours, theirs))
        self.assertEqual((far, len(ours)), (0, len(theirs)))


if __name__ == "__main__":
    unittest.main()
