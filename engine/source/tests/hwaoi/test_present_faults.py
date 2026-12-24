"""The present path's own code (runtime/gfx_present.c, built as it is) against present_fault_fixture.c, a fake device that
keeps Vulkan's rules for binary semaphores, fences, command buffers and a swapchain's images: each call of the device
the presents make is failed once, in streaks and for good, and the window's release at the end with its wait failing
(round 4 of the 2026-12-03 audit, finding F4: before, only manual TOTK_PRESENT_FAIL runs on one GPU covered this code).

A failure must not end the game (exit 70) after the window started, break a rule ("VIOLATION": a semaphore signalled
twice or waited for with nothing to signal it, a fence submitted unreset or waited for with nothing to signal it, a
command buffer recorded without a begin or submitted without an end, an acquire with every image held, an object
destroyed while the GPU may use it), or leave an object behind ("LEAK"); after a failure that stops, the last frame is
presented again. 0.3.9's gfx_present.c (tag v0.3.9) fails these checks, and so does the window release with its
spent semaphores destroyed before their swapchain (as it was until this round). No GPU, no Vulkan loader: the headers."""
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
CC = aod_toolchain.GPU_CC
DEPS = aod_toolchain.GPU_DEPS
EXE = "present" + aod_toolchain.EXE
START = {"vkCreateCommandPool", "vkAllocateCommandBuffers", "vkCreateFence", "vkCreateSemaphore"}
SUMMARY = re.compile(r"frames (\d+) presented (\d+) last (-?\d+) swapchains (\d+) violations (\d+) leaks (\d+) kept (\d)"
                     r" menu (\d+) (\d+) (\d+)")
OUT_OF_DATE = -1000001004
SUBOPTIMAL = 1000001003


def build(folder: Path, present_source: Path, name: str) -> Path:
    exe = folder / name
    flags = ["-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Wno-missing-field-initializers",
             "-Wno-nullability-completeness", "-Wno-unknown-warning-option", "-march=x86-64-v3",
             *(["-D_WIN32_WINNT=0x0A00"] if os.name == "nt" else []),
             *(["-DFULL_SCREEN"] if "has_full_screen_exclusive" in (ROOT / "runtime/vk.h").read_text(encoding="utf-8") else []),
             "-I", str(ROOT / "runtime"), "-I", str(DEPS / "include"), "-I", str(DEPS / "include/vma")]
    p = subprocess.run([str(CC), *flags, str(present_source), str(ROOT / "tests/hwaoi/present_fault_fixture.c"),
                        "-o", str(exe)], capture_output=True, text=True, timeout=180)
    if p.returncode:
        raise AssertionError(p.stdout + p.stderr)
    return exe


def run(exe: Path, frames=24, **env):
    e = {k: v for k, v in os.environ.items()
         if k not in ("FAIL", "TRACE", "FRAMES", "IMAGES", "RESIZE", "MENU", "SURFACE_LOST", "HDR_AT", "FULL_SCREEN_EXT",
                      "TOTK_EXCLUSIVE_FULLSCREEN")}
    e.update({"FRAMES": str(frames), **{k: str(v) for k, v in env.items()}})
    p = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env=e)
    m = SUMMARY.search(p.stdout)
    got = dict(zip(("frames", "presented", "last", "swapchains", "violations", "leaks", "kept", "laid", "drawn", "undrawn"),
                   map(int, m.groups()))) if m else None
    return p.returncode, p.stdout, got


