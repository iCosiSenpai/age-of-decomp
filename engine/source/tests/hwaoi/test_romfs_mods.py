"""Mods from a plain folder (runtime/romfs.c mods_load, GitHub #67): <mods>/<name>/romfs/<RomFS path> replaces the
game's file or adds one, the way emulators load a fan translation.

The real romfs.c and platform file run on a made-up RomFS of four small files that this test writes (romfs.bin,
romfs-index.bin, romfs_config.h); tests/hwaoi/romfs_mods_fixture.c gives them the few runtime calls they make. No game
and no game data.
"""
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
FILES = {   # RomFS path -> bytes, the made-up game's files
    "Font/Font.bfarc": b"font-original",
    "Mals/JPja.Product.sarc.zs": b"text-original-ja",
    "Mals/USen.Product.sarc.zs": b"text-original-en",
    "UI/Layout.zs": b"layout-original",
}


def compiler():
    named = os.environ.get("AOD_TEST_CC")
    if named:
        return named
    own = ROOT.parent.parent / ".cache/toolchain/windows/llvm/bin/clang.exe"   # the project's toolchain (Windows)
    return str(own) if os.name == "nt" and own.exists() else shutil.which("clang")


def write_romfs(folder: Path, build: Path):
    """romfs.bin in folder; romfs-index.bin and romfs_config.h in build (tools/romfs_index.py's layout)."""
    image, rows, strings = bytearray(), bytearray(), bytearray()
    for path in sorted(FILES, key=str.encode):
        name = path.encode()
        rows += struct.pack("<QQII", len(image), len(FILES[path]), len(strings), len(name) + 1)
        strings += name + b"\0"
        image += FILES[path]
    index = struct.pack("<8sQQ", b"TOTKRFS1", len(FILES), 24 + len(rows)) + bytes(rows) + bytes(strings)
    (folder / "romfs.bin").write_bytes(image)
    (build / "romfs-index.bin").write_bytes(index)
    (build / "romfs_config.h").write_text(
        "#pragma once\n"
        f"#define ROMFS_IMAGE_SIZE {len(image)}ull\n"
        f'#define ROMFS_IMAGE_SHA256 "{hashlib.sha256(image).hexdigest()}"\n'
        f'#define ROMFS_INDEX_SHA256 "{hashlib.sha256(index).hexdigest()}"\n'
        f"#define ROMFS_FILE_COUNT {len(FILES)}ull\n")


