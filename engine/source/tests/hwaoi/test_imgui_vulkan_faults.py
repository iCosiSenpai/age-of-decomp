"""The in-game menu's Dear ImGui Vulkan back end (runtime/third_party/imgui/backends/imgui_impl_vulkan.cpp) when a Vulkan
call fails, as allocations do when video memory runs out (GitHub #71: an access violation inside AMD's driver when the
menu opened with video memory at its budget). imgui_vulkan_fault_fixture.cpp is a fake device: every object is a
numbered handle, a chosen call fails, and any use of an object that is not alive is printed as a VIOLATION. The test
records every call once, then fails each create, allocation, bind, map, submit and wait in turn, in the set-up, the font
texture's upload and the frames' vertex and index buffers, and asks for: no use of a dead or never-made object, no
object left after shutdown, a set-up and a font upload that say they failed and work when tried again, frames without a
font texture that draw nothing, and a frame that draws nothing when its buffers could not be made while the next one
draws. No GPU, no Vulkan loader: the Vulkan headers and a C++ compiler."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CXX = aod_toolchain.GPU_CXX if aod_toolchain.GPU_CXX.is_file() else aod_toolchain.GPU_CC
INCLUDE = aod_toolchain.GPU_DEPS / "include"
EXE = aod_toolchain.EXE
IMGUI = ROOT / "runtime/third_party/imgui"
FIXTURE = Path(__file__).resolve().parent / "imgui_vulkan_fault_fixture.cpp"
# The calls a driver can fail when memory runs out or the device is lost.
FAILABLE = {"vkCreateImage", "vkAllocateMemory", "vkBindImageMemory", "vkCreateImageView", "vkAllocateDescriptorSets",
            "vkCreateBuffer", "vkBindBufferMemory", "vkMapMemory", "vkFlushMappedMemoryRanges", "vkCreateCommandPool",
            "vkAllocateCommandBuffers", "vkResetCommandPool", "vkBeginCommandBuffer", "vkEndCommandBuffer",
            "vkQueueSubmit", "vkQueueWaitIdle", "vkCreateSampler", "vkCreateDescriptorSetLayout", "vkCreateDescriptorPool",
            "vkCreatePipelineLayout", "vkCreateShaderModule", "vkCreateGraphicsPipelines"}
# A failure of these in a frame leaves no buffer to draw from: that frame draws nothing.
FRAME_SKIPS = {"vkCreateBuffer", "vkAllocateMemory", "vkBindBufferMemory", "vkMapMemory", "vkFlushMappedMemoryRanges"}


def fail(fn, n):
    """The fixture's argument that fails the n-th call of fn as memory running out: a wait's own default is a lost
    device, which never comes back (test_a_font_upload_whose_wait_fails_keeps_what_the_gpu_may_still_use has it)."""
    return f"FAIL={fn}:{n}:-2" if fn.endswith("WaitIdle") else f"FAIL={fn}:{n}"


@unittest.skipUnless(CXX.is_file() and (INCLUDE / "vulkan/vulkan.h").is_file(),
                     "no C++ compiler or no Vulkan headers (aod_toolchain.GPU_CXX, GPU_DEPS)")
class ImGuiVulkanFaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        out = Path(cls.tmp.name)
        sources = [FIXTURE, *(IMGUI / (name + ".cpp") for name in
                              ("imgui", "imgui_draw", "imgui_tables", "imgui_widgets", "backends/imgui_impl_vulkan"))]
        objects = []
        for i, source in enumerate(sources):
            obj = out / f"{i}.o"
            built = subprocess.run([str(CXX), "-std=c++20", "-O1", "-g", "-Wall", "-I", str(IMGUI), "-I", str(INCLUDE),
                                    "-c", str(source), "-o", str(obj)], capture_output=True, text=True)
            if built.returncode:
                cls.tmp.cleanup()
                raise AssertionError(f"{source.name}:\n{built.stdout}{built.stderr}")
            objects.append(str(obj))
        cls.exe = out / ("imgui_vulkan_fault" + EXE)
        libs = ["-static", "-l:libc++.a", "-l:libc++abi.a", "-l:libunwind.a"] if os.name == "nt" else ["-lm"]
        linked = subprocess.run([str(CXX), *objects, "-o", str(cls.exe), *libs], capture_output=True, text=True)
        if linked.returncode:
            cls.tmp.cleanup()
            raise AssertionError(linked.stdout + linked.stderr)
        cls.traces = {scenario: cls.run_fixture(scenario, "TRACE=1")[1]
                      for scenario in ("fonts", "frames", "rebuild-keep")}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def run_fixture(cls, *args):
        run = subprocess.run([str(cls.exe), *args], capture_output=True, text=True, timeout=60)
        return run.returncode, run.stdout + run.stderr

    def assert_clean(self, code, out, what):
        self.assertEqual(code, 0, f"{what}: the fixture crashed or stopped (exit {code})\n{out[-3000:]}")
        bad = [line for line in out.splitlines() if line.startswith(("VIOLATION", "LEAK"))]
        self.assertEqual(bad, [], f"{what}:\n" + "\n".join(bad[:20]))
        self.assertIn("violations 0", out, what)

    def calls(self, scenario, phase):
        """(function, n, frame) of every failable call the scenario makes in that phase, from its trace."""
        found, frame = [], 0
        for line in self.traces[scenario].splitlines():
            if line.startswith("frame "):
                frame += 1
            m = re.match(r"CALL (\w+) (\d+) (\S+)$", line)
            if m and m[1] in FAILABLE and m[3] == phase:
                found.append((m[1], int(m[2]), frame))
        return found

    # Round 10 of the 2026-12-03 audit: the failure cases below are made from each phase's own calls, so a back end that
    # stopped making a checked call would lose that call's case and still pass. The calls each phase makes are pinned
    # here: a change to them has to change this list in the same diff.
    PHASE_CALLS = {
        ("frames", "init"): ["vkCreateSampler", "vkCreateDescriptorSetLayout", "vkCreateDescriptorPool",
                             "vkCreatePipelineLayout", "vkCreateShaderModule", "vkCreateShaderModule",
                             "vkCreateGraphicsPipelines"],
        ("fonts", "fonts"): ["vkCreateCommandPool", "vkAllocateCommandBuffers", "vkResetCommandPool",
                             "vkBeginCommandBuffer", "vkCreateImage", "vkAllocateMemory", "vkBindImageMemory",
                             "vkCreateImageView", "vkAllocateDescriptorSets", "vkCreateBuffer", "vkAllocateMemory",
                             "vkBindBufferMemory", "vkMapMemory", "vkFlushMappedMemoryRanges", "vkEndCommandBuffer",
                             "vkQueueSubmit", "vkQueueWaitIdle"],
        # a rebuild no longer waits first (the texture in use stays until the new one is complete)
        ("rebuild-keep", "rebuild"): ["vkResetCommandPool", "vkBeginCommandBuffer", "vkCreateImage", "vkAllocateMemory",
                                      "vkBindImageMemory", "vkCreateImageView", "vkAllocateDescriptorSets",
                                      "vkCreateBuffer", "vkAllocateMemory", "vkBindBufferMemory", "vkMapMemory",
                                      "vkFlushMappedMemoryRanges", "vkEndCommandBuffer", "vkQueueSubmit",
                                      "vkQueueWaitIdle"],
    }

    def test_each_phase_makes_the_calls_its_cases_are_made_from(self):
        for (scenario, phase), expected in self.PHASE_CALLS.items():
            with self.subTest(scenario=scenario, phase=phase):
                self.assertEqual([fn for fn, _, _ in self.calls(scenario, phase)], expected, self.traces[scenario][-3000:])

    def test_without_failures_every_frame_draws_and_nothing_is_left(self):
        for scenario in ("fonts", "frames"):
            code, out = self.run_fixture(scenario)
            self.assert_clean(code, out, scenario)
            self.assertIn("fonts 1", out)
            draws = [int(n) for n in re.findall(r"frame \d+ draws (\d+)", out)]
            self.assertTrue(draws and all(draws), out)

    def test_a_failed_set_up_is_undone_and_works_again(self):
        points = self.calls("frames", "init")
        self.assertGreaterEqual(len(points), 6, self.traces["frames"])   # sampler, layouts, pool, shaders, pipeline
        for fn, n, _ in points:
            with self.subTest(call=f"{fn}#{n}"):
                code, out = self.run_fixture("frames", fail(fn, n))
                self.assert_clean(code, out, f"{fn}#{n}")
                self.assertIn("init 0", out, f"{fn}#{n}: the set-up did not say it failed")
                self.assertIn("init-again 1", out)
                draws = [int(d) for d in re.findall(r"frame \d+ draws (\d+)", out)]
                self.assertTrue(draws and all(draws), out)

    def test_a_failed_font_upload_says_so_leaves_nothing_and_works_again(self):
        points = self.calls("fonts", "fonts")
        self.assertGreaterEqual(len(points), 10, self.traces["fonts"])   # the trace saw the upload
        for fn, n, _ in points:
            with self.subTest(call=f"{fn}#{n}"):
                code, out = self.run_fixture("fonts", fail(fn, n))
                self.assert_clean(code, out, f"{fn}#{n}")
                self.assertIn("fonts 0", out, f"{fn}#{n}: the upload did not say it failed")
                self.assertIn("fonts-again 1", out)
                draws = [int(d) for d in re.findall(r"frame \d+ draws (\d+)", out)]
                self.assertTrue(draws and all(draws), out)

    def test_frames_without_a_font_texture_draw_nothing_and_use_no_dead_object(self):
        for fn in ("vkAllocateMemory", "vkAllocateDescriptorSets", "vkCreateImage"):
            with self.subTest(call=f"{fn} every time"):
                code, out = self.run_fixture("fonts", f"FAIL={fn}:*")
                self.assert_clean(code, out, f"{fn}:*")
                self.assertIn("fonts 0", out)
                self.assertIn("fonts-again 0", out)
                draws = re.findall(r"frame (\d+) draws (\d+)", out)
                self.assertEqual(draws, [("0", "0"), ("1", "0")], out)

    def test_a_font_upload_whose_wait_fails_keeps_what_the_gpu_may_still_use(self):
        # The wait after the upload's submit fails with the device alive (out of memory): the copy may still run, so
        # nothing it uses may be destroyed or reset until a later wait succeeds; with the device lost it all may go.
        # A lost device stays lost: the upload tried again fails too, the frames draw nothing, and nothing is used dead.
        n = max(n for fn, n, _ in self.calls("fonts", "fonts") if fn == "vkQueueWaitIdle")
        for code in (-2, -1, -4):   # VK_ERROR_OUT_OF_DEVICE_MEMORY, _OUT_OF_HOST_MEMORY, _DEVICE_LOST
            with self.subTest(code=code):
                code_, out = self.run_fixture("fonts", f"FAIL=vkQueueWaitIdle:{n}:{code}")
                self.assert_clean(code_, out, f"vkQueueWaitIdle:{n}:{code}")
                self.assertIn("fonts 0", out)
                draws = [int(d) for d in re.findall(r"frame \d+ draws (\d+)", out)]
                if code == -4:
                    self.assertIn("lost 1", out)
                    self.assertIn("fonts-again 0", out)
                    self.assertEqual(draws, [0, 0], out)
                else:
                    self.assertIn("fonts-again 1", out)
                    self.assertTrue(draws and all(draws), out)

    def test_a_texture_rebuild_whose_first_wait_fails_destroys_nothing(self):
        # The rebuild's first wait (since round 9, the one after its copy: the texture in use is not destroyed first) fails
        # with the device alive: nothing the GPU may use goes, and the next try finishes.
        waits = [n for fn, n, _ in self.calls("fonts", "fonts") if fn == "vkQueueWaitIdle"]
        code_, out = self.run_fixture("rebuild", f"FAIL=vkQueueWaitIdle:{max(waits) + 1}:-2")
        self.assert_clean(code_, out, "rebuild")
        self.assertIn("rebuild 0", out)
        self.assertIn("rebuild-again 1", out)

    def test_a_failed_rebuild_keeps_the_texture_in_use(self):
        # Round 9 of the 2026-12-03 audit (GitHub #71): the menu's letters made again at a new scale with video memory
        # full. Once: each call of the rebuild fails in turn, with no second try, and the frames after it draw.
        points = self.calls("rebuild-keep", "rebuild")
        self.assertGreaterEqual(len(points), 10, self.traces["rebuild-keep"])
        for fn, n, _ in points:
            with self.subTest(call=f"{fn}#{n}"):
                code, out = self.run_fixture("rebuild-keep", fail(fn, n))
                self.assert_clean(code, out, f"{fn}#{n}")
                self.assertIn("rebuild 0", out, f"{fn}#{n}: the rebuild did not say it failed")
                draws = [int(d) for d in re.findall(r"frame \d+ draws (\d+)", out)]
                self.assertEqual(len(draws), 4, out)
                self.assertTrue(all(draws), f"{fn}#{n}: a frame after the failed rebuild drew nothing\n{out[-2000:]}")
        # Memory stays full: a call only the texture's making uses fails every time from the rebuild on. The frames
        # after it draw with the texture already there, and nothing tries to make a texture again at every frame. Before,
        # the rebuild destroyed that texture first: the menu had no letters, and ImGui_ImplVulkan_NewFrame tried a new
        # texture at every frame (a queue wait each time), failing each time.
        for fn in ("vkCreateImage", "vkCreateImageView", "vkBindImageMemory", "vkAllocateDescriptorSets", "vkQueueSubmit"):
            with self.subTest(call=f"{fn} every time"):
                code, out = self.run_fixture("rebuild-keep", f"FAIL={fn}:*", "TRACE=1")
                self.assert_clean(code, out, f"{fn}:*")
                self.assertIn("rebuild 0", out)
                draws = [int(d) for d in re.findall(r"frame \d+ draws (\d+)", out)]
                self.assertEqual(len(draws), 4, out)
                self.assertTrue(all(draws), f"{fn}:*: a frame after the failed rebuild drew nothing")
                tail = out[out.index("rebuild 0"):]
                self.assertNotIn(f"CALL {fn} ", tail, f"{fn}:*: a frame tried to make the texture again")

    def test_a_failed_frame_buffer_skips_that_frame_and_the_next_one_draws(self):
        points = self.calls("frames", "frames")
        self.assertTrue(any(fn == "vkCreateBuffer" for fn, _, _ in points), self.traces["frames"])
        for fn, n, frame in points:
            with self.subTest(call=f"{fn}#{n} in frame {frame}"):
                code, out = self.run_fixture("frames", fail(fn, n))
                self.assert_clean(code, out, f"{fn}#{n}")
                draws = {int(f): int(d) for f, d in re.findall(r"frame (\d+) draws (\d+)", out)}
                self.assertEqual(sorted(draws), list(range(6)), out)
                failed = {int(f): int(x) for f, x in re.findall(r"frame (\d+) draws \d+ failed (\d)", out)}
                if fn in FRAME_SKIPS:
                    self.assertEqual(draws[frame], 0, f"{fn}#{n}: frame {frame} drew without its buffers")
                    self.assertEqual(failed[frame], 1, f"{fn}#{n}: frame {frame} was not reported to the menu")
                for later in range(frame + 1, 6):
                    self.assertGreater(draws[later], 0, f"{fn}#{n}: frame {later} did not draw again")
                    self.assertEqual(failed[later], 0, f"{fn}#{n}: frame {later} drew but was reported as failed")

    def test_frames_whose_buffers_keep_failing_are_all_reported_to_the_menu(self):
        # After a good font upload every frame's vertex buffer fails: none draws and each says so (menu.cpp closes the
        # menu after three and gives the game its input back); with no failure none is reported.
        first = min(n for fn, n, _ in self.calls("frames", "frames") if fn == "vkCreateBuffer")
        code, out = self.run_fixture("frames", f"FAIL=vkCreateBuffer:{first}+")
        self.assert_clean(code, out, f"vkCreateBuffer:{first}+")
        self.assertIn("fonts 1", out)
        self.assertEqual(re.findall(r"frame \d+ draws (\d+) failed (\d)", out), [("0", "1")] * 6, out)
        code, out = self.run_fixture("frames")
        self.assertEqual(re.findall(r"failed (\d)", out), ["0"] * 6, out)

    def test_buffers_asked_for_with_frames_in_flight_take_nothing_from_the_gpu(self):
        # GitHub #71, 0.4.4 on an RX 6750 XT: two of four starts lost the device at the 120th picture ("read invalid").
        # The frame rate overlay had drawn from the first picture, and the menu's set-up at the 120th made every frame's
        # vertex and index buffers larger: it destroyed the ones the picture before was being drawn from.
        code, out = self.run_fixture("reserve-late", "TRACE=1")
        self.assert_clean(code, out, "reserve-late")
        self.assertIn("reserve 0", out)   # two of the four frames' buffers are smaller than asked for, and they stay
        draws = [int(n) for n in re.findall(r"frame \d+ draws (\d+)", out)]
        self.assertEqual(len(draws), 6, out)
        self.assertTrue(all(draws), out)

    def test_buffers_made_before_the_first_frame_are_the_ones_every_frame_uses(self):
        code, out = self.run_fixture("reserve", "TRACE=1")
        self.assert_clean(code, out, "reserve")
        self.assertIn("reserve 1", out)
        made = re.findall(r"CALL vkCreateBuffer \d+ (\S+)$", out, re.M)
        self.assertEqual(made.count("reserve"), 8, out)   # a vertex and an index buffer for each of the four frames
        self.assertEqual(made.count("frames"), 0, out)
        draws = [int(n) for n in re.findall(r"frame \d+ draws (\d+)", out)]
        self.assertTrue(len(draws) == 6 and all(draws), out)

    def test_a_reserve_without_memory_leaves_the_frames_to_make_their_own(self):
        for fn in ("vkCreateBuffer", "vkAllocateMemory", "vkBindBufferMemory"):
            for n in (1, 2, 5, 8):
                with self.subTest(call=f"{fn}#{n}"):
                    code, out = self.run_fixture("reserve", fail(fn, n))
                    self.assert_clean(code, out, f"{fn}#{n}")
                    self.assertIn("reserve 0", out)
                    draws = [int(d) for d in re.findall(r"frame \d+ draws (\d+)", out)]
                    self.assertTrue(len(draws) == 6 and all(draws), out)


if __name__ == "__main__":
    unittest.main()
