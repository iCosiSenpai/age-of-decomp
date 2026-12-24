"""What Streamline is told for DLSS (runtime/vk_dlss.c and aod_dlss.cpp, whole, against a fake Streamline): one player's
picture goes to one viewport, and so do the first of two players' scenes; the second's go to another, which is what keeps
DLSS a history for each (NVIDIA's DLSS Programming Guide, section 3.17), and is let go when asked. No GPU, no DLSS: how it
looks is seen in the game."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PICTURE = r'''  // what vk_temporal.c hands over, through vk_dlss.c
#include "vk_dlss.c"
const char *cfg_value(const char *k) { (void)k; return ""; }
VkCtx *vk_ctx(void) { return NULL; }
uint64_t plat_now_ns(void) { return 1; }
int plat_exe_path(char *out, size_t cap) { (void)out, (void)cap; return 0; }
int plat_file_exists(const char *path) { (void)path; return 0; }
static VkDlssImage image(uintptr_t h, VkFormat f, uint32_t w, uint32_t hh) {
    return (VkDlssImage){(VkImage)h, (VkImageView)(h + 100), f, w, hh, 0};
}
static void camera(double vp[16], double x, double fov, double aspect) {   // it looks along z, reversed depth
    double ys = 1 / tan(fov * 3.14159265358979 / 360), xs = ys / aspect, a = -64 / 210000.0;
    const double m[16] = {xs, 0, 0, 0, 0, ys, 0, 0, 0, 0, a, 1, -x * xs, 0, 64, 0};
    memcpy(vp, m, sizeof m);
}
void picture(int two, int player, int reset, double fov) {   // two: a player's half, 1706x480 to 2560x720
    double now[16], last[16], aspect = two ? 32 / 9.0 : 16 / 9.0;
    uint32_t h = two ? 480 : 960, oh = two ? 720 : 1440;
    uintptr_t own = player ? 10 : 0;   // each player's scene has images of its own
    camera(now, 1000 + 100 * player, fov, aspect), camera(last, 1000 + 90 * player, fov, aspect);
    VkDlssDispatch d = {0};
    d.color = image(own + 1, VK_FORMAT_R16G16B16A16_SFLOAT, 1706, h), d.depth = image(own + 2, VK_FORMAT_R32_SFLOAT, 1706, h);
    d.mv = image(own + 3, VK_FORMAT_R16G16_SFLOAT, 1706, h), d.expo = image(own + 4, VK_FORMAT_R32_SFLOAT, 1, 1);
    d.out = image(own + 5, VK_FORMAT_R16G16B16A16_SFLOAT, 2560, oh);
    d.jx = 0.25f, d.jy = -0.375f, d.vp = now, d.prev_vp = reset ? NULL : last, d.reset = reset, d.hdr = 1, d.moving = !reset;
    d.player = player;
    if (!vk_dlss_dispatch(VK_NULL_HANDLE, &d)) exit(1);
}
void release(int player) { vk_dlss_release(player); }
'''
FIXTURE = r'''
#include <stdarg.h>
#include <stdlib.h>
#include "aod_dlss.cpp"
extern "C" {
void rt_log(const char *fmt, ...) { va_list a; va_start(a, fmt); printf("LOG "); vprintf(fmt, a); va_end(a); printf("\n"); }
const char *cfg_get(const char *) { return NULL; }
void picture(int two, int player, int reset, double fov);
void release(int player);
}
struct Token : sl::FrameToken { uint32_t n = 0; operator uint32_t() const override { return n; } } token;
static sl::Result fake_token(sl::FrameToken *&t, const uint32_t *index) { token.n = *index, t = &token; return sl::Result::eOk; }
static sl::Result fake_constants(const sl::Constants &c, const sl::FrameToken &f, const sl::ViewportHandle &v) {
    printf("CONSTANTS frame %u view %u reset %d fov %.2f aspect %.3f jitter %.3f,%.3f scale 1/%.0f,1/%.0f moves %.4f\n", (uint32_t)f,
           (uint32_t)v, (int)c.reset, c.cameraFOV * 180 / 3.14159265, c.cameraAspectRatio, c.jitterOffset.x, c.jitterOffset.y,
           1 / c.mvecScale.x, 1 / c.mvecScale.y, c.clipToPrevClip.row[2].x);
    return sl::Result::eOk;
}
static sl::Result fake_tag(const sl::FrameToken &f, const sl::ViewportHandle &v, const sl::ResourceTag *t, uint32_t n, sl::CommandBuffer *) {
    for (uint32_t i = 0; i < n; i++)
        printf("TAG frame %u view %u type %u image %u of %ux%u at %u,%u %ux%u\n", (uint32_t)f, (uint32_t)v, t[i].type,
               (unsigned)(uintptr_t)t[i].resource->native, t[i].resource->width, t[i].resource->height, t[i].extent.left,
               t[i].extent.top, t[i].extent.width, t[i].extent.height);
    return sl::Result::eOk;
}
static sl::Result fake_options(const sl::ViewportHandle &v, const sl::DLSSOptions &o) {
    printf("OPTIONS view %u mode %u out %ux%u\n", (uint32_t)v, (unsigned)o.mode, o.outputWidth, o.outputHeight);
    return sl::Result::eOk;
}
static sl::Result fake_evaluate(sl::Feature, const sl::FrameToken &f, const sl::BaseStructure **in, uint32_t n, sl::CommandBuffer *) {
    printf("EVALUATE frame %u view %u of %u inputs\n", (uint32_t)f, (uint32_t)*(const sl::ViewportHandle *)in[0], n);
    return sl::Result::eOk;
}
static sl::Result fake_free(sl::Feature, const sl::ViewportHandle &v) { printf("FREE view %u\n", (uint32_t)v); return sl::Result::eOk; }
int main() {
    sl_frame_token = fake_token, sl_constants = fake_constants, sl_tag = fake_tag, dlss_options = fake_options;
    sl_evaluate = fake_evaluate, sl_free = fake_free, sl_shutdown = [] { return sl::Result::eOk; }, g_ready = 1;
    puts("ONE"), picture(0, 0, 1, 41), picture(0, 0, 0, 41), release(1);
    puts("TWO"), picture(1, 0, 1, 41), picture(1, 1, 1, 41), picture(1, 0, 0, 41), picture(1, 1, 0, 30);
    puts("AGAIN"), picture(0, 0, 1, 41), release(1), release(1);
    puts("LATER"), picture(1, 0, 1, 41), picture(1, 1, 1, 41);
    puts("END"), g_mod = LoadLibraryW(L"kernel32.dll"), aod_dlss_shutdown();
    return 0;
}
'''


@unittest.skipUnless(aod_toolchain.WINDOWS and aod_toolchain.gpu_fixtures(), "Streamline is Windows only")
class DlssPlayersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        deps = aod_toolchain.GPU_DEPS
        include = ["-I", str(ROOT / "runtime"), "-I", str(deps / "include"), "-I", str(deps / "include/vma"),
                   "-D_WIN32_WINNT=0x0A00", "-march=x86-64-v3", "-w", "-O1"]
        with tempfile.TemporaryDirectory(prefix="aod-dlss-") as tmp:
            folder = Path(tmp)
            (folder / "fixture.cpp").write_text(FIXTURE, encoding="utf-8")
            (folder / "picture.c").write_text(PICTURE, encoding="utf-8")
            c = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", *include, "-c", str(folder / "picture.c"), "-o",
                                str(folder / "picture.o")], capture_output=True, text=True, timeout=120)
            assert c.returncode == 0, c.stderr[:3000]
            c = subprocess.run([str(aod_toolchain.GPU_CXX), "-std=c++20", *include, str(folder / "fixture.cpp"),
                                str(folder / "picture.o"), "-static-libstdc++", "-static-libgcc", "-L", str(deps / "lib"), *aod_toolchain.VULKAN_LIBS,
                                "-lwintrust", "-lcrypt32", "-o", str(folder / "dlss.exe")], capture_output=True, text=True, timeout=120)
            assert c.returncode == 0, c.stderr[:3000]
            p = subprocess.run([str(folder / "dlss.exe")], capture_output=True, text=True, timeout=30)
            assert p.returncode == 0, p.stdout + p.stderr
        names = "ONE", "TWO", "AGAIN", "LATER", "END"
        cls.out = dict(zip(map(str.lower, names), re.split(rf"^(?:{'|'.join(names)})\n", p.stdout, flags=re.M)[1:]))

    def tags(self, part, view):
        """[(what, image, left, top, width, height)] of a viewport's tags."""
        return re.findall(rf"TAG frame \d+ view {view} type (\d+) image (\d+) of \S+ at (\d+),(\d+) (\d+)x(\d+)", self.out[part])

    def whole(self, first, h, oh):
        """The tags of a player's scene: its own images, from first on, all of each."""
        return {(str(first + n), "0", "0", *size) for n, size in enumerate((("1706", h), ("1706", h), ("1706", h), ("1", "1"), ("2560", oh)))}

    def test_one_player_is_one_viewport(self):
        one = self.out["one"]
        self.assertEqual(set(re.findall(r"view (\d)", one)), {"1"})
        self.assertEqual({t[1:] for t in self.tags("one", 1)}, self.whole(1, "960", "1440"))
        self.assertEqual(re.findall(r"EVALUATE frame (\d+)", one), ["1", "2"])
        self.assertEqual((one.count("OPTIONS"), one.count("FREE")), (1, 0))   # nothing to let go of

    def test_each_player_has_a_viewport_and_a_camera(self):
        two = self.out["two"]
        for view, first in ((1, 1), (2, 11)):
            self.assertEqual({t[1:] for t in self.tags("two", view)}, self.whole(first, "480", "720"))
        self.assertEqual(re.findall(r"EVALUATE frame (\d+) view (\d)", two), [("3", "1"), ("4", "2"), ("5", "1"), ("6", "2")])
        got = re.findall(r"CONSTANTS frame (\d+) view (\d) reset (\d) fov (\S+) aspect (\S+) jitter (\S+) scale (\S+) moves (\S+)", two)
        self.assertEqual([c[1:4] for c in got], [("1", "1", "41.00"), ("2", "1", "41.00"), ("1", "0", "41.00"), ("2", "0", "30.00")])
        self.assertEqual({c[4:7] for c in got}, {("3.556", "0.250,-0.375", "1/1706,1/480")})
        self.assertEqual([float(c[7]) != 0 for c in got], [False, False, False, True])   # the second one's camera moved alone
        self.assertEqual(re.findall(r"OPTIONS view (\d) mode \d out (\S+)", two), [("1", "2560x720"), ("2", "2560x720")])

    def test_the_second_one_s_history_goes_with_one_player_and_comes_back(self):
        again = self.out["again"]
        self.assertEqual(re.findall(r"OPTIONS view (\d) mode \d out (\S+)", again), [("1", "2560x1440")])
        self.assertEqual(re.findall(r"FREE view (\d)", again), ["2"])   # once
        self.assertEqual(re.findall(r"OPTIONS view (\d) mode \d out (\S+)", self.out["later"]), [("1", "2560x720"), ("2", "2560x720")])
        self.assertEqual(re.findall(r"FREE view (\d)", self.out["end"]), ["1", "2"])


if __name__ == "__main__":
    unittest.main()
