"""A large texture written a little in every frame is uploaded by its written rows (tex_rows.h, vk_texture.c upload_rows).
The rows read from the storage must make the picture that a whole read makes, for pitch and block-linear textures of
every block height; the pages written are the only input. The runtime's own functions on made-up textures: no GPU."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEPS = aod_toolchain.GPU_DEPS / "include"
CODE = r'''
#include <stdio.h>
#include <stdlib.h>
#include "tex_rows.h"
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "check line %d: %s (%dx%d fmt %#x flags %#x block %d)\n", __LINE__, #x, \
                                          (int)d.width, (int)d.height, d.format, d.flags, d.pkg_block_h); exit(1); } } while (0)
const char *cfg_get(const char *n) { (void)n; return NULL; }
static uint32_t seed = 12345;
static uint32_t rnd(uint32_t n) { seed = seed * 1664525u + 1013904223u; return (uint32_t)((uint64_t)seed * n >> 32); }
int main(void) {
    static const int fmt[] = {0x25, 0x01, 0x38};   // RGBA8, R8, RGBA8 sRGB
    unsigned long long rows = 0, whole = 0;
    int cases = 0, skipped = 0;
    for (int t = 0; t < 400; t++) {
        nvn_texdesc d = {.target = 1, .format = fmt[rnd(3)], .levels = 1, .depth = 1, .width = 1 + rnd(1100), .height = 1 + rnd(1700)};
        if (t == 0) d.width = 1024, d.height = 1600, d.format = 0x25;   // the game's text texture
        if (t & 1) d.flags = 0x10, d.stride = 0;
        else if (t % 3) d.pkg_block_h = (int)(1 + rnd(6));
        TexRowGeom g;
        if (!tex_rows_geom(&d, &g)) { skipped++; continue; }
        nvn_texlayout L;
        nvn_tex_layout(&d, &L);
        size_t size = L.size, pic = (size_t)g.row_bytes * g.rows;
        uint8_t *mem = malloc(size), *got = malloc(pic), *want = malloc(pic), *stg = malloc(pic);
        for (size_t i = 0; i < size; i++) mem[i] = (uint8_t)rnd(256);
        CHECK(!nvn_deswizzle(&d, 0, 0, mem, got, g.row_bytes));
        for (int frame = 0; frame < 6; frame++) {
            uint8_t *page = calloc(size / 4096 + 1, 1);
            for (uint32_t w = rnd(5); w; w--) {   // a few writes of up to 3000 bytes anywhere
                size_t at = rnd((uint32_t)size), n = 1 + rnd(3000);
                for (; n && at < size; n--, at++) mem[at] ^= 0x5a, page[at / 4096] = 1;
            }
            TexSpan span[64];
            TexRows row[64];
            int n = 0;
            for (size_t p = 0; p * 4096 < size; p++) {
                if (!page[p]) continue;
                uint64_t lo = p * 4096, hi = lo + 4096 < size ? lo + 4096 : size;
                if (n && lo <= span[n - 1].hi) span[n - 1].hi = hi;
                else span[n++] = (TexSpan){lo, hi};
            }
            int m = tex_rows_of(&g, span, n, row);
            CHECK(m <= n);
            for (int i = 0; i < m; i++) {
                CHECK(row[i].y0 < row[i].y1 && row[i].y1 <= g.rows && (!i || row[i].y0 > row[i - 1].y1) && row[i].y0 % g.step == 0);
                tex_rows_read(&g, mem, row[i], stg);   // as the staging bytes of one region
                memcpy(got + (size_t)row[i].y0 * g.row_bytes, stg, (size_t)(row[i].y1 - row[i].y0) * g.row_bytes);
                rows += row[i].y1 - row[i].y0;
            }
            whole += g.rows;
            CHECK(!nvn_deswizzle(&d, 0, 0, mem, want, g.row_bytes));
            CHECK(!memcmp(got, want, pic));
            free(page);
        }
        free(mem), free(got), free(want), free(stg);
        cases++;
    }
    nvn_texdesc d = {.target = 1, .format = 0x25, .levels = 1, .depth = 1, .width = 64, .height = 64};
    TexRowGeom g;
    CHECK(tex_rows_geom(&d, &g));
    d.target = 4; CHECK(!tex_rows_geom(&d, &g)); d.target = 1;      // an array
    d.levels = 3; CHECK(!tex_rows_geom(&d, &g)); d.levels = 1;      // mips
    d.format = 0x48; CHECK(!tex_rows_geom(&d, &g));                 // blocks of 4x4
    CHECK(cases > 250 && rows * 2 < whole);
    printf("tex rows check passed: %d textures, %d left whole, %llu of %llu rows read\n", cases, skipped, rows, whole);
    return 0;
}
'''


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file() and (DEPS / "vulkan/vulkan.h").is_file(), "clang and the Vulkan headers required")
class TexRowsTests(unittest.TestCase):
    def test_the_written_rows_make_the_picture_a_whole_read_makes(self):
        with tempfile.TemporaryDirectory(prefix="aod-rows-") as tmp:
            c, exe = Path(tmp) / "fixture.c", Path(tmp) / ("rows" + aod_toolchain.EXE)
            c.write_text(CODE, encoding="utf-8")
            p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Wno-unused-function",
                                "-Wno-missing-field-initializers", "-Wno-nullability-completeness", "-march=x86-64-v3",
                                "-I", str(ROOT / "runtime"), "-I", str(DEPS), "-I", str(DEPS / "vma"), str(c),
                                str(ROOT / "runtime/tex_deswizzle.c"), str(ROOT / "runtime/nvn_tex.c"), "-o", str(exe),
                                *aod_toolchain.LIBM], capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr[:4000])
            p = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("check passed", p.stdout)


if __name__ == "__main__":
    unittest.main()
