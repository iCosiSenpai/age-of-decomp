"""The player's save, whatever ends the game or stands in its way (runtime/fs_host.c, sections "save transactions", "notes"
and "commits"). No game and no player's file: a save is a file whose bytes all are its number.

SaveModelTests runs the real fs_host.c on a disk in memory (save_model_fixture.c): an end of the process or of the PC
before every single operation of a save and of the start after it, files held by other programs, a full disk, a window
closed in the middle of a save, a copy of the profile folder put back over a save that waits, what older versions left, and
thousands of random sessions. With 0.4.5's fs_host.c all of them but the first give wrong saves.
SaveDiskTests runs it with this system's platform file on a real disk (save_disk_fixture.c).
"""
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
CC = aod_toolchain.GPU_CC
EXE = aod_toolchain.EXE
FLAGS = ["-std=gnu11", "-O2", "-Wall", "-Wno-unused-function", "-march=x86-64-v3"] + (
    ["-D_WIN32_WINNT=0x0A00"] if aod_toolchain.WINDOWS else ["-D_GNU_SOURCE"])
SAVE = "save/00000000000011110000000000002222"


def function(source, signature):
    start = source.index(signature)
    at, depth = source.index("{", start) + 1, 1
    while depth:
        depth += (source[at] == "{") - (source[at] == "}")
        at += 1
    return source[start:at]


def build(folder, fixture, *more):
    exe = folder / (Path(fixture).stem + EXE)
    r = subprocess.run([str(CC), *FLAGS, *aod_toolchain.platform_include(folder / "include"), "-I", str(folder), "-I", str(RUNTIME),
                        str(ROOT / "tests/hwaoi" / fixture), str(RUNTIME / "save_identity.c"), str(RUNTIME / "sha256.c"),
                        str(RUNTIME / "ui_text.c"), *more, "-o", str(exe)], capture_output=True, text=True, timeout=180)
    if r.returncode:
        raise AssertionError((r.stdout + r.stderr)[:4000])
    return exe


