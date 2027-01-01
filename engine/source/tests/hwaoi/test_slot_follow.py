"""Which picture a descriptor slot shows when the game uses a texture's storage again (GitHub #200: after hours, portraits
that are not the character's). vk_texture.c itself on made-up textures and a made-up device (slot_follow_fixture.c): no GPU."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEPS = aod_toolchain.GPU_DEPS / "include"


@unittest.skipUnless(aod_toolchain.GPU_CC.is_file() and (DEPS / "vulkan/vulkan.h").is_file(), "clang and the Vulkan headers required")
class SlotFollowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-follow-")
        cls.exe = Path(cls.tmp.name) / ("follow" + aod_toolchain.EXE)
        p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu23", "-O1", "-w", "-march=x86-64-v3", "-ffunction-sections",
                            "-Wl,--gc-sections", "-I", str(ROOT / "runtime"), "-I", str(DEPS), "-I", str(DEPS / "vma"),
                            str(ROOT / "tests/hwaoi/slot_follow_fixture.c"), str(ROOT / "runtime/nvn_tex.c"),
                            str(ROOT / "runtime/tex_deswizzle.c"), str(ROOT / "runtime/vk_formats.c"), "-o", str(cls.exe),
                            *aod_toolchain.LIBM], capture_output=True, text=True, timeout=120)
        if p.returncode:
            cls.tmp.cleanup()
            raise AssertionError(p.stderr[:4000])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_case(self, name):
        p = subprocess.run([str(self.exe), name], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("check passed", p.stdout)

    def test_a_picture_in_the_place_of_one_of_the_same_size_is_in_use(self):
        self.run_case("again")

    def test_a_loaded_picture_is_not_read_in_an_older_textures_shape(self):
        self.run_case("left")

    def test_a_picture_loaded_where_the_gpu_wrote_one_is_shown(self):
        self.run_case("gpu")

    def test_a_finalized_texture_looked_at_once_more_is_not_in_use_again(self):
        self.run_case("swept")

    def test_a_render_is_still_shown_through_another_description_of_its_storage(self):
        self.run_case("render")


if __name__ == "__main__":
    unittest.main()
