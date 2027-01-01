"""The prebuilt runtime: engine.py stage compiles runtime/ once into libtotkrt.a, and a player's setup links it instead of
compiling runtime/, but for the files that hold the player's game (build_game.py install_side, library_mismatch).

Measured on the developer's PC (2026-12-26): an update that changed only a runtime file set the game up in 7.4 s, with
no compile at all and a 0.6 s link; the game started and closed normally.
"""
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import build_game  # noqa: E402


class PrebuiltRuntimeTests(unittest.TestCase):
    def runtime(self, root, files):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return root

    def test_a_file_that_reads_the_players_game_compiles_per_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = self.runtime(Path(tmp), {
                "plain.c": '#include "cpu.h"\n',
                "direct.c": '#include "layout.h"\n',
                "deep.c": '#include "middle.h"\n',      # middle.h -> inner.h -> patches.h
                "middle.h": '#include "inner.h"\n',
                "inner.h": '  #  include "patches.h"\n',
                "config.c": '#include "romfs_config.h"\n',
                "romfs.c": "int x;\n",                  # INSTALL_SIDE by name
                "ui/menu.cpp": '#include "middle.h"\n',
            })
            with patch.object(build_game, "RUNTIME", rt):
                sources = [rt / n for n in ("plain.c", "direct.c", "deep.c", "config.c", "romfs.c", "ui/menu.cpp")]
                side = build_game.install_side(sources)
            self.assertEqual(side - build_game.INSTALL_SIDE, {"direct.c", "deep.c", "config.c", "menu.cpp"})
            self.assertNotIn("plain.c", side)
            self.assertIn("romfs.c", side)

    def test_the_real_runtime_keeps_the_game_out_of_the_library(self):
        sources = build_game.runtime_sources()
        side = build_game.install_side(sources)
        # The files that read the modules' layout or the RomFS configuration in 0.4.8 (the list was three names before)
        self.assertLessEqual({"frame_rate.c", "loader.c", "memory.c", "romfs_probe.c", "romfs.c", "patches.c"}, side)
        for p in sources:
            if p.name not in side:
                self.assertFalse(build_game._quoted_includes(p) & build_game.GENERATED_HEADERS, p.name)
        self.assertLess(len(side), len(sources) // 4)   # the library still holds most of runtime/

    def test_every_header_written_for_an_install_is_known(self):
        # A new generated header that GENERATED_HEADERS does not name would let its includers into the library
        written = set()
        for path in (ROOT / "recomp/gen.py", ROOT / "recomp/layout.py", ROOT / "tools/romfs_index.py",
                     ROOT / "tools/build_game.py"):
            text = path.read_text(encoding="utf-8")
            written |= set(re.findall(r"/ '([\w.]+\.h)'", text))
        self.assertTrue(written)
        written.discard("vk_mem_alloc.h")   # build_game fetches the pinned VMA header without deps: the same everywhere
        self.assertLessEqual(written, set(build_game.GENERATED_HEADERS))

    def test_a_library_from_other_sources_is_not_linked(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = self.runtime(Path(tmp) / "runtime", {"a.c": "int a;\n", "b.c": "int b;\n", "cpu.h": "// Cpu\n",
                                                          "patches.c": '#include "patches.h"\n'})
            lib = Path(tmp) / "lib" / build_game.LIB_NAME
            lib.parent.mkdir()
            lib.write_bytes(b"!<arch>\n")
            with patch.object(build_game, "RUNTIME", rt), patch.object(build_game, "_clang_version", return_value="clang 23"), \
                 patch.object(build_game, "RT_FLAGS", ["--target=x86_64-linux-gnu", "--sysroot=/stage/llvm/sysroot", "-O2"]):
                sources = build_game.runtime_sources()
                record = build_game.library_record(sources, build_game.install_side(sources))
                self.assertEqual((set(record["sources"]), set(record["headers"])), ({"a.c", "b.c"}, {"cpu.h"}))
                self.assertIn("--sysroot", record["flags"])   # its place is not part of it
                (lib.parent / build_game.LIB_RECORD).write_text(json.dumps(record))
                self.assertEqual(build_game.library_mismatch(lib), "")
                # A player's game folder has the sysroot elsewhere: still the same library
                with patch.object(build_game, "RT_FLAGS", ["--target=x86_64-linux-gnu", "--sysroot=/game/work/toolchain/llvm/sysroot", "-O2"]):
                    self.assertEqual(build_game.library_mismatch(lib), "")
                (rt / "b.c").write_text("int b = 1;\n")
                self.assertIn("other runtime sources (b.c)", build_game.library_mismatch(lib))
                (rt / "b.c").write_text("int b;\n")
                (rt / "c.c").write_text("int c;\n")
                self.assertIn("c.c", build_game.library_mismatch(lib))
                (rt / "c.c").unlink()
                # cpu.h lays out the Cpu that the library and the generated code, compiled here, share
                (rt / "third_party").mkdir(); (rt / "third_party/x.h").write_text("int x;\n")
                self.assertIn("other runtime headers (third_party/x.h)", build_game.library_mismatch(lib))
                (rt / "third_party/x.h").unlink(); cpu = (rt / "cpu.h").read_text()
                (rt / "cpu.h").write_text(cpu + "typedef struct { long long sp, x[32]; } Cpu;\n")
                self.assertIn("other runtime headers (cpu.h)", build_game.library_mismatch(lib))
                (rt / "cpu.h").write_text(cpu); self.assertEqual(build_game.library_mismatch(lib), "")
                with patch.object(build_game, "_clang_version", return_value="clang 24"):
                    self.assertEqual(build_game.library_mismatch(lib), "another compiler made it")
                with patch.object(build_game, "RT_FLAGS", ["-O1"]):
                    self.assertEqual(build_game.library_mismatch(lib), "other runtime flags")
            (lib.parent / build_game.LIB_RECORD).unlink()
            with patch.object(build_game, "RUNTIME", rt):
                self.assertIn("no readable", build_game.library_mismatch(lib))

    def test_with_the_library_only_the_install_side_compiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rt = self.runtime(root / "runtime", {"a.c": "int a;\n", "memory.c": '#include "layout.h"\n'})
            out = root / "out"; out.mkdir()
            gen = root / "gen" / "main_0000.c"; gen.parent.mkdir(); gen.write_text("int f(void){return 1;}")
            lib = root / build_game.LIB_NAME; lib.write_bytes(b"!<arch>\n")
            values = {"CLANG": root / "clang.exe", "DEPS": root / "deps", "RUNTIME": rt}
            with patch.multiple(build_game, **values):
                text, objs, exe = build_game.ninja_file(root / "gen", out, {"main": [gen]}, 2, runtime_lib=lib)
                compiled = [l for l in text.splitlines() if l.startswith("build ") and ": cc_rt " in l]
                self.assertEqual(len(compiled), 2, compiled)                     # memory.c and modules.c
                self.assertTrue(any("memory.c" in l for l in compiled) and any("modules.c" in l for l in compiled))
                self.assertFalse(any("/a.c" in l or "\\a.c" in l for l in compiled))
                link = next(l for l in text.splitlines() if l.startswith("build ") and (": link_lib " in l))
                self.assertIn(build_game.ninja_path(lib), link)
                self.assertIn("--whole-archive", text)
                text, objs, exe = build_game.ninja_file(root / "gen", out, {}, 2, make_lib=True)
                archived = [l for l in text.splitlines() if l.startswith("build ") and ": cc_rt " in l]
                self.assertEqual(len(archived), 1)
                self.assertIn("a.c", archived[0])
                self.assertEqual(exe.name, build_game.LIB_NAME)


if __name__ == "__main__":
    unittest.main()