@unittest.skipUnless(CC.is_file(), "clang required")
class SaveModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-save-model-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.exe = build(Path(cls.tmp.name), "save_model_fixture.c")

    def scenario(self, name, *args):
        r = subprocess.run([str(self.exe), name, *args], capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        self.assertRegex(r.stdout, r"(?m)^[1-9]\d* checks, 0 wrong$")
        return r.stdout

    def test_an_end_before_any_operation_leaves_a_whole_save(self):
        out = self.scenario("ends")
        self.assertGreater(int(re.search(r"ends: (\d+) ends", out).group(1)), 10000)

    def test_files_held_by_another_program(self):
        self.scenario("holds")

    def test_a_full_disk(self):
        self.scenario("full")

    def test_a_refused_write_and_the_save_after_it(self):
        self.scenario("torn", "1500")

    def test_saves_that_failed_on_each_other(self):
        self.scenario("chain")

    def test_a_window_closed_while_the_game_saves(self):
        self.scenario("closing", "1500")

    def test_a_copy_put_back_over_a_save_that_waits(self):
        self.scenario("copies")

    def test_what_older_versions_left(self):
        self.scenario("leftovers")

    def test_random_sessions(self):
        self.scenario("random", "1500")


class Held:
    """A program that has a file open for reading and lets others read, write and delete it: a virus scanner, a sync client."""
    def __init__(self, path, share=7):
        import ctypes
        from ctypes import wintypes
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.CreateFileW.restype = wintypes.HANDLE
        self.k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.h = self.k.CreateFileW(str(path), 0x80000000, share, None, 3, 0x80, None)
        assert self.h not in (None, wintypes.HANDLE(-1).value), path

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.k.CloseHandle(self.h)


@unittest.skipUnless(CC.is_file(), "clang required")
class SaveDiskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-save-disk-")
        cls.addClassCleanup(cls.tmp.cleanup)
        folder = Path(cls.tmp.name)
        (folder / "fatal.inc").write_text(function((RUNTIME / "dispatch.c").read_text(encoding="utf-8"), "void rt_fatal(") + "\n",
                                          encoding="utf-8")
        cls.exe = build(folder, "save_disk_fixture.c", str(RUNTIME / "platform" / aod_toolchain.PLATFORM_C),
                        str(RUNTIME / "platform/common.c"), *aod_toolchain.PLATFORM_LIBS)

    def setUp(self):
        self.profile = Path(self.tmp.name) / f"profile-{self._testMethodName[:40]}"
        self.addCleanup(shutil.rmtree, self.profile, True)

    def run_game(self, *args, code=0):
        r = subprocess.run([str(self.exe), args[0], str(self.profile), *map(str, args[1:])], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(r.returncode, code, r.stdout[-3000:])
        return r.stdout

    def found(self):
        return int(re.search(r"^FOUND (-?\d+)$", self.run_game("look"), re.M).group(1))

    def play(self, *numbers):
        p = subprocess.Popen([str(self.exe), "play", str(self.profile), *map(str, numbers)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        self.addCleanup(lambda: (p.kill(), p.communicate()) if p.poll() is None else None)
        self.until(p, "PLAYING")
        return p

    def until(self, p, line):
        seen = []
        for text in p.stdout:
            seen.append(text)
            if text.startswith(line):
                return "".join(seen)
        self.fail(f"the game ended before {line!r}: {''.join(seen)[-2000:]}")

    def say(self, p, *lines):
        out = ""
        for line in lines:
            p.stdin.write(line + "\n")
            p.stdin.flush()
            if line in ("close", "kill"):
                out += p.communicate(timeout=60)[0]
            else:
                out += self.until(p, "DID " + line)
        return out

    def test_the_runtimes_own_check_of_the_storage(self):
        r = subprocess.run([str(self.exe), "probe"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        self.assertIn("probe-storage: passed", r.stdout)

    def test_a_kill_at_any_moment_leaves_the_newest_save(self):
        self.run_game("save", 1)
        dice = random.Random(20261223)
        last = 1
        for _ in range(12):
            p = subprocess.Popen([str(self.exe), "loop", str(self.profile), str(last)], stdout=subprocess.PIPE, text=True,
                                 encoding="utf-8", errors="replace")
            time.sleep(0.05 + dice.random() * 0.25)
            p.kill()
            done = re.findall(r"^DISK (\d+)$", p.communicate()[0], re.M)
            found = self.found()
            last = int(done[-1]) if done else last
            self.assertIn(found, (last, last % 250 + 1), "neither the last save on the disk nor the one being written")
            last = found

    def test_an_error_that_ends_the_game_waits_for_its_save(self):
        self.run_game("save", 1)
        out = self.run_game("fatal", 2, code=70)
        self.assertIn("the save that was being written is complete", out)
        self.assertEqual(self.found(), 2, "the next start has the save from before the one the game had made")

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to rename a folder with an open file in it")
    def test_a_copy_put_back_over_a_save_that_waits(self):
        def session():   # save 2 waits: another program has the committed save open all the while
            shutil.rmtree(self.profile, True)
            self.run_game("save", 1)
            copy = Path(self.tmp.name) / "copy"
            shutil.rmtree(copy, True)
            shutil.copytree(self.profile, copy)
            with Held(self.profile / SAVE / "DATA.BIN"):
                out = self.run_game("save", 2)
            self.assertRegex(out, r"cannot be replaced \(\S+ .*\d+\)")
            self.assertTrue((self.profile / "save-tx/ready-0000000001/DATA.BIN").is_file())
            return copy

        def put_back(copy, but=()):   # as RecompLauncher does it (saves.rs restore): files, one by one, never folders
            for f in [f for f in self.profile.rglob("*") if f.is_file()]:
                if not (copy / f.relative_to(self.profile)).exists():
                    try:
                        f.unlink()
                    except PermissionError:
                        self.assertIn(f, but)
            for f in [f for f in copy.rglob("*") if f.is_file()]:
                to = self.profile / f.relative_to(copy)
                to.parent.mkdir(parents=True, exist_ok=True)
                to.write_bytes(f.read_bytes())

        session()
        self.assertEqual(self.found(), 2)   # untouched, what waits is the newest save
        self.assertFalse(list((self.profile / "save-tx").glob("ready-*")))

        put_back(session())
        self.assertTrue((self.profile / "save-tx/ready-0000000001").is_dir())   # empty now
        self.assertEqual(self.found(), 1, "an empty folder in save-tx took the place of the save that was put back")
        self.assertEqual(self.found(), 1)

        copy = session()
        waits = self.profile / "save-tx/ready-0000000001/DATA.BIN"
        time.sleep(11)   # without its note only the time tells: later than one copy takes to be put back
        with Held(waits, share=3):   # FILE_SHARE_READ and WRITE: nobody can delete it
            put_back(copy, [waits])
        self.assertTrue(waits.is_file())
        self.assertEqual(self.found(), 1, "a file that could not be deleted took the place of the save that was put back")

    @unittest.skipUnless(os.name == "nt", "only Windows lets a program have a file alone")
    def test_a_file_a_program_has_alone_is_named_with_its_reason(self):
        """The copies do not ask for a reason of their own: the log had an earlier failure's, or "completed successfully (0)"."""
        self.run_game("save", 1)
        with Held(self.profile / SAVE / "DATA.BIN", share=0):
            out = self.run_game("look", code=70)
        self.assertRegex(out, r"FATAL: fs: cannot make the save working copy \(opening DATA\.BIN: .+ \(32\)\)")   # in use
        self.assertEqual(self.found(), 1)

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to delete a file another program has open")
    def test_a_file_held_in_save_tx_does_not_end_the_start(self):
        self.run_game("save", 1)
        work = self.profile / "save-tx/work/DATA.BIN"
        self.assertTrue(work.is_file())
        with Held(work, share=3):
            out = self.run_game("save", 2)
            self.assertIn("save-tx/work-2", out)
            self.assertEqual(self.found(), 2)
        self.assertEqual(self.found(), 2)
        self.assertEqual([p.name for p in (self.profile / "save-tx").iterdir()], ["work"])

    def test_every_failure_leaves_its_own_reason(self):
        self.profile.mkdir()
        found = dict(re.findall(r"^WHY (\w+\([^)]*\)) (\d+)$", self.run_game("why"), re.M))
        missing, exists, not_empty = "1", "2", "3"   # platform.h PLAT_FS_*
        self.assertEqual(found, {
            "plat_fs_open(none, 0, NULL)": missing, "plat_fs_open(none, 1, NULL)": missing,
            "plat_fs_create(file, NULL)": exists, "plat_fs_mkdir(folder)": exists, "plat_fs_rmdir(folder)": not_empty,
            "plat_fs_unlink(none)": missing, "plat_fs_rename(file, folder, 0)": exists, "plat_fs_link(none, file)": missing,
            "plat_fs_list(none, listed, NULL)": missing})

    def test_a_save_that_cannot_be_written_is_made_at_the_end(self):
        """Nothing new can be made in save-tx (a file stands where each staging copy would go), as on a full disk."""
        self.run_game("save", 1)
        p = self.play()
        blocks = [self.profile / "save-tx" / n for n in ["new", *(f"new-{i}" for i in range(2, 10))]]
        held = []
        for b in blocks:
            b.mkdir()
            (b / "x").write_bytes(b"x")
            if os.name == "nt":
                held.append(Held(b / "x", share=3))
            else:
                b.chmod(0o500)
        try:
            if os.name != "nt" and os.geteuid() == 0:
                self.skipTest("root deletes everything")
            out = self.say(p, "2", "wait 9000")
            self.assertRegex(out, r"save commit FAILED \(deleting new: .+ \(\d+\)\)")
            self.assertIn("NOTICE The game could not save.", out)
            self.assertEqual((self.profile / SAVE / "DATA.BIN").read_bytes()[:1], b"\x01")
            out = self.say(p, "close")
            self.assertIn("the working copy itself is the save now", out)
            self.assertEqual((self.profile / SAVE / "DATA.BIN").read_bytes()[:1], b"\x02")
        finally:
            for h in held:
                h.__exit__()
            for b in blocks:
                if os.name != "nt" and b.exists():
                    b.chmod(0o700)
        self.assertEqual(self.found(), 2)

    def test_a_folder_belongs_to_one_process_until_it_ends(self):
        self.profile.mkdir()
        def claim():
            p = subprocess.Popen([str(self.exe), "claim", str(self.profile)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.addCleanup(lambda: (p.kill(), p.communicate()) if p.poll() is None else None)
            return p, p.stdout.readline().strip()

        def again(p):
            p.stdin.write("\n")
            p.stdin.flush()
            return p.stdout.readline().strip()

        first, said = claim()
        self.assertEqual(said, "CLAIM 1")
        second, said = claim()
        self.assertEqual(said, "CLAIM 0")
        self.assertEqual(again(second), "CLAIM 0")
        first.kill()   # a crash: nothing of it runs any more
        first.communicate()
        self.assertEqual(again(second), "CLAIM 1")
        third, said = claim()
        self.assertEqual(said, "CLAIM 0")

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("unshare"), "a small file system of its own needs Linux")
    def test_a_full_disk(self):
        script = f"""
set -e
mount -t tmpfs -o size=6m tmpfs "$1"
E="$2"; P="$1/p"
"$E" save "$P" 1 >/dev/null
(head -c 30000000 /dev/zero > "$1/filler") 2>/dev/null || true   # nothing is left
"$E" play "$P" <<END
2
wait 3000
close
END
echo "== next start, the disk still full"
"$E" look "$P" || echo "ENDED $?"
rm "$1/filler"
echo "== with room again"
"$E" look "$P"
"""
        self.profile.mkdir()
        r = subprocess.run(["unshare", "-Urm", "bash", "-c", script, "bash", str(self.profile), str(self.exe)], capture_output=True,
                           text=True, timeout=60)
        if "Operation not permitted" in r.stderr or "unshare failed" in r.stderr:
            self.skipTest("no user namespaces here")
        self.assertIn("No space left on device (28)", r.stdout)
        self.assertIn("NOTICE The game could not save: the disk is full.", r.stdout)
        self.assertIn("the working copy itself is the save now", r.stdout)
        full, room = r.stdout.split("== next start, the disk still full")[1].split("== with room again")
        self.assertIn("there is no room for the save's working copy", full)
        self.assertIn("ENDED 70", full)
        self.assertRegex(room, r"(?m)^FOUND 2$")

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("unshare"), "a small file system of its own needs Linux")
    def test_a_disk_with_no_room_for_another_file(self):
        """There is room for one more name: the folder of the commit's copy, and then not the file in it."""
        script = """
set -e
mount -t tmpfs -o size=20m,nr_inodes=60 tmpfs "$1"
"$2" save "$1/p" 1 >/dev/null
i=0; while (: > "$1/filler$i") 2>/dev/null; do i=$((i + 1)); done
rm "$1/filler0"
"$2" play "$1/p" 2 <<END
wait 3000
close
END
rm "$1"/filler*
"$2" look "$1/p"
"""
        self.profile.mkdir()
        r = subprocess.run(["unshare", "-Urm", "bash", "-c", script, "bash", str(self.profile), str(self.exe)], capture_output=True,
                           text=True, timeout=60)
        if "Operation not permitted" in r.stderr or "unshare failed" in r.stderr:
            self.skipTest("no user namespaces here")
        self.assertIn("save commit FAILED (creating DATA.BIN: No space left on device (28)), try 1 ", r.stdout)
        self.assertIn("NOTICE The game could not save: the disk is full.", r.stdout)
        self.assertRegex(r.stdout, r"(?m)^FOUND 2$")


if __name__ == "__main__":
    unittest.main()