@unittest.skipUnless(aod_toolchain.gpu_fixtures(), "the toolchain's compiler and the Vulkan headers are required")
class PresentFaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="hwaoi-present-")
        cls.folder = Path(cls.tmp.name)
        cls.exe = build(cls.folder, ROOT / "runtime/gfx_present.c", EXE)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def clean(self, code, out, got, what, last=True):
        self.assertIsNotNone(got, f"{what}: no summary\n{out[-3000:]}")
        self.assertEqual(code, 0, f"{what}\n{out[-3000:]}")
        self.assertEqual((got["violations"], got["leaks"]), (0, 0), f"{what}\n{out[-3000:]}")
        self.assertNotIn("FATAL", out, what)
        if last:
            self.assertEqual(got["last"], got["frames"] - 1, f"{what}: the last frame was not presented\n{out[-3000:]}")
        # a failure that comes back every frame is logged its first eight times and then every 600th (round 5 F5)
        kinds = {}
        for line in re.findall(r"^LOG (gfx: [^\n]*)$", out, re.M):
            key = re.sub(r"\d+", "#", line)
            kinds[key] = kinds.get(key, 0) + 1
        noisy = {k: n for k, n in kinds.items() if n > 8 and "TOTK_PRESENT_FAIL" not in k}
        self.assertFalse(noisy, f"{what}: lines logged more than 8 times: {noisy}")

    def test_frames_without_failures_are_all_presented(self):
        code, out, got = run(self.exe, 60)
        self.clean(code, out, got, "no failure")
        self.assertEqual((got["presented"], got["swapchains"]), (60, 1), out[-2000:])

    def test_each_call_failed_once(self):
        # Every call the window's start and the first four frames make; the start's own objects stop the game with
        # their name (the present cannot run without them), anything after it is skipped and the frames go on. With
        # MENU=1 the menu is open: a frame it laid out that is given up must be told to it (round 5 F3).
        for menu in (0, 1):
            _, trace, _ = run(self.exe, 4, TRACE=1, MENU=menu)
            calls = re.findall(r"^CALL (\w+) (\d+) (\d+)$", trace, re.M)
            self.assertGreater(len(calls), 30, trace[-2000:])
            first_swapchain = next(i for i, c in enumerate(calls) if c[0] == "aod_fg_create_swapchain")
            for i, (fn, n, frame) in enumerate(calls):
                with self.subTest(call=f"{fn}#{n} (frame {frame})", menu=menu):
                    code, out, got = run(self.exe, 12, FAIL=f"{fn}:{n}", MENU=menu)
                    if i < first_swapchain and fn in START:
                        self.assertEqual(code, 70, out[-2000:])
                        self.assertIn("FATAL gfx: the present's", out)
                    else:
                        self.clean(code, out, got, f"{fn}:{n}")
                        self.assertGreaterEqual(got["presented"], 9, out[-2000:])
                        if menu:   # every frame laid out was drawn, or told to the menu (else a VIOLATION above)
                            self.assertGreater(got["drawn"], 0, out[-2000:])

    def test_streaks_of_failures_and_failures_that_never_stop(self):
        # Streaks (a resize in the middle), with the menu closed and open: the frames come back once a streak ends
        # (after eight frames given up in a row a new swapchain is tried every 30th present, so 200 frames).
        for fail in ("vkQueueSubmit2:3x12", "vkResetFences:3x30", "vkCreateFence:3x30", "aod_dlss_present:3x12",
                     f"aod_dlss_present:3x5:{OUT_OF_DATE}", f"aod_fg_acquire:3x30:{OUT_OF_DATE}", "aod_fg_acquire:3x30",
                     "vkBeginCommandBuffer:3x12", "vkEndCommandBuffer:3x12", "vkResetCommandBuffer:3x12",
                     "aod_fg_create_swapchain:2x12", "aod_fg_swapchain_images:3x12", "vkCreateImageView:4x12",
                     "vk_device_idle:2x10", "vkGetPhysicalDeviceSurfaceCapabilitiesKHR:3x10",
                     "vkGetPhysicalDeviceSurfaceFormatsKHR:3x10"):
            for menu in (0, 1):
                with self.subTest(fail=fail, menu=menu):
                    code, out, got = run(self.exe, 200, FAIL=fail, RESIZE=40, MENU=menu)
                    self.clean(code, out, got, fail)
        # Failing for good: no frame comes, nothing breaks or ends the game, and the swapchain is not made again at
        # every present (round 5 F5: 78 swapchains in 80 frames before; before round 3 the 17th refused submit was
        # rt_fatal; before round 4 the release destroyed a spent semaphore before its swapchain).
        for fail in ("vkQueueSubmit2:3+", "vkResetFences:3+", "aod_dlss_present:3+", "aod_fg_acquire:3+",
                     "vkBeginCommandBuffer:3+", "aod_fg_create_swapchain:2+"):
            for menu in (0, 1):
                with self.subTest(fail=fail, menu=menu):
                    code, out, got = run(self.exe, 120, FAIL=fail, MENU=menu)
                    self.clean(code, out, got, fail, last=False)
                    self.assertLessEqual(got["swapchains"], 16, out[-2000:])

    def test_a_given_up_frame_whose_semaphore_cannot_be_replaced(self):
        # Round 5 F4: no new semaphore (and, with the fence reset refused, no new fence) for a given-up frame's slot
        # ended the game (rt_fatal). Now the slot keeps it and finishes with it first (a batch waits it, then the queue
        # is waited for); frames come back when the failures stop. Round 4's gfx_present.c ends with exit 70 in all four
        # (run by hand: work/audit notes); 0.3.9's breaks Vulkan's rules here (test_0_3_9_present_fails_these_checks).
        for fail, last in (("vkResetFences:3+,vkCreateFence:3+,vkCreateSemaphore:6+", False),
                           ("vkQueueSubmit2:3+,vkCreateSemaphore:6+", False),
                           ("vkQueueSubmit2:3x2,vkCreateSemaphore:6x3", True),
                           ("vkQueueSubmit2:3x4,vkCreateSemaphore:6x3,vkQueueWaitIdle:1x2", True)):
            for menu in (0, 1):
                with self.subTest(fail=fail, menu=menu):
                    code, out, got = run(self.exe, 120, FAIL=fail, MENU=menu)
                    self.clean(code, out, got, fail, last=last)

    def lines(self, out, *without):
        """What the log says, without the lines every start has."""
        return [ln for ln in re.findall(r"^LOG (.*?)\r?$", out, re.M)
                if not ln.startswith(("gfx: window ", "gfx: present mode", "gfx: exclusive full screen", *without))]

    def test_a_window_that_lost_its_surface_gets_a_new_one(self):
        # Up to 0.4.5 every frame from there on was skipped, without a line: a still picture while the game goes on.
        for menu in (0, 1):
            code, out, got = run(self.exe, 240, SURFACE_LOST=20, MENU=menu)
            self.clean(code, out, got, "surface lost")
            self.assertGreaterEqual(got["presented"], 237, out[-2000:])
            says = self.lines(out)
            self.assertIn("gfx: the window's surface was lost: it has a new one", says)
            self.assertTrue(any("the window's surface was lost (number 1" in ln for ln in says), says)
            self.assertLessEqual(len(says), 5, says)

    def test_a_window_that_gets_no_surface_any_more_ends_the_game_after_a_while(self):
        code, out, got = run(self.exe, 1200, SURFACE_LOST="20+")   # 19 s
        self.clean(code, out, got, "surface lost for good, for a while", last=False)
        code, out, _ = run(self.exe, 1600, SURFACE_LOST="20+")
        self.assertEqual(code, 72, out[-2000:])
        self.assertIn("FATAL gfx: the window's surface was lost, and no new one has worked for 20 s", out)
        self.assertLessEqual(len(self.lines(out)), 40, out)

    def test_failures_that_last_are_in_the_log(self):
        for what, env in (("the acquire times out", {"FAIL": "aod_fg_acquire:20+:2"}),
                          ("the acquire fails", {"FAIL": "aod_fg_acquire:20+:-13"}),
                          ("the surface does not say its size", {"FAIL": "vkGetPhysicalDeviceSurfaceCapabilitiesKHR:3+:-13",
                                                                 "RESIZE": 30})):
            with self.subTest(what):
                code, out, got = run(self.exe, 400, **env)
                self.clean(code, out, got, what, last=False)
                says = self.lines(out)
                self.assertTrue(any("no new picture" in ln for ln in says), f"{what}: {got}, {says}")
                self.assertLessEqual(len(says), 30, says)

    def test_an_acquire_that_never_works_again_gets_a_new_swapchain(self):
        # The first swapchain's images are gone for good: only a new one brings the picture back.
        code, out, got = run(self.exe, 100, FAIL="aod_fg_acquire:20x8:-13")
        self.clean(code, out, got, "eight acquires failed")
        self.assertEqual(got["swapchains"], 2, out[-2000:])
        self.assertTrue(any("no image came for eight frames" in ln for ln in self.lines(out)), out[-2000:])

    def test_a_driver_that_is_never_satisfied_costs_one_swapchain_a_second(self):
        # VK_SUBOPTIMAL_KHR at every present or acquire: 298 swapchains in 300 frames up to 0.4.5
        for call in ("aod_dlss_present", "aod_fg_acquire"):
            with self.subTest(call):
                code, out, got = run(self.exe, 300, FAIL=f"{call}:3+:{SUBOPTIMAL}")
                self.clean(code, out, got, "suboptimal for good")
                self.assertEqual(got["presented"], 300, out[-2000:])
                self.assertLessEqual(got["swapchains"], 7, out[-2000:])
        # said once, right after another: it still gets its swapchain
        code, out, got = run(self.exe, 200, FAIL=f"aod_dlss_present:10:{SUBOPTIMAL},aod_dlss_present:30:{SUBOPTIMAL}")
        self.assertEqual(got["swapchains"], 3, out[-2000:])
        self.assertEqual(sum("suboptimal" in ln for ln in self.lines(out)), 2, out[-2000:])

    def test_the_driver_s_own_exclusive_full_screen_is_forbidden_only_when_asked(self):   # GitHub #145
        for env, says, line in (({}, -1, "as the driver decides (EXCLUSIVE_FULLSCREEN=auto)" if os.name == "nt" else None),
                                ({"FULL_SCREEN_EXT": 1}, -1, "as the driver decides (EXCLUSIVE_FULLSCREEN=auto)"
                                 if os.name == "nt" else None),
                                ({"FULL_SCREEN_EXT": 1, "TOTK_EXCLUSIVE_FULLSCREEN": "off"}, 2,
                                 "the driver may not take it (EXCLUSIVE_FULLSCREEN=off)"),
                                ({"TOTK_EXCLUSIVE_FULLSCREEN": "off"}, None, "as the driver decides: it does not have "
                                 "VK_EXT_full_screen_exclusive (EXCLUSIVE_FULLSCREEN=off)")):
            with self.subTest(env):
                code, out, got = run(self.exe, 20, RESIZE=10, **env)
                self.clean(code, out, got, str(env))
                if "FULL_SCREEN_EXT" in env:
                    self.assertEqual(re.findall(r"^SWAPCHAIN full screen exclusive (-?\d+)", out, re.M), [str(says)] * 2)
                self.assertEqual(re.findall(r"^LOG gfx: exclusive full screen: (.*?)\r?$", out, re.M), [line] if line else [])

    def test_every_new_swapchain_says_why(self):
        for env, why in (({"RESIZE": 40}, "asked for"), ({"HDR_AT": 40}, "the screen's HDR was switched"),
                         ({"FAIL": f"aod_dlss_present:40:{OUT_OF_DATE}"}, "the driver called the last one out of date"),
                         ({"FAIL": "aod_dlss_present:40"}, "a present failed")):
            with self.subTest(why):
                code, out, got = run(self.exe, 100, **env)
                self.clean(code, out, got, why)
                self.assertEqual(got["swapchains"], 2, out[-2000:])
                self.assertRegex(out, rf"LOG gfx: swapchain \d+x\d+ for a window of \d+x\d+ \(was 1280x720\): {why} \(number 1,")

    def test_a_lost_device_ends_the_frames_and_its_objects_still_go(self):
        for fail in ("vkQueueSubmit2:5:-4", "aod_fg_acquire:5:-4", "vkWaitForFences:5:-4", "aod_dlss_present:5:-4",
                     "vk_device_idle:2:-4"):
            with self.subTest(fail=fail):
                code, out, got = run(self.exe, 40, FAIL=fail)
                self.clean(code, out, got, fail, last=fail.startswith("vk_device_idle"))
                self.assertEqual(got["kept"], 0, out[-2000:])

    def test_a_release_whose_wait_fails_destroys_nothing(self):
        # gfx_window_release_vk: the shutdown's wait for the device (the last one, traced after the last frame) answers
        # out of memory: every object of the window is left to the process's end, none destroyed in use.
        _, trace, _ = run(self.exe, 40, TRACE=1)
        n = [int(k) for k in re.findall(r"^CALL vk_device_idle (\d+) 40$", trace, re.M)]
        self.assertEqual(len(n), 1, trace[-2000:])
        for code_ in (-1, -2):
            with self.subTest(code=code_):
                code, out, got = run(self.exe, 40, FAIL=f"vk_device_idle:{n[0]}:{code_}")
                self.clean(code, out, got, f"vk_device_idle:{n[0]}:{code_}")
                self.assertEqual(got["kept"], 1, out[-2000:])
                self.assertIn("KEPT the device's objects", out)

    def test_the_release_as_it_was_fails_these_checks(self):
        # The window release as it was before this round: the spent semaphores went before the swapchain.
        source = (ROOT / "runtime/gfx_present.c").read_text(encoding="utf-8")
        block = re.search(r"\n        // abandon_frame's replaced semaphores, now that the device is idle and the swapchain"
                          r"[^\n]*\n(        //[^\n]*\n)*        reclaim_spent\(c\);\n", source)
        self.assertIsNotNone(block, "gfx_window_release_vk's reclaim moved: update this test")
        anchor = "            vkDestroyFence(c->device, g_fence[i], NULL);\n        }\n"
        self.assertEqual(source.count(anchor), 1, "gfx_window_release_vk's loop moved: update this test")
        old = source.replace(block[0], "\n").replace(anchor, anchor + "        reclaim_spent(c);\n")
        (self.folder / "release_before.c").write_text(old, encoding="utf-8")
        exe = build(self.folder, self.folder / "release_before.c", "release_before" + aod_toolchain.EXE)
        code, out, got = run(exe, 80, FAIL="vkQueueSubmit2:3+")
        self.assertEqual(code, 1, out[-2000:])
        self.assertIn("belongs to a swapchain still alive", out)

    def test_a_refused_srgb_copy_keeps_the_colours_steady(self):
        # An sRGB game picture goes out through a copy per frame slot (encoded_source). With one slot's copy refused
        # (video memory full) the frames went out alternately corrected and not: the colours changed at every frame.
        # Now no slot copies until every slot has its image again, and a refused one waits 120 presents (round 7 F6).
        code, out, got = run(self.exe, 400, SRGB=1, FAIL="vmaCreateImage:2x3")
        self.clean(code, out, got, "srgb copy refused")
        pattern = re.search(r"^copies ([C.]+)$", out, re.M)[1]
        self.assertRegex(pattern, r"^C\.{100,}C+$", out[-2000:])
        source = (ROOT / "runtime/gfx_present.c").read_text(encoding="utf-8")
        for a in ("    if (skip) {\n        skip--;\n        return VK_NULL_HANDLE;\n    }\n",
                  "    if (degraded) {\n        for (unsigned i = 0; i < FRAMES; i++)\n"
                  "            if (!g_encoded[i].image) return VK_NULL_HANDLE;\n        degraded = 0;\n    }\n"):
            self.assertEqual(source.count(a), 1, "encoded_source changed: update this test")
            source = source.replace(a, "")
        (self.folder / "srgb_before.c").write_text(source, encoding="utf-8")
        exe = build(self.folder, self.folder / "srgb_before.c", "srgb_before" + aod_toolchain.EXE)
        code, out, got = run(exe, 400, SRGB=1, FAIL="vmaCreateImage:2x3")
        self.assertIn("C.C.", re.search(r"^copies ([C.]+)$", out, re.M)[1], out[-2000:])

    def test_0_3_9_present_fails_these_checks(self):
        # 0.3.9's gfx_present.c, from its tag (skipped where the history is not here, as in a shallow clone)
        shown = subprocess.run(["git", "-C", str(ROOT), "show", "v0.3.9:engine/source/runtime/gfx_present.c"],
                               capture_output=True, text=True, encoding="utf-8")
        if shown.returncode:
            self.skipTest("tag v0.3.9 is not in this clone")
        (self.folder / "present_039.c").write_text(shown.stdout, encoding="utf-8")
        exe = build(self.folder, self.folder / "present_039.c", "present_039" + aod_toolchain.EXE)
        for fail, says in (("vkQueueSubmit2:3x40", "no submission will signal this fence"),
                           ("vkResetFences:3", "its fence is signalled or in use"),
                           ("aod_dlss_present:3x30", "every image of the swapchain is held"),
                           ("vkBeginCommandBuffer:3", "did not begin"),
                           ("vkEndCommandBuffer:3", "a command buffer that did not end"),
                           ("vk_device_idle:2", "a submission may still signal it"),
                           ("vkQueueSubmit2:3+,vkCreateSemaphore:6+", "no submission will signal this fence")):
            with self.subTest(fail=fail):
                code, out, got = run(exe, 80, FAIL=fail)
                self.assertEqual(code, 1, out[-2000:])
                self.assertIn(says, out)


if __name__ == "__main__":
    unittest.main()
