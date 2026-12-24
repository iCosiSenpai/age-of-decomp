"""The log's first lines name the system, the processor, the memory and the implicit Vulkan layers (sysinfo.c sysinfo_log).

The shader translator did not start on a Windows 10 without its later updates, and overlays put a Vulkan layer between
the game and the driver, but no player's log said which update level or which layers a PC had (audit of 2026-12-23). This
runs the production code on this PC and, for the layers, with a loader of its own. Nothing personal may be in the lines:
no path, no user or computer name, no serial number.
"""
from pathlib import Path
import getpass
import os
import platform
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
DEPS = aod_toolchain.GPU_DEPS / "include"

FIXTURE = r'''
#define vkEnumerateInstanceLayerProperties fixture_layers
#include "sysinfo.c"
static const char *const *found;
static uint32_t n_found;
VkResult fixture_layers(uint32_t *n, VkLayerProperties *l) {
    if (!l) return *n = n_found, VK_SUCCESS;
    for (uint32_t i = 0; i < *n; i++) snprintf(l[i].layerName, sizeof l[i].layerName, "%s", found[i]);
    return VK_SUCCESS;
}
void rt_log(const char *f, ...) { va_list a; va_start(a, f), vprintf(f, a), va_end(a), putchar('\n'); }
VkCtx *vk_ctx(void) { return NULL; }
void vkGetPhysicalDeviceProperties2(VkPhysicalDevice p, VkPhysicalDeviceProperties2 *o) { (void)p, (void)o; }
const char rt_port_version[] = "0";
const char *rt_log_path(void) { return NULL; }
int cfg_env_name(const char *n, char *o, size_t c) { (void)n, (void)o, (void)c; return 0; }
void cfg_each_active(void (*cb)(const char *, const char *, int, void *), void *ctx) { (void)cb, (void)ctx; }
int main(void) {
    static const char *const some[] = {"VK_LAYER_NV_optimus", "VK_LAYER_KHRONOS_validation", "VK_LAYER_VALVE_steam_overlay",
                                       "VK_LAYER_LUNARG_api_dump", "VK_LAYER_OBS_HOOK"};
    found = some, n_found = 5, sysinfo_log();
    found = some + 1, n_found = 1, sysinfo_log();
    n_found = 0, sysinfo_log();
    static char many[60][200];
    static const char *all[60];
    for (int i = 0; i < 60; i++) memset(many[i], 'A' + i % 26, 199), all[i] = many[i];
    found = all, n_found = 60, sysinfo_log();              // more than the line holds
    return 0;
}
'''


@unittest.skipUnless(CC.is_file() and (DEPS / "vulkan/vulkan.h").is_file(), "C compiler and Vulkan headers required")
class SysinfoLog(unittest.TestCase):
    def test_the_lines(self):
        with tempfile.TemporaryDirectory(prefix="aod-sysinfo-", ignore_cleanup_errors=True) as tmp:
            tmp = Path(tmp)
            (tmp / "fixture.c").write_text(FIXTURE, encoding="utf-8")
            exe, runtime = tmp / ("fixture" + aod_toolchain.EXE), ROOT / "runtime"
            built = subprocess.run([str(CC), "-std=gnu11", "-O1", "-ffunction-sections", "-fdata-sections",
                                    *aod_toolchain.platform_include(tmp / "include"), "-I", str(runtime), "-I", str(DEPS),
                                    "-I", str(DEPS / "vma"), str(tmp / "fixture.c"),
                                    str(runtime / "platform" / aod_toolchain.PLATFORM_C), str(runtime / "platform/common.c"),
                                    "-Wl,--gc-sections", *aod_toolchain.PLATFORM_LIBS, "-o", str(exe)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr[-4000:])
            run = subprocess.run([str(exe)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        lines = run.stdout.splitlines()
        self.assertEqual(len(lines), 8, run.stdout)
        system = re.fullmatch(r"system: (.+); (.+), (\d+) logical processors; ([\d.]+) GB of memory, ([\d.]+) GB in use", lines[0])
        self.assertIsNotNone(system, lines[0])
        if os.name == "nt":                                # with its update level: 10.0.19045.<update>
            self.assertRegex(system[1], r"^Windows 10\.0\.\d+\.\d+$")
        else:
            self.assertIn(platform.release(), system[1])
        self.assertGreaterEqual(int(system[3]), 1)
        self.assertGreater(float(system[4]), 0.5)
        layers = "system: Vulkan layers of other programs, between the game and the driver: "
        self.assertEqual(lines[1], layers + "VK_LAYER_NV_optimus, VK_LAYER_VALVE_steam_overlay, VK_LAYER_OBS_HOOK")
        self.assertEqual([lines[3], lines[5]], [layers + "none"] * 2)
        self.assertLess(len(lines[7]), len(layers) + 1200)
        self.assertRegex(lines[7][len(layers):], r"^A{199}, B{199}(, C{199})?")
        said = "\n".join(lines[:7]).lower()
        for private in (getpass.getuser(), platform.node(), str(Path.home())):
            if len(private) > 3:
                self.assertNotIn(private.lower(), said)
        self.assertNotRegex(said, r"[a-z]:\\|/home/|/users/")

    def test_the_game_writes_them_first(self):
        boot = (ROOT / "runtime/boot.c").read_text(encoding="utf-8")
        self.assertRegex(boot, r"void rt_boot\(void\) \{\n    sysinfo_log\(\);\n")


if __name__ == "__main__":
    unittest.main()
