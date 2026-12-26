"""Memory-aware concurrency and real incremental compiler/dependency invalidation."""
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import build_game
sys.path.insert(0, str(ROOT / "recomp"))
import layout
import gen


class BuildSpeedTests(unittest.TestCase):
    def test_worker_budget_and_layout_mtimes(self):
        self.assertEqual(build_game.compile_jobs(0, 24, 20 << 30), 21)   # 24 processors, all but one in eight
        self.assertEqual(build_game.compile_jobs(0, 20, 60 << 30), 18)
        self.assertEqual([build_game.hostmem.build_threads(n) for n in (1, 2, 4, 8, 16, 20, 64)], [1, 1, 3, 7, 14, 18, 56])
        self.assertEqual(build_game.compile_jobs(0, 24, 5 << 30), 4)
        self.assertEqual(build_game.compile_jobs(8, 24, 2 << 30), 1)
        self.assertEqual(build_game.compile_jobs(2, 24, 20 << 30), 2)
        self.assertEqual(build_game.compile_jobs(0, 1, 20 << 30), 1)
        with self.assertRaises(ValueError):
            build_game.compile_jobs(-1, 24, 20 << 30)
        with self.assertRaises(ValueError):
            gen.pick_jobs(-1)
        with patch.object(gen.os, "cpu_count", return_value=24), patch.object(gen.hostmem, "available_ram", return_value=12 << 30), \
             patch.object(gen.hostmem, "available_commit", return_value=20 << 30):
            self.assertEqual(gen.pick_jobs(0)[0], 6)
            self.assertEqual(gen.pick_jobs(2)[0], 2)
        with patch.object(gen.hostmem, "available_ram", return_value=20 << 30), \
             patch.object(gen.hostmem, "available_commit", return_value=2 << 30):
            self.assertEqual(gen.pick_jobs(8)[0], 1)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp); mods = [("main", 0x100000, 4096)]
            layout.write(mods, out); old = (out / "layout.h").stat().st_mtime_ns
            layout.write(mods, out); self.assertEqual((out / "layout.h").stat().st_mtime_ns, old)
            layout.write([("main", 0x200000, 4096)], out)
            self.assertIn("0x200000", (out / "layout.h").read_text())

    def test_a_manifest_with_a_torn_line_counts_it_as_absent(self):
        # A setup stopped (or a PC that lost its power) while the list was written: up to 0.4.5 every later setup
        # ended in "not enough values to unpack" there
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "obj" / build_game.MANIFEST; man = {"main/a b.o": ("a" * 64, 12, 34), "main/c.o": ("b" * 64, 5, 6)}
            build_game.write_manifest(path, man)
            self.assertEqual(build_game.read_manifest(path), man)
            whole = path.read_text(encoding="utf-8").splitlines()[0]
            for torn in ("b" * 64 + " 5", "b" * 64, "", "\0" * 90, "b" * 64 + " 5 x main/c.o", "\ufffd" * 5):
                path.write_text(whole + "\n" + torn, encoding="utf-8")
                self.assertEqual(build_game.read_manifest(path), {"main/a b.o": ("a" * 64, 12, 34)}, repr(torn[-20:]))
            path.write_bytes(whole.encode() + b"\n\xff\xfe\x00")
            self.assertEqual(len(build_game.read_manifest(path)), 1)
            with patch.object(build_game.os, "fsync", side_effect=OSError("power")), self.assertRaises(OSError):
                build_game.write_manifest(path, man)
            self.assertEqual(len(build_game.read_manifest(path)), 1, "the old list until the new one is on the disk")

    def test_a_command_line_takes_every_folder_name(self):
        # Ninja hands a command to /bin/sh on Linux and to the program itself on Windows
        folders = ("/tmp/AoD/game", "/tmp/My Games/game", "/tmp/Games(new)/game", "/tmp/Tom's/game", "/tmp/R&D/game",
                   "/tmp/a;b/game", "/tmp/My $HOME Games/game", "/tmp/gioco è/game", "/tmp/50% off/game")
        for folder in folders:
            with patch.object(build_game, "WIN", False):
                line = build_game.cmd_arg(folder + "/clang").replace("$$", "$")   # Ninja's own unescaping
            self.assertEqual(shlex.split(line), [folder + "/clang"], folder)
            with patch.object(build_game, "WIN", True):
                line = build_game.cmd_arg(folder + "/clang").replace("$$", "$")
            self.assertEqual(line, f'"{folder}/clang"' if " " in folder else folder + "/clang")
        if os.name != "nt":
            for folder in folders:
                line = build_game.cmd_arg(folder + "/clang").replace("$$", "$")
                said = subprocess.run(["/bin/sh", "-c", "printf '<%s>' " + line + " -c a.c"], capture_output=True, text=True)
                self.assertEqual(said.stdout, f"<{folder}/clang><-c><a.c>", said.stderr)

    def test_a_huge_unit_compiles_with_the_slow_passes_turned_down(self):
        # main_0163.c of 1.0.3 is one game function of 100,473 lines: 278 s at plain -O1, 107 s with these flags
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); out = root / "out"; out.mkdir()
            big, small = root / "big.c", root / "small.c"
            big.write_bytes(b"/*" + b" " * (4 << 20) + b"*/ int big(void){return 1;}")
            small.write_text("int small(void){return 2;}")
            values = {"CLANG": root / "clang.exe", "DEPS": root / "deps"}
            with patch.multiple(build_game, **values), patch.object(build_game, "runtime_sources", side_effect=lambda *args: []):
                text, _, _ = build_game.ninja_file(root, out, {"main": [big, small]}, 2)
            lines = text.splitlines()
            at = next(i for i, l in enumerate(lines) if l.startswith("build ") and "big.o" in l)
            self.assertEqual(lines[at + 1], "  pool = large_gen")
            self.assertEqual(lines[at + 2], "  genflags = $genflags " + " ".join(build_game.LARGE_UNIT_FLAGS))
            at = next(i for i, l in enumerate(lines) if l.startswith("build ") and "small.o" in l)
            self.assertEqual(lines[at + 1], "  pool = gen")
            self.assertFalse(lines[at + 2].startswith("  genflags"))

    def test_game_code_objects_take_the_compiler_stamp_alone(self):
        # New deps/ (SDL, Vulkan headers, VMA, zstd) recompile the runtime, not the 365 objects of the game code
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); out = root / "out"; out.mkdir()
            gen = root / "main_0000.c"; gen.write_text("int f(void){return 1;}")
            rt = root / "runtime.c"; rt.write_text("int g(void){return 2;}")
            wide, narrow = root / "identity.json", root / "compiler.json"
            values = {"CLANG": root / "clang.exe", "DEPS": root / "deps"}
            with patch.multiple(build_game, **values), patch.object(build_game, "runtime_sources", side_effect=lambda *args: [rt]):
                text, _, _ = build_game.ninja_file(root, out, {"main": [gen]}, 2, toolchain_stamp=wide, compiler_stamp=narrow)
                lines = text.splitlines()
                game = next(l for l in lines if l.startswith("build ") and ": cc_gen " in l)
                runtime = next(l for l in lines if l.startswith("build ") and ": cc_rt " in l)
                self.assertTrue(game.endswith("| " + build_game.ninja_path(narrow)), game)
                self.assertTrue(runtime.endswith("| " + build_game.ninja_path(wide)), runtime)
                # Without a compiler stamp (an older caller) both take the one stamp, as before
                text, _, _ = build_game.ninja_file(root, out, {"main": [gen]}, 2, toolchain_stamp=wide)
                game = next(l for l in text.splitlines() if l.startswith("build ") and ": cc_gen " in l)
                self.assertTrue(game.endswith("| " + build_game.ninja_path(wide)), game)

    @unittest.skipUnless(os.name == "nt" and aod_toolchain.CLANG.is_file(), "Windows Clang/Ninja")
    def test_ninja_noop_parallelism_and_compiler_stamp(self):
        with tempfile.TemporaryDirectory(prefix="hwaoi-build speed-") as tmp:
            root = Path(tmp); out = root / "out"; out.mkdir()
            a = root / "a.c"; b = root / "b.c"; stamp = root / "compiler identity.json"
            a.write_text("int a(void){return 1;}"); b.write_text("int b(void){return 2;}"); stamp.write_text("one")
            (out / "modules.c").write_text("int a(void);int b(void);int main(void){return a()+b()!=3;}")
            values = {"CLANG": aod_toolchain.CLANG, "DEPS": aod_toolchain.DEPS,
                      "WINDRES": aod_toolchain.CLANG.parent / "llvm-windres.exe"}   # game_icon.rc
            with patch.multiple(build_game, **values), patch.object(build_game, "runtime_sources", side_effect=lambda *args: []):
                def generate(jobs):
                    text, objs, exe = build_game.ninja_file(root, out, {"main": [a, b]}, jobs, toolchain_stamp=stamp)
                    (root / "build.ninja").write_text(text)
                    self.assertEqual([p.name for p in objs["main"]], ["a.o", "b.o"])
                    return exe
                exe = generate(2)
                def run():
                    result = subprocess.run([str(aod_toolchain.NINJA), "-f", str(root / "build.ninja"), "-j", "2"],
                                            cwd=ROOT, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    return result.stdout
                self.assertEqual(run().count("CC "), 3)
                self.assertEqual(subprocess.run([str(exe)], timeout=5).returncode, 0)
                generate(1); self.assertIn("no work to do", run())
                stamp.write_text("two"); self.assertEqual(run().count("CC "), 3)
                self.assertIn("no work to do", run())
                # Large compile units get their own one-job pool; link order is unchanged.
                with a.open("ab") as stream:
                    stream.truncate(5 << 20)
                text, objs, _ = build_game.ninja_file(root, out, {"main": [b, a]}, 4)
                self.assertIn("pool large_gen\n  depth = 1", text)
                self.assertLess(text.index(": cc_gen " + build_game.ninja_path(a)), text.index(": cc_gen " + build_game.ninja_path(b)))
                self.assertEqual([p.name for p in objs["main"]], ["b.o", "a.o"])


if __name__ == "__main__":
    unittest.main()
