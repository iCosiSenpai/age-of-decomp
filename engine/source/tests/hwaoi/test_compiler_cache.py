"""Stage reuse, repair, cancelled-build locks and preservation of local game state."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from compiler import backend, cache


@contextlib.contextmanager
def game_folder(root, generate, compile=lambda out: None):
    """A bundle, a .nup and an output folder whose setup runs through backend.build with a stand-in for every tool.
    `generate(output, exefs)` writes the generated files; `compile(output)` may fail. `.main()` is the setup as the
    launcher starts it (exit code, stderr); `.calls` has the tools it ran."""
    root = root.resolve()   # as the setup names it: a temporary folder can have a short name on Windows
    def put(relative, data=b"owned fixture"):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return cache.digest(path)
    exe = ".exe" if os.name == "nt" else ""
    names = ("source/tools/hwaoi.py", "source/tools/hostmem.py", "source/tools/check_content.py", "source/recomp/gen.py",
             "source/runtime/a.c", f"llvm/bin/clang{exe}", "deps/include/a.h", f"bin/ninja{exe}",
             f"translator/totk_xlate{exe}", "translator/totk_xlate.id", *(("bin/zlib1.dll",) if os.name == "nt" else ()))
    game = SimpleNamespace(bundle=root / "bundle", nup=root / "source.nup", out=root / "game", calls=[], put=put)
    game.generated = game.out / "work/generated/hwaoi196608-full"
    game.manifest = {"source_revision": "fixture", "files": {p: put("bundle/" + p) for p in names}}
    put("source.nup", b"owned source package fixture")
    identity = {"header": "header", "toc": "toc", "size": game.nup.stat().st_size}
    hashes = {"main": "fixture-module-hash"}
    def verify(folder):
        if not (folder / "main").is_file():
            raise FileNotFoundError("missing synthetic module")
        return {"exefs_sha256": hashes}
    def tool(bundle, output, *args):
        action = args[2]; game.calls.append(action)
        if action == "prepare-romfs":
            sha = put("game/work/game/romfs/cache.bin", b"owned cached resource")
            put("game/work/game/romfs/index.json", json.dumps({
                "status": "pass", "storage": "nup-cache-v1", "exefs_sha256": hashes, "nup_header_sha256": "header",
                "nup_toc_sha256": "toc", "nup_size": identity["size"], "nup_path": str(game.nup),
                "cache_size": len(b"owned cached resource"), "cache_sha256": sha}).encode())
        elif action == "generate":
            generate(output, args[1])
        elif action == "build":
            compile(output)
            put("game/work/build/hwaoi196608/" + backend.hwaoi.GAME_EXE, b"owned output fixture")
    def main():
        said = io.StringIO()
        argv = ["backend.py", "build", "--bundle", str(game.bundle), "--nup", str(game.nup), "--output", str(game.out)]
        with patch.object(sys, "argv", argv), contextlib.redirect_stderr(said):
            return backend.main(), said.getvalue()
    game.main = main
    disk = SimpleNamespace(free=60 << 30)
    with patch.object(backend, "bundle_check", return_value=game.manifest), patch.object(backend, "inspect_nup", return_value=identity), \
         patch.object(backend.hwaoi, "verify", side_effect=verify), \
         patch.object(backend, "extract_game_exefs", side_effect=lambda archive, folder, update=None: put("game/work/game/exefs/main")), \
         patch.object(backend, "run_tool", side_effect=tool), patch.object(backend, "install_game_dlc", return_value={}), \
         patch.object(backend, "check_translator"), patch.object(backend.shutil, "disk_usage", return_value=disk), \
         contextlib.redirect_stdout(io.StringIO()):
        yield game


def generated_fixture(output, exefs):
    folder = output / "work/generated/hwaoi196608-full"; (folder / "main").mkdir(parents=True, exist_ok=True)
    (folder / "main/a.c").write_bytes(b"owned generated fixture")
    (folder / "hwaoi-input.json").write_text('{"exefs_sha256": {}}')
    (folder / "hwaoi-generation.json").write_text(json.dumps(
        {"status": "pass", "input_sha256": cache.digest(folder / "hwaoi-input.json")}))


class CompilerCacheTests(unittest.TestCase):
    def put(self, root, relative, data=b"owned fixture"):
        p = root / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return cache.digest(p)

    def cache_fixture(self, root, place="old place"):
        """A finished resource cache as tools/hwaoi_romfs.py leaves it, made from a .nup at `place`."""
        folder = root / "romfs"; self.put(folder, "cache.bin", b"ABCD")
        nup = root / place / "source.nup"; self.put(nup.parent, nup.name, b"owned source")
        identity = {"header": "h", "toc": "t", "size": nup.stat().st_size}; exefs = {"main": "m"}
        index = {"status": "pass", "storage": "nup-cache-v1", "exefs_sha256": exefs, "nup_header_sha256": "h",
                 "nup_toc_sha256": "t", "nup_size": identity["size"], "nup_path": str(nup), "cache_size": 4,
                 "cache_sha256": cache.digest(folder / "cache.bin")}
        (folder / "index.json").write_text(json.dumps(index))
        return folder, nup, identity, exefs

    def test_the_resource_cache_follows_a_nup_that_moved(self):
        # Up to 0.4.5 another path alone made the good cache useless: 8.5 GB made again beside the old one
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); folder, nup, identity, exefs = self.cache_fixture(root)
            first = cache.resource_cache(folder, identity, exefs, nup, None)
            moved = root / "new place" / "gioco è qui.nup"; moved.parent.mkdir(); nup.rename(moved)
            with patch.object(cache, "digest", wraps=cache.digest) as hashes:
                second = cache.resource_cache(folder, identity, exefs, moved, first)
                self.assertFalse(any(Path(c.args[0]).name == "cache.bin" for c in hashes.call_args_list),
                                 "a move alone reads no resource again")
            self.assertIsNotNone(second)
            self.assertEqual(json.loads((folder / "index.json").read_text(encoding="utf-8"))["nup_path"], str(moved))
            self.assertEqual(cache.resource_cache(folder, identity, exefs, moved, second), second)
            # Another copy of the game at the new place is another matter
            self.assertIsNone(cache.resource_cache(folder, {**identity, "toc": "other"}, exefs, moved, second))

    def test_a_cache_that_was_cut_short_makes_room_for_the_new_one(self):
        # 8.5 GB set aside at every setup that was stopped in stage 3, and the space asked for once more each time
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve(); stage = out / "work/game/romfs"
            self.put(stage, "cache.bin.part", b"x" * 100); self.put(stage, "preparation.json", b"{}")
            self.put(stage.parent, "romfs-incomplete-1/cache.bin.part", b"x" * 50)
            self.put(stage.parent, "romfs-other/keep", b"keep"); self.put(out, "work/saves/DATA.BIN", b"save")
            self.assertEqual(cache.discard(out, stage), 152)
            self.assertFalse(stage.exists() or (stage.parent / "romfs-incomplete-1").exists())
            self.assertTrue((stage.parent / "romfs-other/keep").is_file() and (out / "work/saves/DATA.BIN").is_file())
            self.assertEqual(cache.discard(out, stage), 0)
            outside = out.parent / (out.name + "-outside"); self.put(outside, "cache.bin", b"other")
            try:
                with self.assertRaisesRegex(ValueError, "outside this workspace"):
                    cache.discard(out, outside)
                self.assertTrue((outside / "cache.bin").is_file())
            finally:
                (outside / "cache.bin").unlink(); outside.rmdir()

    def test_a_record_is_whole_or_the_one_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            backend.save(path, {"status": "complete"})
            self.assertEqual(cache.read_record(path), {"status": "complete"})
            with patch.object(os, "fsync", side_effect=OSError("power")), self.assertRaises(OSError):
                backend.save(path, {"status": "incomplete"})
            self.assertEqual(cache.read_record(path), {"status": "complete"}, "the old one until the new one is on the disk")
            for torn in (b"", b"\0" * 600, b'{"format": "hwaoi-local-bu', b"[1]", b"\xff\xfe"):
                path.write_bytes(torn)
                self.assertIsNone(cache.read_record(path), torn[:20])
            self.assertIsNone(cache.read_record(Path(tmp) / "missing.json"))

    def test_the_reason_of_a_failed_step_is_the_first_that_says_something(self):
        for said, expected in (
                (["+ python hwaoi.py build", "[1/900] CC a.c", "a.c:3:5: error: use of undeclared identifier 'x'",
                  "ninja: build stopped: subcommand failed.", "hwaoi: command failed (1): build_game.py"], "undeclared identifier"),
                (["LLVM ERROR: IO failure on output stream: No space left on device"], "drive with the game folder is full"),
                (["OSError: [Errno 28] No space left on device: 'cache.bin'"], "drive with the game folder is full"),
                (["OSError: [WinError 112] There is not enough space on the disk"], "drive with the game folder is full"),
                (["LLVM ERROR: out of memory", "clang: error: clang frontend command failed"], "ran out of memory"),
                (["Traceback (most recent call last):", '  File "gen.py", line 3', "MemoryError"], "ran out of memory"),
                (["hwaoi: The game's resources take 8.5 GB and only 3.0 GB are free."], "only 3.0 GB are free"),
                (["Traceback (most recent call last):", "PermissionError: [WinError 5] Access is denied: 'x'"], "Access is denied"),
                (["F:/tools/ninja.exe not found: install MSYS2"], "not found"), ([], "it said nothing")):
            self.assertIn(expected, backend.failure_reason([line + "\n" for line in said]), said)

    def test_a_failed_step_names_itself_and_its_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp); (out / "tools").mkdir()
            (out / "tools/hwaoi.py").write_text("import sys; print('hwaoi: only 3.0 GB are free'); sys.exit(2)", encoding="utf-8")
            with patch.object(backend, "bundle_python", return_value=sys.executable), \
                 patch.object(backend, "clean_environment", return_value=dict(os.environ)), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, r"^Preparing the game's resources failed \(exit 2\): only 3\.0 GB are free"):
                    backend.run_tool(out, out, "--exefs", "x", "prepare-romfs")

    def test_a_translator_that_does_not_start_stops_the_setup(self):
        # Stand-ins for totk_xlate: up to 0.4.5 the setup ended well and the game had no picture, without a word
        with tempfile.TemporaryDirectory() as tmp:
            def program(name, code):
                path = Path(tmp) / f"{name}.py"; path.write_text(code, encoding="utf-8")
                return path
            real = subprocess.run
            def run(command, **more):   # the check starts the program itself: here Python has to do it
                return real([sys.executable, *command], **more)
            answers = program("good", "import sys\nfor line in sys.stdin: print('fail ? JsonReaderException', flush=True)")
            crash = program("crash", "import sys; sys.stderr.write('Fatal error.\\nInternal CLR error.'); sys.exit(131)")
            silent = program("silent", "pass"); slow = program("slow", "import time; time.sleep(30)")
            with patch.object(backend.subprocess, "run", side_effect=run):
                backend.check_translator(answers, dict(os.environ))
                for path, seconds, reason in ((crash, 60, "exit code 0x83: Fatal error. Internal CLR error."),
                                              (silent, 60, "exit code 0x0"), (slow, 1, "no answer in 1 seconds")):
                    with self.assertRaisesRegex(ValueError, "does not start on this PC .*no picture") as stopped:
                        backend.check_translator(path, dict(os.environ), seconds)
                    self.assertIn(reason, str(stopped.exception))
            with self.assertRaisesRegex(ValueError, "does not start on this PC"):
                backend.check_translator(Path(tmp) / "missing.exe", dict(os.environ))

    def test_tidy_removes_only_what_no_build_reads_again(self):
        # A player's game folder reached 142 GB (RecompLauncher, 2026-12-10): set-aside stages, every setup's backups
        # and earlier translators' shader files were never deleted. Saves, settings, logs, mods and the shader records
        # stay, and so does whatever is not one of those leftovers.
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "output"
            game = out / "work/build/hwaoi196608"
            for rel in ("work/game/romfs-incomplete-111/cache.bin", "work/generated/hwaoi196608-full-incomplete-2/a.c",
                        "work/backups/compiler-100/runtime/a.c", "work/backups/compiler-200/runtime/a.c",
                        "work/backups/delivery-5/x", "work/backups/delivery-7/x", "work/backups/manual/keep",
                        "work/game/romfs/cache.bin", "work/saves/hwaoi196608/DATA.BIN", "mods/m/romfs/a.bin",
                        "logs/game-1.log", "work/build/hwaoi196608/hwaoi.ini",
                        "work/build/hwaoi196608/shader-answers.bin"):
                self.put(out, rel)
            stamp = game / "xlate-managed-irbanks/totk_xlate.id"
            self.put(out, "work/build/hwaoi196608/xlate-managed-irbanks/totk_xlate.id")
            installed = stamp.stat().st_mtime_ns
            shader = game / "shader-cache"
            for name, age in (("old.spv", -1), ("old.res.json", -1), ("old.use", -1), ("old.code", -1),
                              ("new.spv", 1), ("new.res.json", 1), ("in/old.in", -1), ("notes.txt", -1)):
                self.put(shader, name, b"x" * 10)
                t = installed + age * 10**9
                os.utime(shader / name, ns=(t, t))
            freed = cache.tidy(out, game)
            gone = ("work/game/romfs-incomplete-111", "work/generated/hwaoi196608-full-incomplete-2",
                    "work/backups/compiler-100", "work/backups/delivery-5")
            for rel in gone:
                self.assertFalse((out / rel).exists(), rel)
            for rel in ("work/backups/compiler-200/runtime/a.c", "work/backups/delivery-7/x", "work/backups/manual/keep",
                        "work/game/romfs/cache.bin", "work/saves/hwaoi196608/DATA.BIN", "mods/m/romfs/a.bin",
                        "logs/game-1.log", "work/build/hwaoi196608/hwaoi.ini", "work/build/hwaoi196608/shader-answers.bin"):
                self.assertTrue((out / rel).is_file(), rel)
            for name in ("old.spv", "old.res.json", "old.use", "old.code"):
                self.assertFalse((shader / name).exists(), name)
            for name in ("new.spv", "new.res.json", "in/old.in", "notes.txt"):
                self.assertTrue((shader / name).is_file(), name)
            self.assertEqual(freed, 4 * len(b"owned fixture") + 4 * 10)

    def test_backup_through_another_spelling_of_the_output(self):
        # The output may be named through a link (or, on Windows, a short 8.3 name such as RUNNER~1): its backups are
        # still placed by the folder's real path.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle = root / "bundle"; (root / "real").mkdir()
            try:
                (root / "link").symlink_to(root / "real", target_is_directory=True)
            except OSError:
                self.skipTest("this PC does not allow symbolic links")
            out = root / "link" / "output"
            self.put(out, "runtime/a.c", b"old")
            files = {"a.c": self.put(bundle, "a.c", b"new")}
            dest = lambda p: Path("runtime") / p
            self.assertEqual(cache.synchronize(bundle, out, files, dest, Path("work/backups/one"), {}), 1)
            self.assertEqual((root / "real/output/work/backups/one/runtime/a.c").read_bytes(), b"old")
            self.assertEqual((root / "real/output/runtime/a.c").read_bytes(), b"new")

    def test_sync_keeps_mtimes_backs_up_changes_and_removes_only_managed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle = root / "bundle"; out = root / "output"
            files = {"source/runtime/a.c": self.put(bundle, "source/runtime/a.c", b"first")}
            dest = lambda p: Path(p).relative_to("source")
            cache.synchronize(bundle, out, files, dest, Path("work/backups/one"))
            original = (out / "runtime/a.c").stat().st_mtime_ns
            cache.synchronize(bundle, out, files, dest, Path("work/backups/two"))
            self.assertEqual((out / "runtime/a.c").stat().st_mtime_ns, original)
            self.assertFalse((out / "work/backups/two").exists())
            previous = dict(files)
            files["source/runtime/a.c"] = self.put(bundle, "source/runtime/a.c", b"second")
            cache.synchronize(bundle, out, files, dest, Path("work/backups/three"), previous)
            self.assertEqual((out / "work/backups/three/runtime/a.c").read_bytes(), b"first")
            self.put(out, "work/saves/DATA.BIN", b"keep save")
            cache.synchronize(bundle, out, {}, dest, Path("work/backups/four"), files)
            self.assertFalse((out / "runtime/a.c").exists())
            self.assertEqual((out / "work/saves/DATA.BIN").read_bytes(), b"keep save")
            with self.assertRaises(ValueError):
                cache.inside(out, "../escape")
            # Deferred bundle inputs still fail their hash check before replacing a working file.
            with self.assertRaisesRegex(ValueError, "hash check"):
                cache.synchronize(bundle, out, {"source/runtime/a.c": "0" * 64}, dest, Path("work/backups/bad"))

    def test_stable_tool_paths_and_identity_change_on_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle = root / "bundle"; out = root / "output"
            exe = ".exe" if os.name == "nt" else ""
            files = {p: self.put(bundle, p) for p in (f"llvm/bin/clang{exe}", "deps/include/a.h", f"bin/ninja{exe}")}
            stamp = cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/one"))
            first = stamp.read_bytes(); mtime = stamp.stat().st_mtime_ns
            cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/two"))
            self.assertEqual(stamp.stat().st_mtime_ns, mtime)
            (out / f"work/toolchain/llvm/bin/clang{exe}").write_bytes(b"corruption")
            cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/three"))
            self.assertNotEqual(stamp.read_bytes(), first)
            self.assertEqual((out / f"work/toolchain/llvm/bin/clang{exe}").read_bytes(), b"owned fixture")

    def test_a_file_unchanged_since_it_was_hashed_is_not_read_again(self):
        # 2026-12-26: more than a minute of a two-minute update went in reading unchanged bundle and toolchain files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); out = root / "output"; out.mkdir()
            path = root / "bundle" / "python" / "lib.py"; expected = self.put(path.parent, path.name, b"first")
            old = time.time_ns() - 10 * 10**9; os.utime(path, ns=(old, old))
            reads = []
            real = cache.digest
            with patch.object(cache, "digest", side_effect=lambda p: reads.append(Path(p)) or real(p)):
                first = cache.Hashes(out)
                self.assertEqual(first.digest(path), expected)
                first.save()
                again = cache.Hashes(out)
                self.assertEqual(again.digest(path), expected)
                self.assertEqual(len(reads), 1)          # the record answered
                again.save()
                # A file put in its place (an update unpacked over it, a repaired copy) is read again, even with the
                # same size and the same modification time: it is another file
                other = path.with_name("other.part"); other.write_bytes(b"other"); os.replace(other, path)
                os.utime(path, ns=(old, old))
                third = cache.Hashes(out)
                self.assertEqual(third.digest(path), hashlib.sha256(b"other").hexdigest())
                self.assertEqual(len(reads), 2)
                third.save()
                # Written in place: another modification time
                path.write_bytes(b"third")
                later = time.time_ns() - 5 * 10**9; os.utime(path, ns=(later, later))
                self.assertEqual(cache.Hashes(out).digest(path), hashlib.sha256(b"third").hexdigest())
                self.assertEqual(len(reads), 3)
                # A file written just now is not remembered: a second write in the same tick could keep its times
                fresh = root / "bundle" / "python" / "new.py"; fresh.write_bytes(b"new")
                fourth = cache.Hashes(out); fourth.digest(fresh); fourth.save()
                fifth = cache.Hashes(out); fifth.digest(fresh)
                self.assertEqual(sum(1 for r in reads if r == fresh), 2)
            # A record that a power cut left without its text is no record: every file is read
            (out / cache.Hashes.RECORD).write_bytes(b'{"format": 1, "fi')
            self.assertEqual(cache.Hashes(out).known, {})

    @unittest.skipUnless(os.name == "nt" or sys.platform.startswith("linux"), "Windows or Linux compiler workflow")
    def test_a_hash_record_that_cannot_be_written_costs_only_time(self):
        # The record only spares reading files again. A virus scanner that held it, or a full disk, ended a finished
        # setup with an error, and put its own in the place of a failed step's reason
        real = cache.write_synced
        def refuse(path, data):
            if path.name == "file-hashes.json":
                raise PermissionError(13, "Access is denied", str(path))
            real(path, data)
        reason = []
        def compile(output):
            if reason:
                raise ValueError(reason[0])
        with tempfile.TemporaryDirectory() as tmp, game_folder(Path(tmp), generated_fixture, compile) as game, \
             patch.object(cache, "write_synced", side_effect=refuse):
            self.assertEqual(game.main(), (0, ""))
            self.assertEqual(cache.read_record(game.out / backend.STATE)["status"], "complete")
            self.assertFalse((game.out / cache.Hashes.RECORD).exists())
            log = (game.out / "compiler.log").read_text(encoding="utf-8")
            self.assertEqual(sum("file-hashes.json" in line for line in log.splitlines()), 1, log)
            reason.append("Compiling the game failed (exit 1): a.c:3:5: error: synthetic")
            self.assertEqual(game.main(), (2, f"ERROR: {reason[0]}\n"))

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to replace a file another program has open")
    def test_a_file_held_for_a_moment_does_not_end_the_setup(self):
        # A virus scanner or a sync program has the file open when it is replaced: the setup ended at once
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle, out = root / "bundle", root / "out"
            sha = self.put(bundle, "source/a.c", b"new"); self.put(out, "a.c", b"old"); self.put(out, "gone.c")
            record = out / "state.json"; backend.save(record, {"n": 1})
            folder = out / "work/stage"; self.put(folder, "a", b"cut short")
            def held(path, fn, *args):
                f = path.open("rb"); threading.Timer(0.3, f.close).start()
                began = time.monotonic(); fn(*args)
                self.assertGreater(time.monotonic() - began, 0.2, path.name)   # it was refused first
            held(record, backend.save, record, {"n": 2})
            self.assertEqual(cache.read_record(record), {"n": 2})
            move = lambda p: Path(p).relative_to("source")
            held(out / "a.c", cache.synchronize, bundle, out, {"source/a.c": sha}, move, Path("work/backups/compiler-1"))
            self.assertEqual((out / "a.c").read_bytes(), b"new")
            held(out / "gone.c", cache.synchronize, bundle, out, {"source/a.c": sha}, move, Path("work/backups/compiler-2"),
                 {"source/gone.c": ""})
            self.assertFalse((out / "gone.c").exists())
            held(folder / "a", cache.quarantine, out, folder)
            self.assertFalse(folder.exists())
            # One that stays held ends it with the system's own reason
            with record.open("rb"), patch.object(cache, "HELD_S", 0.3), self.assertRaises(PermissionError):
                backend.save(record, {"n": 3})
            self.assertEqual((cache.read_record(record), list(out.glob(".*.part"))), ({"n": 2}, []))

    def test_a_full_disk_refuses_the_hash_record_and_the_line_about_it(self):
        full = OSError(28, "No space left on device")
        class Full:
            def write(self, text):
                raise full
        with tempfile.TemporaryDirectory() as tmp:
            hashes = cache.Hashes(tmp); hashes.seen = {"a": [1, 2, 3, 4, "f" * 64]}
            with patch.object(cache.os, "fsync", side_effect=full), contextlib.redirect_stdout(Full()):
                hashes.save()
            self.assertEqual(list((Path(tmp) / "work").iterdir()), [], "no half-written record is left behind")
            hashes.save()
            self.assertEqual(cache.Hashes(tmp).known, hashes.seen)

    def test_bundle_check_still_refuses_a_changed_file_with_a_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle = root / "bundle"; out = root / "output"; out.mkdir()
            names = ("python/python.exe", "source/tools/hwaoi.py", "source/tools/hwaoi_romfs.py", *backend.REQUIRED)
            files = {n: self.put(bundle, n, n.encode()) for n in dict.fromkeys(names)}
            (bundle / "bundle.json").write_text(json.dumps({"format": "hwaoi-compiler-v1", "files": files,
                                                            "source_revision": "fixture"}))
            old = time.time_ns() - 10 * 10**9
            for n in files:
                os.utime(bundle / n, ns=(old, old))
            hashes = cache.Hashes(out)
            backend.bundle_check(bundle, defer_materialized=True, hashes=hashes); hashes.save()
            (bundle / "python/python.exe").write_bytes(b"damaged interpreter")
            with self.assertRaisesRegex(ValueError, "Bundle file changed: python/python.exe"):
                backend.bundle_check(bundle, defer_materialized=True, hashes=cache.Hashes(out))

    def test_new_libraries_leave_the_game_code_stamp_alone(self):
        # The generated code reads only the compiler's own headers: new SDL/Vulkan/zstd files (deps/) must not recompile
        # its 365 objects, a new compiler must
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle = root / "bundle"; out = root / "output"
            exe = ".exe" if os.name == "nt" else ""
            files = {p: self.put(bundle, p, p.encode()) for p in (f"llvm/bin/clang{exe}", "deps/include/a.h", f"bin/ninja{exe}")}
            stamp = cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/one"))
            narrow = cache.compiler_stamp(out)
            first, mtime = narrow.read_bytes(), narrow.stat().st_mtime_ns
            files["deps/include/a.h"] = self.put(bundle, "deps/include/a.h", b"new SDL header")
            wide = stamp.read_bytes()
            cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/two"))
            self.assertNotEqual(stamp.read_bytes(), wide)
            self.assertEqual((narrow.read_bytes(), narrow.stat().st_mtime_ns), (first, mtime))
            files[f"llvm/bin/clang{exe}"] = self.put(bundle, f"llvm/bin/clang{exe}", b"new compiler")
            cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/three"))
            self.assertNotEqual(narrow.read_bytes(), first)
            # A copied compiler that had been damaged and is put back rebuilds the game code too
            again = narrow.read_bytes()
            (out / f"work/toolchain/llvm/bin/clang{exe}").write_bytes(b"corruption")
            cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/four"))
            self.assertNotEqual(narrow.read_bytes(), again)

    def test_the_first_compiler_stamp_keeps_a_built_game_built(self):
        # Up to 0.4.7 there was one stamp: the first setup with two must not make Ninja compile the whole game again
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle = root / "bundle"; out = root / "output"
            exe = ".exe" if os.name == "nt" else ""
            files = {p: self.put(bundle, p, p.encode()) for p in (f"llvm/bin/clang{exe}", "deps/include/a.h", f"bin/ninja{exe}")}
            stamp = cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/one"))
            cache.compiler_stamp(out).unlink()                      # as an older engine left the folder
            old = time.time_ns() - 3600 * 10**9; os.utime(stamp, ns=(old, old))
            cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/two"))
            self.assertEqual(cache.compiler_stamp(out).stat().st_mtime_ns, old)
            # With another compiler in the same update it is new, and the game code is compiled again
            cache.compiler_stamp(out).unlink(); os.utime(stamp, ns=(old, old))
            files[f"llvm/bin/clang{exe}"] = self.put(bundle, f"llvm/bin/clang{exe}", b"new compiler")
            cache.prepare_tools(bundle, out, {"files": files}, Path("work/backups/three"))
            self.assertGreater(cache.compiler_stamp(out).stat().st_mtime_ns, old)

    def test_a_bundle_with_the_prebuilt_runtime_links_it(self):
        # engine.py stage puts runtime-lib/libtotkrt.a into the bundle: the setup copies it beside the compiler and hands
        # it to the build; a bundle without one (older) builds as before, and the copy of the last one goes
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle = root / "bundle"; out = root / "game"; nup = root / "source.nup"
            nup.write_bytes(b"owned source package fixture")
            exe = ".exe" if os.name == "nt" else ""
            names = ("source/tools/hwaoi.py", "source/tools/hostmem.py", "source/tools/check_content.py",
                     "source/recomp/gen.py", "source/runtime/a.c", f"llvm/bin/clang{exe}", "deps/include/a.h",
                     f"bin/ninja{exe}", "translator/totk_xlate.id",
                     "translator/totk_xlate.exe" if os.name == "nt" else "translator/totk_xlate",
                     *(("bin/zlib1.dll",) if os.name == "nt" else ()),
                     "runtime-lib/libtotkrt.a", "runtime-lib/libtotkrt.json")
            manifest = {"source_revision": "fixture", "files": {p: self.put(bundle, p) for p in names}}
            identity = {"header": "header", "toc": "toc", "size": nup.stat().st_size}
            hashes = {"main": "fixture-module-hash"}; builds = []
            def verify(folder):
                if not (folder / "main").is_file():
                    raise FileNotFoundError("missing synthetic module")
                return {"exefs_sha256": hashes}
            def tool(b, o, *args):
                action = args[2]
                if action == "prepare-romfs":
                    folder = o / "work/game/romfs"; self.put(folder, "cache.bin", b"owned cached resource")
                    (folder / "index.json").write_text(json.dumps({
                        "status": "pass", "storage": "nup-cache-v1", "exefs_sha256": hashes, "nup_header_sha256": "header",
                        "nup_toc_sha256": "toc", "nup_size": identity["size"], "nup_path": str(args[args.index("--nup") + 1]),
                        "cache_size": (folder / "cache.bin").stat().st_size, "cache_sha256": cache.digest(folder / "cache.bin")}))
                elif action == "generate":
                    folder = o / "work/generated/hwaoi196608-full"; self.put(folder, "main/a.c", b"owned generated fixture")
                    self.put(folder, "hwaoi-input.json", b"{}")
                    (folder / "hwaoi-generation.json").write_text(json.dumps({"status": "pass", "input_sha256": cache.digest(folder / "hwaoi-input.json")}))
                elif action == "build":
                    builds.append([str(a) for a in args])
                    self.put(o, "work/build/hwaoi196608/" + backend.hwaoi.GAME_EXE, b"owned output fixture")
            disk = type("Disk", (), {"free": 60 << 30})()
            with patch.object(backend, "bundle_check", return_value=manifest), patch.object(backend, "inspect_nup", return_value=identity), \
                 patch.object(backend.hwaoi, "verify", side_effect=verify), \
                 patch.object(backend, "extract_game_exefs", side_effect=lambda a, f, u=None: self.put(f, "main")), \
                 patch.object(backend, "run_tool", side_effect=tool), patch.object(backend, "install_game_dlc", return_value={}), \
                 patch.object(backend, "check_translator"), patch.object(backend.shutil, "disk_usage", return_value=disk), \
                 contextlib.redirect_stdout(io.StringIO()):
                backend.build(bundle, nup, out)
                library = out / "work/toolchain" / cache.RUNTIME_LIB_DIR / cache.RUNTIME_LIB
                self.assertEqual(library.read_bytes(), b"owned fixture")
                self.assertIn("--runtime-lib", builds[-1])
                self.assertEqual(Path(builds[-1][builds[-1].index("--runtime-lib") + 1]).resolve(), library.resolve())
                for name in ("runtime-lib/libtotkrt.a", "runtime-lib/libtotkrt.json"):
                    del manifest["files"][name]
                backend.build(bundle, nup, out)
                self.assertNotIn("--runtime-lib", builds[-1])
                self.assertFalse(library.exists())

    def test_resource_cache_rechecks_changed_bytes_and_rejects_wrong_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); folder = root / "cache"; nup = root / "source.nup"
            nup.write_bytes(b"owned source"); self.put(folder, "cache.bin", b"ABCD")
            identity = {"header": "h", "toc": "t", "size": nup.stat().st_size}; exefs = {"main": "m"}
            data = {"status": "pass", "storage": "nup-cache-v1", "exefs_sha256": exefs,
                    "nup_header_sha256": "h", "nup_toc_sha256": "t", "nup_size": identity["size"],
                    "nup_path": str(nup), "cache_size": 4, "cache_sha256": cache.digest(folder / "cache.bin")}
            (folder / "index.json").write_text(json.dumps(data))
            first = cache.resource_cache(folder, identity, exefs, nup, None)
            self.assertIsNotNone(first)
            with patch.object(cache, "digest", wraps=cache.digest) as hashes:
                self.assertEqual(cache.resource_cache(folder, identity, exefs, nup, first), first)
                self.assertFalse(any(Path(c.args[0]).name == "cache.bin" for c in hashes.call_args_list))
            (folder / "cache.bin").write_bytes(b"BAD!")
            os.utime(folder / "cache.bin", ns=(first["mtime"] + 1000000, first["mtime"] + 1000000))
            self.assertIsNone(cache.resource_cache(folder, identity, exefs, nup, first))
            self.assertIsNone(cache.resource_cache(folder, {**identity, "toc": "wrong"}, exefs, nup, first))

    @unittest.skipUnless(os.name == "nt" or sys.platform.startswith("linux"), "Windows or Linux file locking")
    def test_lock_is_exclusive_and_released_after_worker_dies(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            command = [sys.executable, "-c", "import sys;from pathlib import Path;from compiler.cache import workspace_lock;"
                       "\nwith workspace_lock(Path(sys.argv[1])):\n print('locked',flush=True);sys.stdin.read()", str(out)]
            process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
            try:
                self.assertEqual(process.stdout.readline().strip(), "locked")
                with self.assertRaisesRegex(ValueError, "already"):
                    with cache.workspace_lock(out):
                        pass
            finally:
                process.terminate(); process.communicate(timeout=10)
            with cache.workspace_lock(out):
                pass

    @unittest.skipUnless(os.name == "nt" or sys.platform.startswith("linux"), "Windows or Linux compiler workflow")
    def test_repeated_build_source_update_corruption_and_failed_build_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bundle = root / "bundle"; out = root / "game"; nup = root / "source.nup"
            nup.write_bytes(b"owned source package fixture")
            sources = ("source/tools/hwaoi.py", "source/tools/hostmem.py", "source/tools/check_content.py",
                       "source/recomp/gen.py", "source/runtime/a.c")
            # Both systems' bundles carry their compiler
            names = sources + (("llvm/bin/clang.exe", "deps/include/a.h", "bin/ninja.exe", "bin/zlib1.dll",
                                "translator/totk_xlate.exe", "translator/totk_xlate.id") if os.name == "nt" else
                               ("llvm/bin/clang", "llvm/bin/ld.lld", "deps/include/a.h", "bin/ninja",
                                "translator/totk_xlate", "translator/totk_xlate.id"))
            manifest = {"source_revision": "fixture", "files": {p: self.put(bundle, p) for p in names}}
            identity = {"header": "header", "toc": "toc", "size": nup.stat().st_size}
            hashes = {"main": "fixture-module-hash"}; calls = []; fail = [False]; checked = []; reserves = []
            def verify(folder):
                if not (folder / "main").is_file():
                    raise FileNotFoundError("missing synthetic module")
                return {"exefs_sha256": hashes}
            def extract(archive, folder, update=None):
                self.put(folder, "main")
            def tool(b, o, *args):
                action = args[2]; calls.append(action)
                if action == "prepare-romfs":
                    folder = o / "work/game/romfs"; self.assertFalse(folder.exists()); reserves.append(args[args.index("--reserve-gib") + 1])
                    self.put(folder, "cache.bin", b"owned cached resource")
                    index = {"status": "pass", "storage": "nup-cache-v1", "exefs_sha256": hashes,
                             "nup_header_sha256": "header", "nup_toc_sha256": "toc", "nup_size": identity["size"],
                             "nup_path": str(args[args.index("--nup") + 1]), "cache_size": (folder / "cache.bin").stat().st_size,
                             "cache_sha256": cache.digest(folder / "cache.bin")}
                    (folder / "index.json").write_text(json.dumps(index))
                elif action == "generate":
                    folder = o / "work/generated/hwaoi196608-full"; self.put(folder, "main/a.c", b"owned generated fixture")
                    self.put(folder, "hwaoi-input.json", b"{}")
                    (folder / "hwaoi-generation.json").write_text(json.dumps({"status": "pass", "input_sha256": cache.digest(folder / "hwaoi-input.json")}))
                elif action == "build":
                    if fail[0]:
                        raise ValueError("synthetic compile failure")
                    self.put(o, "work/build/hwaoi196608/" + backend.hwaoi.GAME_EXE, b"owned output fixture")
                else:
                    self.fail(action)
            disk = type("Disk", (), {"free": 60 << 30})()
            with patch.object(backend, "bundle_check", return_value=manifest), patch.object(backend, "inspect_nup", return_value=identity), \
                 patch.object(backend.hwaoi, "verify", side_effect=verify), \
                 patch.object(backend, "extract_game_exefs", side_effect=extract), patch.object(backend, "run_tool", side_effect=tool), \
                 patch.object(backend, "install_game_dlc", return_value={}), \
                 patch.object(backend, "check_translator", side_effect=lambda program, env: checked.append(Path(program))), \
                 patch.object(backend.shutil, "disk_usage", return_value=disk), contextlib.redirect_stdout(io.StringIO()):
                backend.build(bundle, nup, out)
                self.assertEqual(calls, ["prepare-romfs", "generate", "build"])
                self.assertEqual(reserves, [8])
                exe = Path(backend.TRANSLATOR).name   # the bundle's before the long build, the game's when it is there
                self.assertEqual([p.resolve() for p in checked], [(bundle / "translator" / exe).resolve(),
                                 (out / "work/build/hwaoi196608/xlate-managed-irbanks" / exe).resolve()])
                self.put(out, "work/saves/DATA.BIN", b"keep save")
                ini = out / "work/build/hwaoi196608/hwaoi.ini"
                ini.write_text("[display]\noutput_res=1920x1080\nvolume=42\n")
                original_mtime = (out / "runtime/a.c").stat().st_mtime_ns
                calls.clear(); backend.build(bundle, nup, out)
                self.assertEqual(calls, ["build"])
                self.assertEqual((out / "runtime/a.c").stat().st_mtime_ns, original_mtime)
                self.assertIn("volume=42", ini.read_text())
                manifest["files"]["source/runtime/a.c"] = self.put(bundle, "source/runtime/a.c", b"new runtime")
                calls.clear(); backend.build(bundle, nup, out)
                self.assertEqual(calls, ["build"])
                (out / "work/generated/hwaoi196608-full/main/a.c").write_bytes(b"damaged generated output")
                calls.clear(); fail[0] = True
                with self.assertRaisesRegex(ValueError, "compile failure"):
                    backend.build(bundle, nup, out)
                self.assertEqual(calls, ["generate", "build"])
                self.assertEqual(json.loads((out / backend.STATE).read_text())["status"], "incomplete")
                calls.clear(); fail[0] = False; backend.build(bundle, nup, out)
                self.assertEqual(calls, ["build"])
                self.assertEqual((out / "work/saves/DATA.BIN").read_bytes(), b"keep save")
                # The .nup moved: no stage is made again but the link, and the state and the index name the new place
                moved = root / "elsewhere" / "source.nup"; moved.parent.mkdir(); nup.rename(moved)
                calls.clear(); backend.build(bundle, moved, out)
                self.assertEqual(calls, ["build"])
                self.assertEqual(json.loads((out / "work/game/romfs/index.json").read_text())["nup_path"], str(moved.resolve()))
                self.assertEqual(json.loads((out / backend.STATE).read_text())["nup"], str(moved.resolve()))
                # A setup that ended in stage 3 left a cache cut short: it goes, and an existing game asks for 2 GiB more
                (out / "work/game/romfs/index.json").unlink(); (out / "work/game/romfs/cache.bin").rename(out / "work/game/romfs/cache.bin.part")
                calls.clear(); backend.build(bundle, moved, out)
                self.assertEqual((calls, reserves), (["prepare-romfs", "build"], [8, 2]))
                self.assertFalse(list((out / "work/game").glob("romfs-incomplete-*")))
                # The last setup's record without its text, as a power cut leaves it: everything is checked, nothing lost,
                # and a file that this version no longer has goes with the others
                for torn in (b"", b"\0" * 600, b'{"format": "hwaoi-local-bu'):
                    (out / backend.STATE).write_bytes(torn); self.put(out, "runtime/old.c", b"of an older version")
                    calls.clear(); backend.build(bundle, moved, out)
                    self.assertEqual(calls, ["generate", "build"])
                    self.assertEqual(json.loads((out / backend.STATE).read_text())["status"], "complete")
                    self.assertFalse((out / "runtime/old.c").exists())
                    self.assertEqual((out / "work/saves/DATA.BIN").read_bytes(), b"keep save")
                    self.assertIn("volume=42", ini.read_text())
                nup = moved; identity["toc"] = "another source"
                with self.assertRaisesRegex(ValueError, "different source"):
                    backend.build(bundle, nup, out)


if __name__ == "__main__":
    unittest.main()