class RomfsMods(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-romfs-mods-")
        top = Path(cls.tmp.name)
        cls.romfs = top / "romfs"
        cls.build = top / "build"
        cls.romfs.mkdir()
        cls.build.mkdir()
        write_romfs(cls.romfs, cls.build)
        cls.exe = top / ("fixture.exe" if os.name == "nt" else "fixture")
        cc = compiler()
        if not cc:
            raise RuntimeError("Set AOD_TEST_CC to clang")
        windows = os.name == "nt"
        platform = RUNTIME / "platform" / ("win32.c" if windows else "linux.c")
        if not windows:
            # linux.c sets the clipboard through SDL, which the test neither needs nor has (CI's engine-tests): an
            # inline stand-in in the build folder, which comes first on the include path
            (cls.build / "SDL3").mkdir()
            (cls.build / "SDL3" / "SDL_clipboard.h").write_text(
                "#include <stdbool.h>\n"
                "static inline bool SDL_SetClipboardText(const char *text) { (void)text; return false; }\n")
        libraries = (["-lbcrypt", "-lpdh", "-lpsapi", "-lrstrtmgr", "-lshell32", "-lwinmm"] if windows
                     else ["-ldl", "-pthread"])
        subprocess.run([cc, "-std=gnu11", "-O1", "-Wall", "-Wextra", "-ffunction-sections", "-fdata-sections",
                        *(["-D_WIN32_WINNT=0x0A00"] if windows else []),
                        "-I", str(cls.build), "-I", str(RUNTIME), str(RUNTIME / "romfs.c"), str(RUNTIME / "sha256.c"),
                        str(platform), str(RUNTIME / "platform/common.c"), str(ROOT / "tests/hwaoi/romfs_mods_fixture.c"),
                        "-Wl,--gc-sections",
                        *libraries, "-o", str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="aod-game-")
        self.game = Path(self.dir.name)
        # The game's program, and so romfs-index.bin, is in <game>/work/build/hwaoi196608: mods are in <game>/mods
        self.bin = self.game / "work" / "build" / "hwaoi196608"
        self.bin.mkdir(parents=True)
        shutil.copy(self.build / "romfs-index.bin", self.bin)
        self.mods = self.game / "mods"

    def tearDown(self):
        self.dir.cleanup()

    def put(self, mod, path, data):
        file = self.mods / mod / "romfs" / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)

    def run_fixture(self, *paths, **env):
        environ = {k: v for k, v in os.environ.items() if not k.startswith(("TOTK_", "HWAOI_", "DKB_"))}
        environ.update(FIXTURE_ROMFS=str(self.romfs), FIXTURE_PROFILE=str(self.game / "profile"),
                       TOTK_ROMFS_INDEX=str(self.bin / "romfs-index.bin"), **env)
        done = subprocess.run([str(self.exe), *paths], env=environ, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        answers = {}
        for line in lines:
            words = line.split(" ", 3)
            if words[0] in ("file", "missing", "dir"):
                answers[words[1]] = words[0] if words[0] == "dir" else (words[0], *words[2:])
        overlays = next(int(line.split()[1]) for line in lines if line.startswith("overlays "))
        log = [line[len("[host] mods: "):] for line in lines if line.startswith("[host] mods: ")]
        return overlays, answers, log

    def test_without_a_mods_folder_the_game_reads_its_own_files(self):
        overlays, answers, log = self.run_fixture("Mals/USen.Product.sarc.zs")
        self.assertEqual(overlays, 0)
        self.assertEqual(answers["Mals/USen.Product.sarc.zs"], ("file", "16", "text-original-en"))
        self.assertTrue(any("is not there" in line for line in log), log)

    def test_a_mod_replaces_and_adds_files(self):
        self.put("Italian translation", "Mals/USen.Product.sarc.zs", b"testo-italiano")
        self.put("Italian translation", "Mals/ITit.Product.sarc.zs", b"added-in-a-folder-the-game-has")
        self.put("Italian translation", "Extra/Deeper/new.bin", b"added-with-its-folders")
        overlays, answers, log = self.run_fixture("Mals/USen.Product.sarc.zs", "Mals/ITit.Product.sarc.zs",
                                                  "Extra/Deeper/new.bin", "Extra", "Extra/Deeper",
                                                  "Mals/JPja.Product.sarc.zs")
        self.assertEqual(overlays, 3)
        self.assertEqual(answers["Mals/USen.Product.sarc.zs"], ("file", "14", "testo-italiano"))
        self.assertEqual(answers["Mals/ITit.Product.sarc.zs"], ("file", "30", "added-in-a-folder-the-game-has"))
        self.assertEqual(answers["Extra/Deeper/new.bin"], ("file", "22", "added-with-its-folders"))
        self.assertEqual(answers["Extra"], "dir")
        self.assertEqual(answers["Extra/Deeper"], "dir")
        self.assertEqual(answers["Mals/JPja.Product.sarc.zs"], ("file", "16", "text-original-ja"))
        self.assertIn('"Italian translation": 3 files (1 replace the game\'s, 2 added, 0.0 MiB), 0 left out', log)

    def test_the_first_mod_in_name_order_keeps_a_file_two_mods_replace(self):
        self.put("b-second", "UI/Layout.zs", b"second")
        self.put("a-first", "UI/Layout.zs", b"first")
        self.put("b-second", "Font/Font.bfarc", b"font-from-b")
        overlays, answers, log = self.run_fixture("UI/Layout.zs", "Font/Font.bfarc")
        self.assertEqual(overlays, 2)
        self.assertEqual(answers["UI/Layout.zs"], ("file", "5", "first"))
        self.assertEqual(answers["Font/Font.bfarc"], ("file", "11", "font-from-b"))
        self.assertTrue(any("UI/Layout.zs is already replaced" in line for line in log), log)

    def test_folders_that_are_not_mods_are_left_out(self):
        (self.mods / "readme-only").mkdir(parents=True)
        (self.mods / "readme-only" / "README.txt").write_text("not a mod")
        self.put(".hidden", "UI/Layout.zs", b"hidden")
        (self.mods / "loose-file.txt").write_text("a file, not a folder")
        overlays, answers, log = self.run_fixture("UI/Layout.zs")
        self.assertEqual(overlays, 0)
        self.assertEqual(answers["UI/Layout.zs"], ("file", "15", "layout-original"))
        self.assertTrue(any('"readme-only" has no romfs folder' in line for line in log), log)
        self.assertIn(f"0 of 0 mods in {self.bin}/../../../mods loaded", log)

    def test_mods_copied_from_an_emulator_load_too(self):
        self.put("04003F40232DE000/Translation", "Mals/USen.Product.sarc.zs", b"from-an-emulator")
        file = self.mods / "Buttons" / "RomFS" / "UI" / "Layout.zs"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"buttons")
        (self.mods / "Buttons" / "exefs").mkdir()
        overlays, answers, log = self.run_fixture("Mals/USen.Product.sarc.zs", "UI/Layout.zs")
        self.assertEqual(overlays, 2)
        self.assertEqual(answers["Mals/USen.Product.sarc.zs"], ("file", "16", "from-an-emulator"))
        self.assertEqual(answers["UI/Layout.zs"], ("file", "7", "buttons"))
        self.assertTrue(any('"04003F40232DE000/Translation": 1 files' in line for line in log), log)
        self.assertTrue(any('"Buttons" also has an exefs folder, which is not loaded' in line for line in log), log)
        self.assertIn(f"2 of 2 mods in {self.bin}/../../../mods loaded", log)

    def test_mods_dir_names_another_folder_or_turns_mods_off(self):
        self.put("on", "UI/Layout.zs", b"modded")
        other = self.game / "elsewhere"
        shutil.copytree(self.mods, other)
        shutil.rmtree(self.mods)
        _, answers, _ = self.run_fixture("UI/Layout.zs", TOTK_MODS_DIR=str(other))
        self.assertEqual(answers["UI/Layout.zs"], ("file", "6", "modded"))
        overlays, answers, log = self.run_fixture("UI/Layout.zs", TOTK_MODS_DIR="0")
        self.assertEqual((overlays, answers["UI/Layout.zs"]), (0, ("file", "15", "layout-original")))
        self.assertIn("off (MODS_DIR = 0)", log)

    @unittest.skipIf(os.name == "nt", "a folder link that loops needs symlink rights on Windows")
    def test_a_folder_link_that_loops_ends(self):
        self.put("looped", "UI/Layout.zs", b"looped")
        os.symlink(".", self.mods / "looped" / "romfs" / "UI" / "again")
        overlays, answers, log = self.run_fixture("UI/Layout.zs")
        self.assertEqual(answers["UI/Layout.zs"], ("file", "6", "looped"))
        self.assertGreaterEqual(overlays, 1)   # UI/again/Layout.zs, UI/again/again/Layout.zs ... are added files
        self.assertTrue(any("folders deep, left out" in line for line in log), log)


if __name__ == "__main__":
    unittest.main()
