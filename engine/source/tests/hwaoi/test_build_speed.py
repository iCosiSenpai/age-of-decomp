"""Memory-aware concurrency and real incremental compiler/dependency invalidation."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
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

NINJA = aod_toolchain.NINJA if os.name == "nt" else Path(shutil.which("ninja") or "/usr/bin/ninja")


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

    def test_a_new_object_is_recorded_only_when_it_is_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp); folder = out / "obj" / "main"; folder.mkdir(parents=True)
            good = {"coff.o": b"\x64\x86\x0a\0", "big.o": b"\0\0\xff\xff\x02\0\x64\x86", "elf.o": b"\x7fELF\x02\x01"}
            bad = {"zeros.o": bytes(4096), "empty.o": b"", "short.o": b"\x64", "text.o": b"// a.c"}
            for name, data in {**good, **bad}.items():
                (folder / name).write_bytes(data)
            man = {}
            verified, damaged, _ = build_game.check_objects(out, sorted(folder.iterdir()), man, True)
            self.assertEqual((verified, sorted(p.name for p in damaged)), (3, sorted(bad)))
            self.assertEqual(sorted(man), sorted("main/" + name for name in good))

    @unittest.skipUnless(os.name == "nt" and aod_toolchain.CLANG.is_file(), "Windows Clang/Ninja")
    def test_an_object_that_lost_its_bytes_is_compiled_again(self):
        # The power went while the game compiled: the object has its name, size and time but zeros for its bytes, Ninja's
        # log has it as built, and objects.sha256, written when the compile ends, does not know it yet
        with tempfile.TemporaryDirectory(prefix="hwaoi-lost object-") as tmp:
            root = Path(tmp); out = root / "out"; out.mkdir()
            a = root / "a.c"; a.write_text("int a(void){return 1;}")
            (out / "modules.c").write_text("int a(void);int main(void){return a()!=1;}")
            icon = root / "game.ico"   # one pixel: the .rc's object is made by llvm-windres, not by clang
            image = struct.pack("<IiiHHIIiiII", 40, 1, 2, 1, 32, 0, 8, 0, 0, 0, 0) + bytes(8)
            icon.write_bytes(struct.pack("<HHH4BHHII", 0, 1, 1, 1, 1, 0, 0, 1, 32, len(image), 22) + image)
            values = {"CLANG": aod_toolchain.CLANG, "DEPS": aod_toolchain.DEPS, "ICON": icon,
                      "WINDRES": aod_toolchain.CLANG.parent / "llvm-windres.exe"}
            with patch.multiple(build_game, **values), patch.object(build_game, "runtime_sources", side_effect=lambda *args: []):
                text, objs, exe = build_game.ninja_file(root, out, {"main": [a]}, 2)
            (out / "build.ninja").write_text(text)
            base = [str(aod_toolchain.NINJA), "-f", str(out / "build.ninja")]; env = dict(os.environ)
            def ninja(target):
                return subprocess.run([*base, target], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(ninja("objects").returncode, 0)
            every = [o for v in objs.values() for o in v]; whole = {o: o.read_bytes() for o in every}
            self.assertEqual(sorted(o.name for o in every), ["a.o", "game_icon.o", "modules.o"])
            for o in every:
                st = o.stat(); o.write_bytes(bytes(st.st_size)); os.utime(o, ns=(st.st_atime_ns, st.st_mtime_ns))
            self.assertIn("no work to do", ninja("objects").stdout)
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                build_game.verify_objects(out, objs, False, out, None, base, env)
            self.assertIn("recompiled because damaged: 3", said.getvalue())
            for o in every:   # the same but for COFF's time stamp, bytes 4 to 8
                self.assertEqual((o.read_bytes()[:4], o.read_bytes()[8:]), (whole[o][:4], whole[o][8:]), o.name)
            man = build_game.read_manifest(out / "obj" / build_game.MANIFEST)
            self.assertEqual({k: v[0] for k, v in man.items()},
                             {o.relative_to(out / "obj").as_posix(): build_game.file_sha256(o) for o in every})
            self.assertEqual(ninja(build_game.flag_path(exe)).returncode, 0)
            self.assertEqual(subprocess.run([str(exe)], timeout=5).returncode, 0)
            # The next build compiles nothing and finds every object as recorded
            with contextlib.redirect_stdout(said):
                build_game.verify_objects(out, objs, False, out, None, base, env)
            self.assertIn("objects verified: 3, recompiled because damaged: 0", said.getvalue())

    def small_build(self, root, text):
        """A build of a.c (which reads a.h, `text`), b.h and modules.c under root, as build_game.main sets it up."""
        out = root / "out"; out.mkdir()
        (root / "a.h").write_text(text); (root / "b.h").write_text("#define B 0\n")
        (root / "a.c").write_text('#include "a.h"\n#include "b.h"\nint a(void){return A+B;}\n')
        (out / "modules.c").write_text("int a(void);int main(void){return a();}\n")
        values = {"CLANG": aod_toolchain.GPU_CC, "DEPS": aod_toolchain.DEPS, "ICON": None, "LINK_LIBS": [], "LLVM_LINK_LIBS": [],
                  "LINK_FLAGS": []}
        with patch.multiple(build_game, **values), patch.object(build_game, "runtime_sources", side_effect=lambda *args: []):
            ninja, objs, exe = build_game.ninja_file(root, out, {"main": [root / "a.c"]}, 2)
        (out / "build.ninja").write_text(ninja)
        base, env = [str(NINJA), "-f", str(out / "build.ninja")], dict(os.environ)
        objects = [o for v in objs.values() for o in v]
        def setup():
            """What main() does from the compile to the link, and the record hwaoi.py writes; Ninja's words."""
            late = build_game.clock_went_back(out, objects + [exe], [root])
            said = subprocess.run([*base, "objects"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60).stdout
            self.assertEqual(build_game.link_program(out, exe, base, env)[0], 0)
            (out / build_game.BUILD_RECORD).write_text(json.dumps({"sha256": build_game.file_sha256(exe)}))
            return late, said
        return out, exe, objects, setup, base

    @unittest.skipUnless(aod_toolchain.GPU_CC.is_file() and NINJA.is_file(), "Clang and Ninja")
    def test_a_program_that_lost_its_bytes_is_linked_again(self):
        # The power went, or the PC hung, soon after the link: the program has its name, size and time but zeros for its
        # bytes. Ninja had nothing to do, the setup said it was complete, and the game never started
        with tempfile.TemporaryDirectory(prefix="hwaoi-lost program-") as tmp:
            out, exe, _, setup, _ = self.small_build(Path(tmp), "#define A 5\n")
            def runs():
                return subprocess.run([str(exe)], timeout=5).returncode
            setup(); self.assertEqual(runs(), 5)
            st = exe.stat(); setup()   # whole: not linked again
            self.assertEqual(exe.stat().st_mtime_ns, st.st_mtime_ns)
            with exe.open("r+b") as f:
                f.seek(st.st_size // 2); f.write(bytes(st.st_size - st.st_size // 2))
            os.utime(exe, ns=(st.st_atime_ns, st.st_mtime_ns))
            setup(); self.assertEqual(runs(), 5)
            for torn in (None, b"", bytes(90), b"[]"):   # the link finished, and nothing wrote or kept its record
                record = out / build_game.BUILD_RECORD
                record.unlink() if torn is None else record.write_bytes(torn)
                exe.write_bytes(bytes(st.st_size)); setup(); self.assertEqual(runs(), 5, torn)

    @unittest.skipUnless(aod_toolchain.GPU_CC.is_file() and NINJA.is_file(), "Clang and Ninja")
    def test_a_build_made_while_the_clock_was_ahead_does_not_keep_old_code(self):
        # A PC that also runs Linux shows its clock hours ahead in Windows until it is set. What an update changed was
        # older than the objects made then: nothing was compiled or linked, and the setup said it was complete
        with tempfile.TemporaryDirectory(prefix="hwaoi-clock ahead-") as tmp:
            root = Path(tmp); out, exe, objects, setup, base = self.small_build(root, "#define A 5\n")
            self.assertEqual(setup()[0], 0)
            hours = 5 * 3600 * 10**9   # everything above happened five hours from now, in Ninja's two logs too
            ticks = hours // (100 if os.name == "nt" else 1)
            for p in (*root.glob("*.?"), out / "modules.c", *objects, exe):
                st = p.stat(); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + hours))
            log = out / ".ninja_log"; lines = [l.split("\t") for l in log.read_text().splitlines()]
            log.write_text("\n".join("\t".join([*l[:2], str(int(l[2]) + ticks), *l[3:]] if len(l) > 4 else l)
                                     for l in lines) + "\n")
            deps = out / ".ninja_deps"; data = bytearray(deps.read_bytes()); at = data.index(b"\n") + 5
            while at < len(data):   # a record's size, its top bit set for an object's: the object, its time, its inputs
                size = struct.unpack_from("<I", data, at)[0]
                if size >> 31:
                    struct.pack_into("<Q", data, at + 8, struct.unpack_from("<Q", data, at + 8)[0] + ticks)
                at += 4 + (size & 0x7FFFFFFF)
            deps.write_bytes(data)
            (root / "a.h").write_text("#define A 7\n")
            self.assertIn("no work to do", subprocess.run(base, cwd=ROOT, capture_output=True, text=True, timeout=60).stdout)
            self.assertEqual(setup()[0], 3)   # both objects and the program
            self.assertEqual(subprocess.run([str(exe)], timeout=5).returncode, 7)
            late, said = setup()   # b.h, unchanged and hours ahead too, does not keep the objects out of date
            self.assertEqual(late, 0); self.assertIn("no work to do", said)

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
