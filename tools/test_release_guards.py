import ast
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import urllib.error
from pathlib import Path
from types import SimpleNamespace
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_content
import engine
import engine_tests
import release

ROOT = Path(__file__).resolve().parents[1]


def bundle_fixture(root: Path, **extra) -> None:
    """An engine folder whose versions match this release (bundle.json + source/VERSION)."""
    (root / "source").mkdir(parents=True, exist_ok=True)
    (root / "source/VERSION").write_text(release.version() + "\n", encoding="utf-8")
    info = {"version": release.version(), "aod_prepare_version": int(release.PREPARE_VERSION), **extra}
    (root / "bundle.json").write_text(json.dumps(info), encoding="utf-8")


def translator_fixture(root: Path, xlate: Path) -> dict:
    """A translator build in xlate from a made-up engine at root, with a complete and true build report (what
    engine.translator_stale reads); called again, it puts every source and file back as built."""
    tools = root / "tools"
    patches = tools / "xlate/hwaoi-patches"
    patches.mkdir(parents=True, exist_ok=True)
    (tools / "vendor/ryujinx").mkdir(parents=True, exist_ok=True)   # the translator's licence, which the stage ships
    (tools / "vendor/ryujinx/LICENSE.txt").write_text("MIT licence fixture")
    (root / "tests").mkdir(exist_ok=True)
    sources = {tools / "build_xlate_hwaoi.py": "# builder\n", tools / "xlate_smoke.py": "# smoke\n",
               root / "tests/typed_storage_address_probe.cs": "// probe\n",
               tools / "build_xlate.py": "def identity(defined_float_minmax=False):\n    return 'upstream-1'\n",
               patches / "0001-a.patch": "one", patches / "0002-b.patch": "two"}
    for p in patches.glob("*.patch"):
        p.unlink()
    for p, text in sources.items():
        p.write_text(text)
    (xlate / "lib").mkdir(parents=True, exist_ok=True)
    for p in (xlate / "lib").iterdir():
        p.unlink()
    (xlate / "totk_xlate").write_bytes(b"apphost")
    (xlate / "lib/Ryujinx.Graphics.Shader.dll").write_bytes(b"shader dll")
    (xlate / "totk_xlate.deps.json").write_text(json.dumps({"libraries": {
        "totk_xlate/1.0.0": {"type": "project"}, "Gommon/2.8.1.2": {"type": "package"},
        "Humanizer.Core.it/3.0.10": {"type": "package"},
        "runtimepack.Microsoft.NETCore.App.Runtime.linux-x64/10.0.16": {"type": "runtimepack"}}}))

    def sha(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    report = {"status": "pass",
              "inputs": {"builder_sha256": sha(tools / "build_xlate_hwaoi.py"),
                         "smoke_source_sha256": sha(tools / "xlate_smoke.py"),
                         "typed_storage_probe_sha256": sha(root / "tests/typed_storage_address_probe.cs"),
                         "upstream_source_identity": "upstream-1", "defined_float_minmax": False,
                         "hwaoi_patches": [{"name": p.name, "sha256": sha(p)} for p in sorted(patches.glob("*.patch"))]},
              "deployment_files": {p.relative_to(xlate).as_posix(): sha(p) for p in xlate.rglob("*")
                                   if p.is_file() and p.name != "build-report.json"}}
    (xlate / "build-report.json").write_text(json.dumps(report))
    return report


def nuget_fixture(tc: Path) -> Path:
    """The NuGet packages translator_fixture's translator was built with, as far as their licences go."""
    packages = tc / "NuGet/packages"
    for name, text in (("microsoft.netcore.app.runtime.linux-x64/10.0.16/LICENSE.TXT", ".NET's licence"),
                       ("microsoft.netcore.app.runtime.linux-x64/10.0.16/THIRD-PARTY-NOTICES.TXT", ".NET's notices"),
                       ("gommon/2.8.1.2/content/LICENSE", "Gommon's licence"), ("humanizer.core.it/3.0.10/logo.png", "")):
        (packages / name).parent.mkdir(parents=True, exist_ok=True)
        (packages / name).write_text(text)
    return packages


def program_fixture(cet: bool, wide: bool = True) -> bytes:
    """The headers of a Windows program with one section and a debug directory of two entries: a CodeView one, and the
    extended DLL characteristics (kind 20) with the shadow stack mark set or not."""
    optional = 240 if wide else 224
    head = bytearray(0x400)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x80)
    struct.pack_into("<4sHHIIIHH", head, 0x80, b"PE\0\0", 0x8664, 1, 0, 0, 0, optional, 0)
    struct.pack_into("<H", head, 0x98, 0x20B if wide else 0x10B)
    struct.pack_into("<II", head, 0x98 + (112 if wide else 96) + 48, 0x1010, 56)
    struct.pack_into("<8sIIII", head, 0x98 + optional, b".rdata", 0x200, 0x1000, 0x200, 0x400)
    data = bytearray(0x200)
    struct.pack_into("<IIHHIIII", data, 0x10, 0, 0, 0, 0, 2, 4, 0x1100, 0x500)
    struct.pack_into("<IIHHIIII", data, 0x10 + 28, 0, 0, 0, 0, 20, 4, 0x1104, 0x504)
    struct.pack_into("<II", data, 0x100, 0xFFFFFFFF, 1 if cet else 0)
    return bytes(head + data)


class AchievementTests(unittest.TestCase):
    """packaging/achievements.json goes live with a release and nobody checks it in between (RecompLauncher's guide)."""
    # The events in the order of their numbers, from 1. Players' unlocks are stored by number: a new achievement goes at the
    # end, and nothing here is changed or taken out once a release had it. A removed one leaves its event here.
    EVENTS = """
        story:1 story:3 story:5 story:8 story:9 story:11 story:13 story:15 story:17 story:20 story:21 story:25
        story:28 story:31 challenges:10 challenges:50 challenges:100 quests:50 quests:150 quests:300 asides:10
        asides:40 allies:5 allies:10 allies:19 level:20 level:40 level:60 allies.40:10 level:100 kos:1000 kos:10000
        kos:30000 kos:100000 sync_strikes:1 sync_strikes:100 special_attacks:100 weak_points:100 weak_points:500
        interrupts:200 dodges:50 guards:10 chains:50 fuse_attacks:50 bombs:100 ignited:500 frozen:200 shocked:50
        repelled:10 balloons:1 boulders:20 capsules:50 outposts:25 outposts:100 chests:100 trees:300 poes:1000
        camps:10 timed_missions:25 enhancements:50 arts:5 rupees_earned:100000 rupees_spent:100000 distance:100000
        distance:250000""".split()

    def test_a_number_keeps_its_achievement(self):
        listed = json.loads((release.ROOT / "packaging/achievements.json").read_text(encoding="utf-8"))
        self.assertEqual([self.EVENTS[a["id"] - 1] for a in listed], [a["event"] for a in listed])
        self.assertEqual(len({a["id"] for a in listed}), len(listed))
        self.assertEqual(release.manifest()["achievements"], listed)

    def test_recomplauncher_takes_the_whole_list(self):
        """One wrong entry and it uses none of them; the recomplauncher workflow checks the file against its schema too."""
        listed = release.manifest()["achievements"]
        self.assertLessEqual(len(listed), 300)
        for key in ("title", "description", "event"):
            self.assertEqual(len({a[key] for a in listed}), len(listed), key)
        for a in listed:
            with self.subTest(a=a["id"]):
                self.assertLessEqual(a.keys(), {"id", "title", "description", "points", "type", "bonus", "event", "icon"})
                self.assertIn(a["points"], (5, 10, 25, 50))
                self.assertIn(a.get("type", "progression"), ("progression", "win"))
                self.assertTrue(0 < len(a["title"]) <= 80 and 0 < len(a["description"]) <= 240)
                self.assertRegex(a["event"], r"^[a-z0-9_.:]{1,47}$")
        self.assertEqual([a["event"] for a in listed if a.get("type") == "win"], ["story:28"])


class StageGuardTests(unittest.TestCase):
    def test_a_net_program_marked_for_shadow_stacks_is_named(self):
        """.NET 10's programs carry that mark by default and then end at their start on a Windows 10 without later
        updates: the translator did, so no shader was ever drawn there (the audit of 2026-12-23)."""
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            (bundle / "translator").mkdir()
            (bundle / "nintendo").mkdir()
            program, helper = bundle / "translator/totk_xlate.exe", bundle / "nintendo/AgeOfDecomp.Nintendo.exe"
            helper.write_bytes(program_fixture(False, wide=False))
            for cet, wide in ((False, True), (True, True), (True, False)):
                program.write_bytes(program_fixture(cet, wide))
                self.assertEqual(engine.cet_programs(bundle), ["translator/totk_xlate.exe"] if cet else [])
                self.assertEqual(release.marked_programs(bundle), engine.cet_programs(bundle))
            helper.write_bytes(b"not a program")
            with self.assertRaises(SystemExit):
                engine.cet_programs(bundle)
        # The two builds that would set it again.
        self.assertIn('"-p:CETCompat=false"', (ROOT / "engine/source/tools/build_xlate_hwaoi.py").read_text(encoding="utf-8"))
        self.assertIn("<CETCompat>false</CETCompat>",
                      (ROOT / "apps/nintendo-bridge/AgeOfDecomp.Nintendo.csproj").read_text(encoding="utf-8"))

    def test_dirty_engine_is_refused_before_stage_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root / "stage"
            stage.mkdir()
            sentinel = stage / "keep"
            sentinel.write_text("keep")
            with patch.object(engine, "ENGINE", root), patch.object(engine, "STAGE", stage), \
                    patch.object(engine, "git", return_value=SimpleNamespace(stdout=" M runtime/a.c\n")):
                with self.assertRaises(SystemExit):
                    engine.cmd_stage(SimpleNamespace(allow_dirty=False))
            self.assertEqual(sentinel.read_text(), "keep")

    def test_a_translator_built_from_other_sources_is_refused_before_stage_is_removed(self):
        """engine.translator_stale: the build report's digests against the sources and the deployed files (2026-12-03:
        a translator of 2026-11-21, from patch 0003 as it was before 0.3.9, was staged and called ok; the third audit
        round: a report with the patch list alone passed whatever the builder was, a changed or removed DLL passed, and
        a report that was a list stopped stage with a trace)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tc, xlate, stage = root / "tc", root / "xlate", root / "stage"
            for tool in ("python/bin/python3", "llvm/bin/clang"):
                (tc / tool).parent.mkdir(parents=True, exist_ok=True)
                (tc / tool).touch()
            report = translator_fixture(root, xlate)
            patches = root / "tools/xlate/hwaoi-patches"
            stage.mkdir()
            (stage / "keep").write_text("keep")
            with patch.object(engine, "ENGINE", root), patch.object(engine, "TC", tc), \
                    patch.object(engine, "XLATE_OUT", xlate), patch.object(engine, "XLATE_EXE", "totk_xlate"), \
                    patch.object(engine, "STAGE", stage), patch.object(engine, "WIN", False), \
                    patch.object(engine, "git", return_value=SimpleNamespace(stdout="")):
                self.assertEqual(engine.translator_stale(), "")

                def stale_and_refused(expected):
                    self.assertIn(expected, engine.translator_stale())
                    with self.assertRaises(SystemExit):
                        engine.cmd_stage(SimpleNamespace(allow_dirty=False))

                def restore():
                    translator_fixture(root, xlate)
                    self.assertEqual(engine.translator_stale(), "")

                (patches / "0002-b.patch").write_text("two, changed")
                (patches / "0003-c.patch").write_text("new")
                self.assertEqual(engine.translator_stale(), "0002-b.patch, 0003-c.patch")
                (patches / "0003-c.patch").unlink()
                restore()
                (root / "tools/build_xlate_hwaoi.py").write_text("# another builder\n")
                stale_and_refused("build_xlate_hwaoi.py")
                restore()
                (root / "tools/build_xlate.py").write_text("def identity(defined_float_minmax=False):\n    return 'other'\n")
                stale_and_refused("the upstream translator sources")
                restore()
                (xlate / "lib/Ryujinx.Graphics.Shader.dll").write_bytes(b"another dll")
                stale_and_refused("its files (lib/Ryujinx.Graphics.Shader.dll)")
                restore()
                (xlate / "lib/Ryujinx.Graphics.Shader.dll").unlink()
                stale_and_refused("its files (lib/Ryujinx.Graphics.Shader.dll)")
                restore()
                (xlate / "lib/extra.dll").write_bytes(b"not built")
                stale_and_refused("its files (lib/extra.dll)")
                (xlate / "lib/extra.dll").unlink()
                restore()
                # A report without one of the fields the check needs, or of another kind: not proven either.
                for key in ("builder_sha256", "upstream_source_identity", "hwaoi_patches"):
                    partial = json.loads(json.dumps(report))
                    del partial["inputs"][key]
                    (xlate / "build-report.json").write_text(json.dumps(partial))
                    stale_and_refused("without the sources and files")
                for other in ([], {"status": "pass", "inputs": report["inputs"]}, "pass"):
                    (xlate / "build-report.json").write_text(json.dumps(other))
                    stale_and_refused("build report")
                # A build that stopped before its report, or left half of it: not proven to come from these sources.
                for text in (None, '{"status": "pass", "inp'):
                    if text is None:
                        (xlate / "build-report.json").unlink()
                    else:
                        (xlate / "build-report.json").write_text(text)
                    stale_and_refused("no complete build report")
            self.assertEqual((stage / "keep").read_text(), "keep")

    def test_allowed_dirty_engine_is_recorded_in_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tc, xlate, stage = root / "tc", root / "xlate", root / "stage"
            for tool in ("python/bin/python3", "llvm/bin/clang", "bin/ninja"):   # the Linux bundle's whole compiler
                (tc / tool).parent.mkdir(parents=True, exist_ok=True)
                (tc / tool).touch()
            translator_fixture(root, xlate)
            nuget_fixture(tc)
            with patch.object(engine, "ENGINE", root), patch.object(engine, "TC", tc), \
                    patch.object(engine, "XLATE_OUT", xlate), patch.object(engine, "XLATE_EXE", "totk_xlate"), \
                    patch.object(engine, "STAGE", stage), patch.object(engine, "WIN", False), \
                    patch.object(engine, "git", return_value=SimpleNamespace(stdout=" M runtime/a.c\n")), \
                    patch.object(engine, "source_files", return_value=[]), patch.object(engine, "LINUX_LICENSES", ()), \
                    patch.object(engine, "copy_tree"), patch.object(engine, "stage_runtime_lib"), \
                    patch.object(engine, "run", return_value=SimpleNamespace(returncode=0)):
                engine.cmd_stage(SimpleNamespace(allow_dirty=True))
            info = json.loads((stage / "bundle.json").read_text())
            self.assertTrue(info["dirty"])
            self.assertEqual(info["source_revision"], engine.engine_revision(info["files"]))
            self.assertEqual((stage / "source/VERSION").read_text(encoding="utf-8").strip(), release.version())

    def test_a_linux_stage_without_the_translators_licences_stops(self):
        # Up to 0.4.9 the AppImage carried .NET and four NuGet libraries with the translator, and no word of their
        # licences: only the Windows side of the stage asked for .NET's
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tc, xlate, stage = root / "tc", root / "xlate", root / "stage"
            for tool in ("python/bin/python3", "llvm/bin/clang", "bin/ninja"):
                (tc / tool).parent.mkdir(parents=True, exist_ok=True)
                (tc / tool).touch()
            translator_fixture(root, xlate)
            packages = nuget_fixture(tc)

            def staged():
                with patch.object(engine, "ENGINE", root), patch.object(engine, "TC", tc), \
                        patch.object(engine, "XLATE_OUT", xlate), patch.object(engine, "XLATE_EXE", "totk_xlate"), \
                        patch.object(engine, "STAGE", stage), patch.object(engine, "WIN", False), \
                        patch.object(engine, "git", return_value=SimpleNamespace(stdout="")), \
                        patch.object(engine, "source_files", return_value=[]), patch.object(engine, "LINUX_LICENSES", ()), \
                        patch.object(engine, "copy_tree"), patch.object(engine, "stage_runtime_lib"), \
                        patch.object(engine, "run", return_value=SimpleNamespace(returncode=0)):
                    engine.cmd_stage(SimpleNamespace(allow_dirty=False))
                return {p.name: p.read_text(encoding="utf-8") for p in (stage / "licenses").iterdir()}

            texts = staged()
            self.assertEqual(set(texts), {"ryujinx-LICENSE.txt", "dotnet-LICENSE.TXT", "dotnet-THIRD-PARTY-NOTICES.TXT",
                                          "Gommon-LICENSE.txt", "Humanizer-LICENSE.txt"})
            self.assertEqual(texts["Gommon-LICENSE.txt"], "Gommon's licence")
            self.assertIn("Inflector", texts["Humanizer-LICENSE.txt"])
            for gone, named in (("microsoft.netcore.app.runtime.linux-x64/10.0.16/LICENSE.TXT", "dotnet-LICENSE.TXT"),
                                ("gommon/2.8.1.2/content/LICENSE", "Gommon 2.8.1.2")):
                (packages / gone).unlink()
                said = io.StringIO()
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(said):
                    staged()
                self.assertIn(named, said.getvalue())
                nuget_fixture(tc)
            # A version whose licence nobody looked at
            with patch.dict(engine.NUGET_TEXTS, Humanizer="3.0.9"), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                staged()
        for name in engine.NUGET_TEXTS:
            self.assertIn("Copyright", (ROOT / f"packaging/licenses/nuget/{name}.txt").read_text(encoding="utf-8"))

    def test_stage_builds_the_runtime_library_with_the_bundles_compiler(self):
        # engine.py stage_runtime_lib: build_game.py --make-runtime-lib with the stage's own LLVM, deps and Ninja; a
        # Linux bundle's LLVM has no llvm-ar, so the developer's toolchain/tools/llvm-ar is named. A build that leaves no
        # library stops the stage instead of shipping a bundle without it.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); stage = root / "stage"; tc = root / "tc"; (stage / "source").mkdir(parents=True)
            commands = []
            stale = root / "out" / "engine" / "runtime-lib-linux" / "obj" / "runtime" / "a.o"   # an earlier toolchain's
            stale.parent.mkdir(parents=True); stale.write_bytes(b"old object")
            def build(command, **kwargs):
                commands.append([str(c) for c in command])
                self.assertFalse(stale.exists())   # every stage compiles the library from nothing
                out = Path(command[command.index("--out") + 1]); out.mkdir(parents=True, exist_ok=True)
                (out / "libtotkrt.a").write_bytes(b"!<arch>\n"); (out / "libtotkrt.json").write_text("{}")
                return SimpleNamespace(returncode=0)
            with patch.object(engine, "ROOT", root), patch.object(engine, "STAGE", stage), patch.object(engine, "TC", tc), \
                    patch.object(engine, "WIN", False), patch.object(engine, "OSNAME", "linux"), \
                    patch.object(engine, "run", side_effect=build):
                engine.stage_runtime_lib()
            command = commands[0]
            self.assertIn("--make-runtime-lib", command)
            self.assertEqual(Path(command[command.index("--toolchain") + 1]), stage / "llvm")
            self.assertEqual(Path(command[command.index("--sysroot") + 1]), stage / "llvm" / "sysroot")
            self.assertEqual(Path(command[command.index("--ar") + 1]), tc / "tools" / "llvm-ar")
            self.assertEqual((stage / "runtime-lib" / "libtotkrt.a").read_bytes(), b"!<arch>\n")
            self.assertTrue((stage / "runtime-lib" / "libtotkrt.json").is_file())
            shutil.rmtree(stage / "runtime-lib"); shutil.rmtree(root / "out")
            with patch.object(engine, "ROOT", root), patch.object(engine, "STAGE", stage), patch.object(engine, "TC", tc), \
                    patch.object(engine, "WIN", False), patch.object(engine, "OSNAME", "linux"), \
                    patch.object(engine, "run", return_value=SimpleNamespace(returncode=0)), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    engine.stage_runtime_lib()

    def test_engine_revision_follows_only_what_makes_the_game(self):
        base = {"source/runtime/a.c": "1", "source/compiler/backend.py": "2", "source/tools/build_game.py": "3",
                "source/VERSION": "v1", "source/tests/t.py": "4", "source/README.md": "5", "python/python.exe": "6",
                "source/tools/perf_summary.py": "7", "source/tools/hwrecomp/nup.py": "8", "deps/bin/SDL3.dll": "9",
                "runtime-lib/libtotkrt.a": "10"}
        rev = engine.engine_revision(base)
        self.assertEqual(len(rev), 40)
        # a release that changes only the version, a test, a notice, the bundled tools or a developer's script keeps the
        # engine's id, and so does the same source built once more (our SDL3.dll, the runtime library)
        for path in ("source/VERSION", "source/tests/t.py", "source/README.md", "python/python.exe",
                     "source/tools/perf_summary.py", "deps/bin/SDL3.dll", "runtime-lib/libtotkrt.a"):
            self.assertEqual(engine.engine_revision({**base, path: "changed"}), rev, path)
        self.assertEqual(engine.engine_revision({**base, "source/tests/new.py": "7"}), rev)
        # anything that goes into the game changes it
        for path in ("source/runtime/a.c", "source/compiler/backend.py", "source/tools/build_game.py",
                     "source/tools/hwrecomp/nup.py"):
            self.assertNotEqual(engine.engine_revision({**base, path: "changed"}), rev, path)
        self.assertNotEqual(engine.engine_revision({**base, "source/recomp/new.py": "8"}), rev)
        # a new compiler or library: up to 0.4.9 a release with only a newer SDL told our launcher's players nothing
        for name in engine.GAME_PINS:
            url, _, *named = engine.PINS[name]
            with patch.dict(engine.PINS, {name: (url, "f" * 64, *named)}):
                self.assertNotEqual(engine.engine_revision(base), rev, name)
        with patch.dict(engine.PINS, {"ninja": ("", "f" * 64)}):
            self.assertEqual(engine.engine_revision(base), rev)

    def test_every_tool_a_setup_runs_counts_for_the_engine_revision(self):
        # SETUP_TOOLS against the imports of what a setup runs: a new one left out would change the game unseen
        source = engine.ENGINE
        todo, seen = [source / p for p in ("compiler/backend.py", "tools/hwaoi.py", "tools/build_game.py", "recomp/gen.py",
                                           "tools/build_xlate_hwaoi.py")], set()
        while todo:
            path = todo.pop()
            if path in seen:
                continue
            seen.add(path)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module, *(f"{node.module}.{a.name}" for a in node.names)] \
                    if isinstance(node, ast.ImportFrom) and node.module else []
                todo += [p for n in names for folder in ("tools", "recomp", ".")
                         if (p := (source / folder / (n.replace(".", "/") + ".py"))).is_file()]
        used = {p.relative_to(source / "tools").as_posix() for p in seen if p.is_relative_to(source / "tools")}
        self.assertLessEqual({"hwaoi_aoc.py", "romfs_index.py", "hwrecomp/nup.py"}, used)
        smoke = {"xlate_smoke.py"}   # the translator's check after its build
        counted = lambda name: name in engine.SETUP_TOOLS or name.split("/")[0] + "/" in engine.SETUP_TOOLS
        self.assertEqual({name for name in used if not counted(name)}, smoke)
        for name in engine.SETUP_TOOLS:
            self.assertTrue((source / "tools" / name).exists(), name)

    def test_the_bundle_leaves_the_translator_sources_out_and_its_paths_fit_windows(self):
        # GitHub #110: Windows' own "Extract all" left out a Ryujinx source 154 characters long in the zip, and the
        # setup stopped at its first check. The translator is built on the developer's PC; the bundle carries it built.
        files = list(engine.source_files())
        self.assertFalse([f for f in files if f.startswith("tools/vendor/ryujinx/")])
        self.assertTrue(any(f.startswith("tools/vendor/macnativegames/") for f in files))   # not all of tools/vendor/
        self.assertTrue((engine.ENGINE / "tools/vendor/ryujinx/LICENSE.txt").is_file())   # staged in licenses/
        top = "AgeOfDecomp-v0.0.0-Windows-x64/engine/source/"
        longest = max(files, key=len)
        self.assertLessEqual(len(top + longest), release.MAX_ZIP_PATH, longest)

    def test_a_release_path_longer_than_windows_extracts_is_found(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "short.txt").write_text("x")
            deep = folder / ("d" * 60) / ("e" * 60)
            deep.mkdir(parents=True)
            (deep / "long.txt").write_text("x")
            found = release.too_long(folder, "AgeOfDecomp-v0.0.0-Windows-x64")
            self.assertEqual(len(found), 1)
            self.assertTrue(found[0].endswith("long.txt") and len(found[0]) > release.MAX_ZIP_PATH)


class FetchTests(unittest.TestCase):
    """engine.fetch: a failed download, or a file that is not the pinned one, is tried again (CI on 2026-12-01)."""

    GOOD = b"pinned bytes"

    def pins(self, root: Path):
        pin = ("https://example.invalid/x.zip", hashlib.sha256(self.GOOD).hexdigest())
        return patch.multiple(engine, DL=root, PINS={"x": pin}, FETCH_WAIT_S=0)

    def writes(self, data: bytes):
        def download(url, part):
            part.write_bytes(data)
        return download

    @staticmethod
    def fails(code=None):
        def download(url, part):
            if code is None:
                raise urllib.error.URLError("connection reset")
            raise urllib.error.HTTPError(url, code, "jwt:expired", {}, None)
        return download

    def run_fetch(self, *steps):
        calls = iter(steps)
        with tempfile.TemporaryDirectory() as tmp, self.pins(Path(tmp)), \
                patch.object(engine, "download", side_effect=lambda url, part: next(calls)(url, part)) as dl, \
                patch.object(engine, "log"):
            try:
                path = engine.fetch("x")
                return path.read_bytes(), dl.call_count, sorted(f.name for f in Path(tmp).iterdir())
            except SystemExit:
                return None, dl.call_count, sorted(f.name for f in Path(tmp).iterdir())

    def test_a_failed_download_is_tried_again(self):
        data, calls, files = self.run_fetch(self.fails(), self.fails(618), self.writes(self.GOOD))
        self.assertEqual((data, calls, files), (self.GOOD, 3, ["x.zip"]))

    def test_a_file_that_is_not_the_pinned_one_is_downloaded_again(self):
        data, calls, files = self.run_fetch(self.writes(b"cut"), self.writes(self.GOOD))
        self.assertEqual((data, calls, files), (self.GOOD, 2, ["x.zip"]))

    def test_a_missing_file_is_not_asked_for_again(self):
        data, calls, _ = self.run_fetch(self.fails(404), self.writes(self.GOOD))
        self.assertEqual((data, calls), (None, 1))

    def test_it_stops_after_the_last_attempt_and_keeps_no_wrong_file(self):
        data, calls, files = self.run_fetch(*[self.writes(b"wrong")] * engine.FETCH_ATTEMPTS)
        self.assertEqual((data, calls, files), (None, engine.FETCH_ATTEMPTS, []))
        data, calls, _ = self.run_fetch(*[self.fails(618)] * engine.FETCH_ATTEMPTS)
        self.assertEqual((data, calls), (None, engine.FETCH_ATTEMPTS))

    def test_download_resumes_a_part_file_when_the_server_takes_the_range(self):
        class Answer(io.BytesIO):
            def __init__(self, status, data):
                super().__init__(data)
                self.status = status

        for status, body, want in ((206, b" bytes", b"pinned bytes"), (200, b"pinned bytes", b"pinned bytes")):
            with tempfile.TemporaryDirectory() as tmp, patch.object(engine, "log"):
                part = Path(tmp) / "x.zip.part"
                part.write_bytes(b"pinned")
                with patch.object(engine.urllib.request, "urlopen", return_value=Answer(status, body)) as urlopen:
                    engine.download("https://example.invalid/x.zip", part)
                self.assertEqual(urlopen.call_args.args[0].get_header("Range"), "bytes=6-")
                self.assertEqual(part.read_bytes(), want, status)

    def test_download_keeps_a_whole_part_file_on_416(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(engine, "log"):
            part = Path(tmp) / "x.zip.part"
            part.write_bytes(self.GOOD)
            err = urllib.error.HTTPError("u", 416, "range", {}, None)
            with patch.object(engine.urllib.request, "urlopen", side_effect=err):
                engine.download("https://example.invalid/x.zip", part)
            self.assertEqual(part.read_bytes(), self.GOOD)


class ReleaseGuardTests(unittest.TestCase):
    def test_manifest_asks_for_the_copy_as_a_named_input(self):
        # Named inputs are RecompLauncher's one way to ask for a file (0.90 beta 68; its Easy Setup of beta 65/66
        # refused a `game` profile next to named inputs, player report RL-1), so the copy is the first required
        # input of our own, which RecompLauncher keeps as the game's copy, and both steps use it.
        m = release.manifest()
        self.assertNotIn("game", m)
        first = m["inputs"][0]
        self.assertEqual((first["id"], first.get("optional", False), first.get("shared", "")), ("nup", False, ""))
        self.assertEqual(first["formats"], [{"type": "file", "extensions": ["nup"]}])
        self.assertIn("{input:nup}", m["prepare"]["args"])
        self.assertIn("--game={input:nup}", m["start"]["args"])
        self.assertNotIn("{game}", json.dumps(m))

    def test_manifest_reads_in_the_recomplauncher_players_have(self):
        # RecompLauncher 0.90 beta 68, what players have since 2026-11-23: an input may carry `check`, and the setup
        # step has neither `timeout` nor `version` (its schema refuses both). The player's .nup is checked by its
        # build ID when it is picked.
        m = release.manifest()
        for row in m["inputs"]:
            self.assertLessEqual(set(row), {"id", "label", "role", "optional", "shared", "formats", "destination",
                                            "check"}, row["id"])
            for f in row.get("formats", []):
                self.assertLessEqual(set(f), {"type", "extensions", "requires"}, row["id"])
        self.assertNotIn("timeout", m["prepare"])
        self.assertNotIn("version", m["prepare"])
        self.assertEqual(m["prepare"]["done"], [f"{{install}}/game/aod-ready-v{release.PREPARE_VERSION}.json"])
        # the whole ModuleId of the update's main (`aod-nup build-id <dump>` prints it)
        self.assertRegex(release.BUILD_ID, r"^[0-9a-f]{40}$")
        self.assertEqual(m["inputs"][0]["check"], {"nup_build_id": release.BUILD_ID})

    def test_play_says_it_goes_straight_into_the_game(self):
        # RecompLauncher's guide after 64fb72f (#1852): Launcher Support's Straight to Game needs `"opens": "game"`
        # in `start`; without it, or with "launcher", the page shows no Full Support. `--play` starts the game without
        # the launcher's window. 0.95 Beta 2 reads the profile without the key's meaning (no deny_unknown_fields).
        m = release.manifest()
        self.assertEqual(m["start"].get("opens"), "game")
        self.assertIn("--play", m["start"]["args"])
        self.assertNotIn("games", m)

    def test_the_setup_step_runs_the_program_players_start(self):
        # RecompLauncher's guide (beta 68): "Ship one program, and keep it the one players start". AgeOfDecomp.exe
        # runs `cli prepare …` without a window; the AppImage's AppRun hands `cli …` to aod-cli inside it.
        m = release.manifest()
        self.assertEqual(m["prepare"]["program"], m["start"]["program"])
        self.assertEqual(m["prepare"]["program"][0], "AgeOfDecomp.exe")
        self.assertEqual(m["prepare"]["args"][:2], ["cli", "prepare"])

    def test_manifest_says_what_the_pc_needs_for_the_builds_we_ship(self):
        # RecompLauncher's `system` (SDK guide after beta 66): one part per system a release ships a build for. Linux's
        # glibc is the floor `release.py linux` checks every program of the AppImage against.
        system = release.manifest()["system"]
        self.assertEqual({k: system[k] for k in ("windows", "linux")},
                         {"windows": {"version": "10", "graphics": {"vulkan": "1.3"}},
                          "linux": {"glibc": "2.34", "graphics": {"vulkan": "1.3"}}})
        self.assertEqual(system["minimum"]["cpu_features"], ["avx2"])   # build_game.py's -march=x86-64-v3
        self.assertEqual((system["minimum"]["ram"], system["recommended"]["ram"]), ("16 GB", "32 GB"))
        self.assertEqual(release.LINUX_GLIBC, (2, 34))

    def test_every_exit_code_players_can_meet_has_its_text(self):
        codes = release.manifest()["exit_codes"]
        source = ROOT / "engine/source/runtime/dispatch.h"
        lost = re.search(r"#define RT_EXIT_DEVICE_LOST (\d+)", source.read_text(encoding="utf-8")).group(1)
        rust = (ROOT / "apps/launcher/src-tauri/src/game.rs").read_text(encoding="utf-8")
        restart = re.search(r"pub const RESTART_EXIT: i32 = (\d+);", rust).group(1)
        self.assertLessEqual({"0", "64", "65", "70", "71", lost, restart}, set(codes))
        # the words RecompLauncher's crash window looks for to offer the setup button, which has this name
        for code, start in (("64", "The game is not built yet"), ("65", "Game files not found")):
            self.assertTrue(codes[code].startswith(start), codes[code])
            self.assertIn("Press Set Up Your Game Copy", codes[code])

    def test_every_exit_code_arrives_whole_on_linux_and_is_no_windows_crash(self):
        # RecompLauncher's guide after c88211b (#1742): Linux and Mac keep a code's last 8 bits, also for a Windows game
        # under Proton, so a code players should have explained is 1 to 125, and 3, 5 and 9 are what a crashed Windows
        # game can come in as (0xC0000005 as 5). "0" is the normal end ("ok").
        for code, text in release.manifest()["exit_codes"].items():
            if code == "0":
                self.assertEqual(text, "ok")
                continue
            self.assertTrue(code.isdigit() and 1 <= int(code) <= 125, code)
            self.assertNotIn(int(code), (3, 5, 9), code)

    def test_a_windows_bundle_without_amds_fsr_files_is_not_released(self):
        # RecompLauncher's guide after 55d92d5 (#1824): a release holds what it may ship, and only files it may not ship
        # (NVIDIA's) are downloaded. AMD's two FSR DLLs are MIT: the bundle carries them, fsr.rs copies the same ones.
        rust = (ROOT / "apps/launcher/src-tauri/src/fsr.rs").read_text(encoding="utf-8")
        for pin, name in engine.FSR_DLLS.items():
            self.assertIn(f'("{name}", ', rust)
            self.assertIn(f'"{engine.PINS[pin][1]}"', rust)
            self.assertEqual(engine.PINS[pin][0].rsplit("/", 1)[1], name)
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            self.assertEqual(release.missing_fsr(bundle), list(engine.FSR_DLLS.values()))
            (bundle / "fsr").mkdir()
            for name in engine.FSR_DLLS.values():
                (bundle / "fsr" / name).write_bytes(b"MZ")
            self.assertEqual(release.missing_fsr(bundle), [])

    def test_release_notes_join_the_changelogs_wrapped_lines(self):
        # GitHub keeps a release body's line breaks: `release.py notes` puts each list item and paragraph on one line.
        log = ("# Changelog\n\nIntro.\n\n**Not tested here:** no Radeon\nhere. Every release's notes say so.\n\n"
               "## 9.9.9 (2026-01-01)\n\nBuild again once. Setup\nkeeps your saves.\n\n### Fixes\n"
               "- One fix that is long\n  and wraps.\n- Another:\n  - its first part\n    wraps too.\n  - Its second.\n\n"
               "  And what it means\n  for both.\n- The last.\n\n## 9.9.8 (2025-12-31)\n- Old.\n")
        self.assertEqual(release.release_notes(log, "9.9.9"),
                         "Build again once. Setup keeps your saves.\n\n### Fixes\n- One fix that is long and wraps.\n"
                         "- Another:\n  - its first part wraps too.\n  - Its second.\n\n  And what it means for both.\n"
                         "- The last.\n\n" + release.COMMUNITY + "\n\n**Not tested here:** no Radeon here.\n")
        self.assertIn("https://discord.gg/", release.COMMUNITY)

    def test_every_release_says_what_is_not_tested_here(self):
        # Senpai has no Linux PC, SteamOS device, Radeon or PlayStation controller: every release's notes say so.
        log = (ROOT / "docs/CHANGELOG.md").read_text(encoding="utf-8")
        note = release.untested_note(log)
        for words in ("Linux", "SteamOS", "Radeon", "PlayStation", "game-*.log"):
            self.assertIn(words, note)
        self.assertTrue(release.release_notes(log, release.version()).rstrip("\n").endswith(note))
        with self.assertRaises(SystemExit):
            release.release_notes("# Changelog\n\n## 9.9.9 (2026-01-01)\n- A fix.\n", "9.9.9")

    def test_release_notes_print_as_utf8_on_a_cp1252_console(self):
        # Windows' console is cp1252 when Python is not run with -X utf8, and the notes have "→" and "…".
        import io
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        with patch.object(release, "release_notes", return_value="System → Updates …\n"), \
                patch.object(sys, "stdout", console):
            release.cmd_notes(SimpleNamespace(out=None))
        self.assertEqual(raw.getvalue().decode("utf-8"), "System → Updates …\n")

    def test_apprun_sends_the_headless_starts_to_aod_cli(self):
        # RecompLauncher's setup step (`cli prepare …`) and its start (`--play …`) must not need the launcher's window
        # (WebKitGTK): a Steam Deck has none. The AppRun hands both to aod-cli, which takes both (lib.rs headless).
        text = (ROOT / "packaging/linux/AppRun").read_text(encoding="utf-8")
        self.assertIn('if [ "$1" = "cli" ]; then\n    exec "$HERE/aod-cli" "$@"', text)
        self.assertIn('if [ "$arg" = "--play" ]; then\n        exec "$HERE/aod-cli" "$@"', text)
        self.assertNotIn("APPIMAGE", text.split("\n", 3)[3])   # RecompLauncher never sets it
        cli = (ROOT / "apps/launcher/src-tauri/src/bin/aod-cli.rs").read_text(encoding="utf-8")
        self.assertIn("aod_launcher_lib::headless(&args)", cli)

    def test_the_window_has_its_own_glibc_floor_and_apprun_says_when_the_pc_is_older(self):
        # The window's WebKitGTK, GTK and cairo come from Ubuntu 22.04, whose libm gives three of them `hypot` at
        # GLIBC_2.35 (0.4.0's first release build stopped on it), and WebKitGTK wants its GLIBCXX_3.4.30; what
        # RecompLauncher starts stays at 2.34. On an older system ldd prints "version `GLIBC_2.35' not found" (as in a
        # Rocky Linux 9 container, glibc 2.34) and AppRun must say so instead of starting a window the loader refuses
        # where nobody sees it.
        self.assertEqual(release.LINUX_GLIBC, (2, 34))
        self.assertEqual(release.LINUX_WINDOW_GLIBC, (2, 35))
        self.assertEqual(release.manifest()["system"]["linux"]["glibc"], "2.34")
        sh = shutil.which("sh")
        if sh is None:
            self.skipTest("no POSIX shell to run AppRun")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, fake = root / "app", root / "bin"
            app.mkdir(), fake.mkdir()
            shutil.copyfile(ROOT / "packaging/linux/AppRun", app / "AppRun")
            (app / "AgeOfDecomp").write_text("#!/bin/sh\necho window opened\n", encoding="utf-8")
            (fake / "zenity").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (fake / "kdialog").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            for p in (app / "AgeOfDecomp", fake / "zenity", fake / "kdialog"):
                p.chmod(0o755)
            env = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ.get('PATH', '')}")
            line = "./AgeOfDecomp: /lib64/{}: version {} not found (required by usr/lib/libx.so)\n"
            cases = {
                "old": (line.format("libm.so.6", "`GLIBC_2.35'") + line.format("libc.so.6", "`GLIBC_2.34'") +
                        line.format("libstdc++.so.6", "`GLIBCXX_3.4.30'") +
                        "\tlibm.so.6 => /lib64/libm.so.6 (0x00007f0000000000)\n"),
                "quotes": line.format("libm.so.6", "'GLIBC_2.35'"),
                "both": "\tlibEGL.so.1 => not found\n" + line.format("libm.so.6", "`GLIBC_2.35'"),
                "new": "\tlibm.so.6 => /lib/x86_64-linux-gnu/libm.so.6 (0x00007f0000000000)\n",
            }
            for name, out in cases.items():
                (root / "ldd.txt").write_text(out, encoding="utf-8", newline="\n")
                (fake / "ldd").write_text(f"#!/bin/sh\ncat '{(root / 'ldd.txt').as_posix()}'\n", encoding="utf-8",
                                          newline="\n")
                (fake / "ldd").chmod(0o755)
                r = subprocess.run([sh, (app / "AppRun").as_posix()], capture_output=True, text=True, env=env, timeout=60)
                with self.subTest(name):
                    if name == "new":
                        self.assertEqual((r.returncode, r.stdout.strip()), (0, "window opened"), r.stderr)
                        continue
                    self.assertEqual(r.returncode, 127, r.stdout + r.stderr)
                    want = {"old": "(missing: glibc 2.35 or newer libstdc++ GLIBCXX_3.4.30 or newer)",
                            "quotes": "(missing: glibc 2.35 or newer)",
                            "both": "(missing: libEGL.so.1 glibc 2.35 or newer)"}[name]
                    self.assertIn(want, r.stderr)
                    self.assertIn("Set up and play the game with RecompLauncher", r.stderr)
                    self.assertNotIn("window opened", r.stdout)

    def test_every_library_of_the_window_has_its_licence(self):
        # bundle-window.sh's `owner` with a dpkg that knows a file only by the path its package names, as Ubuntu 22.04's
        # does: for libbz2 and six more that is /lib/..., and they were shipped without a word of their licences
        script = (ROOT / "packaging/linux/bundle-window.sh").read_text(encoding="utf-8")
        owner = script[script.index("owner() {"):script.index("\n}\n", script.index("owner() {")) + 3]
        sh = shutil.which("sh")
        if sh is None:
            self.skipTest("no POSIX shell")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dpkg").write_text("#!/bin/sh\ncase $2 in\n"
                                       "/lib/x/libbz2.so.1.0) echo 'libbz2-1.0:amd64: /lib/x/libbz2.so.1.0' ;;\n"
                                       "/usr/lib/x/libgtk.so.3) echo 'diversion by a from: /b'; echo 'libgtk-3-0:amd64, other: x' ;;\n"
                                       "*) echo \"dpkg-query: no path found matching pattern $2\" >&2; exit 1 ;;\nesac\n",
                                       encoding="utf-8", newline="\n")
            (root / "dpkg").chmod(0o755)
            env = dict(os.environ, PATH=f"{root}{os.pathsep}{os.environ.get('PATH', '')}")
            (root / "ask.sh").write_text("set -eu\n" + owner + "for f in /usr/lib/x/libbz2.so.1.0 /usr/lib/x/libgtk.so.3 "
                                         '/usr/lib/x/libnew.so.1; do owner "$f" || echo none; done\n', encoding="utf-8", newline="\n")
            r = subprocess.run([sh, (root / "ask.sh").as_posix()], capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(r.stdout.split(), ["libbz2-1.0", "libgtk-3-0", "none"], r.stderr)
            # and what release.py asks of the folder it got
            usr = root / "usr"
            (usr / "lib/webkit").mkdir(parents=True), (usr / "share/licenses").mkdir(parents=True)
            for name in ("libbz2.so.1.0", "webkit/WebProcess", "loaders.cache"):
                (usr / "lib" / name).write_bytes(b"x")
            self.assertEqual(release.unlicensed_window_files(usr), ["lib/libbz2.so.1.0", "lib/webkit/WebProcess"])
            (usr / "share/licenses/libraries.txt").write_text("lib/libbz2.so.1.0 libbz2-1.0\nlib/webkit/WebProcess webkit\n")
            (usr / "share/licenses/webkit.copyright").write_text("LGPL")
            self.assertEqual(release.unlicensed_window_files(usr), ["lib/libbz2.so.1.0"])
            (usr / "share/licenses/libbz2-1.0.copyright").write_text("bzip2")
            self.assertEqual(release.unlicensed_window_files(usr), [])

    def test_linux_tarball_is_the_folder_under_one_top_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "AppDir"
            folder.mkdir()
            run = folder / "AppRun"
            run.write_text("#!/bin/sh\n", encoding="utf-8")
            run.chmod(0o755)
            (folder / "engine").mkdir()
            (folder / "engine/bundle.json").write_text("{}", encoding="utf-8")
            tarball = root / "AgeOfDecomp-v0-Linux-x64.tar.xz"
            release.pack_tarball(folder, tarball, "AgeOfDecomp-v0-Linux-x64")
            with tarfile.open(tarball) as t:
                members = {m.name: m for m in t.getmembers()}
            self.assertEqual(set(members), {"AgeOfDecomp-v0-Linux-x64", "AgeOfDecomp-v0-Linux-x64/AppRun",
                                            "AgeOfDecomp-v0-Linux-x64/engine",
                                            "AgeOfDecomp-v0-Linux-x64/engine/bundle.json"})
            self.assertTrue(all(m.uid == 0 and m.uname == "root" for m in members.values()))
            if sys.platform != "win32":   # NTFS keeps no execute bit
                self.assertEqual(members["AgeOfDecomp-v0-Linux-x64/AppRun"].mode & 0o777, 0o755)

    def test_dirty_repository_requires_opt_in_and_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle_fixture(root, source_revision="engine-rev")
            def git(cmd, **kwargs):
                return SimpleNamespace(stdout=" M file\n" if "status" in cmd else "repo-rev\n")
            with patch.object(release.subprocess, "run", side_effect=git), \
                    patch.object(release, "stale_engine_files", return_value=[]):
                with self.assertRaises(SystemExit):
                    release.release_info(False, root)
                info = release.release_info(True, root)
            self.assertEqual(info["repository_revision"], "repo-rev")
            self.assertEqual(info["engine_source_revision"], "engine-rev")
            self.assertTrue(info["dirty"])

    def test_clean_repository_is_recorded_as_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle_fixture(root, source_revision="engine-rev")
            def git(cmd, **kwargs):
                return SimpleNamespace(stdout="" if "status" in cmd else "repo-rev\n")
            with patch.object(release.subprocess, "run", side_effect=git), \
                    patch.object(release, "stale_engine_files", return_value=[]):
                info = release.release_info(False, root)
            self.assertFalse(info["dirty"])
            self.assertFalse(info["engine_dirty"])

    def test_a_clean_repository_does_not_ship_an_engine_staged_dirty_or_before_its_last_change(self):
        def git(cmd, **kwargs):
            return SimpleNamespace(stdout="" if "status" in cmd else "repo-rev\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # staged with --allow-dirty, then the changes were committed: the tree is clean, the bundle is not
            bundle_fixture(root, source_revision="engine-rev", dirty=True)
            with patch.object(release.subprocess, "run", side_effect=git), \
                    patch.object(release, "stale_engine_files", return_value=[]):
                with self.assertRaises(SystemExit):
                    release.release_info(False, root)
                self.assertTrue(release.release_info(True, root)["engine_dirty"])
            # staged clean, then an engine file changed in a later commit
            bundle_fixture(root, source_revision="engine-rev")
            with patch.object(release.subprocess, "run", side_effect=git), \
                    patch.object(release, "stale_engine_files", return_value=["runtime/a.c"]):
                with self.assertRaises(SystemExit):
                    release.release_info(False, root)
                self.assertFalse(release.release_info(True, root)["dirty"])

    def test_stale_engine_files_compares_the_repository_with_the_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, stage = root / "engine-source", root / "stage"
            (source / "runtime").mkdir(parents=True)
            (source / "runtime/a.c").write_text("int a;\n", encoding="utf-8")
            (source / "runtime/b.c").write_text("int b;\n", encoding="utf-8")
            (source / "runtime/c.c").write_text("int c;\n", encoding="utf-8")
            (source / "VERSION").write_text("dev\n", encoding="utf-8")
            stage.mkdir()
            files = {"source/runtime/a.c": engine.sha256(source / "runtime/a.c"), "source/runtime/b.c": "0" * 64,
                     "source/VERSION": "another"}
            (stage / "bundle.json").write_text(json.dumps({"files": files}), encoding="utf-8")
            tracked = ["VERSION", "runtime/a.c", "runtime/b.c", "runtime/c.c"]
            with patch.object(engine, "ENGINE", source), patch.object(engine, "source_files", return_value=tracked):
                # b.c changed since the stage and c.c is new: both are named; VERSION is the bundle's own
                self.assertEqual(release.stale_engine_files(stage), ["runtime/b.c", "runtime/c.c"])

    def test_engine_copy_must_match_its_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "a.txt").write_text("a")
            (root / "sub/b.txt").write_text("b")
            files = {rel: release.sha256(root / rel) for rel in ("a.txt", "sub/b.txt")}
            (root / "bundle.json").write_text(json.dumps({"files": files}), encoding="utf-8")
            (root / "sub/__pycache__").mkdir()
            (root / "sub/__pycache__/b.cpython-314.pyc").write_bytes(b"cache")
            self.assertEqual(release.verify_engine(root), 2)
            self.assertFalse((root / "sub/__pycache__").exists(), "bytecode caches are dropped")
            (root / "logs").mkdir()
            (root / "logs/game-1.log").write_text("a log written after staging")
            with self.assertRaises(SystemExit):
                release.verify_engine(root)
            (root / "logs/game-1.log").unlink()
            (root / "a.txt").write_text("changed")
            with self.assertRaises(SystemExit):
                release.verify_engine(root)
            (root / "a.txt").write_text("a")
            (root / "sub/b.txt").unlink()
            with self.assertRaises(SystemExit):
                release.verify_engine(root)

    def test_zip_must_hold_exactly_the_release_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "AgeOfDecomp-v0-Windows-x64"
            (folder / "engine").mkdir(parents=True)
            (folder / "AgeOfDecomp.exe").write_bytes(b"exe")
            (folder / "engine/bundle.json").write_text("{}")
            z = root / "release.zip"
            with zipfile.ZipFile(z, "w") as zf:
                for p in sorted(folder.rglob("*")):
                    if p.is_file():
                        zf.write(p, Path(folder.name) / p.relative_to(folder))
            release.verify_zip(z, folder, folder.name)
            with zipfile.ZipFile(z, "a") as zf:
                zf.writestr(f"{folder.name}/extra.log", "not in the folder")
            with self.assertRaises(SystemExit):
                release.verify_zip(z, folder, folder.name)



class CaseNameTests(unittest.TestCase):
    """The Linux bundle on a file system that ignores case (exFAT on a handheld's card)."""

    def test_the_sysroot_leaves_the_netfilter_headers_out(self):
        for rel in ("usr/include/linux/netfilter/xt_MARK.h", "usr/include/linux/netfilter/xt_mark.h",
                    "usr/include/linux/netfilter_ipv4/ipt_TTL.h", "usr/include/linux/netfilter_ipv6/ip6t_hl.h",
                    "usr/include/linux/netfilter.h"):
            self.assertIsNone(engine.sysroot_keep(rel), rel)
        self.assertEqual(engine.sysroot_keep("usr/include/linux/fs.h"), "usr/include/linux/fs.h")

    def test_names_that_differ_only_in_case_are_found(self):
        self.assertEqual(engine.case_clashes(["a/Xt.h", "a/xt.h", "a/b.h", "c/xt.h"]), ["a/Xt.h", "a/xt.h"])


class EngineTestSummaryTests(unittest.TestCase):
    def run_file(self, body):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test_made_up.py"
            path.write_text("import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n" + body +
                            "unittest.main()\n", encoding="utf-8")
            return engine_tests.run(path)

    def state(self, body):
        return self.run_file(body)["state"]

    def test_every_skip_is_named(self):
        # A reason with an apostrophe was lost, and a file that passed named none: six tests ran in no CI job unseen
        line = engine_tests.summary(self.run_file("        self.skipTest(\"the toolchain's compiler\")\n"))
        self.assertRegex(line, r"^skipped test_made_up\.py \(\d+ s, 1 tests, 1 skipped\): the toolchain's compiler$")
        line = engine_tests.summary(self.run_file("        pass\n    @unittest.skip('a \\\\ and \\'two\\'')\n    def test_b(self): pass\n"))
        self.assertRegex(line, r"^passed  test_made_up\.py \(\d+ s, 2 tests, 1 skipped\): a \\ and 'two'$")
        self.assertRegex(engine_tests.summary(self.run_file("        pass\n")), r"1 tests, 0 skipped\)$")

    def test_a_file_that_skipped_most_of_its_subtests_is_not_counted_as_passed(self):
        loop = ("        for n in range(4):\n            with self.subTest(n=n):\n"
                "                if n: self.skipTest('no GPU')\n")
        self.assertEqual(self.state(loop), "partly")
        self.assertEqual(self.state("        pass\n"), "passed")
        self.assertEqual(self.state("        self.skipTest('no GPU')\n"), "skipped")


class OutsideTestsTests(unittest.TestCase):
    def test_the_engine_tests_named_outside_hwaoi_exist_and_are_run(self):
        files = engine_tests.test_files()
        self.assertTrue(all(f.is_file() for f in files), [f.name for f in files if not f.is_file()])
        self.assertIn("check_content_test.py", [f.name for f in files])


class ReleaseInputTests(unittest.TestCase):
    def test_the_release_build_runs_nothing_that_can_change_under_it(self):
        script = (ROOT / "packaging/linux/build-launcher.sh").read_text(encoding="utf-8")
        self.assertNotRegex(script, r"\|\s*(ba)?sh\b")   # nothing from the web into a shell
        self.assertRegex(script, r"RUSTUP_SHA256=[0-9a-f]{64}\s")
        self.assertIn("sha256sum -c", script)
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        for image in re.findall(r"^\s*container:\s*(\S+)", workflow, re.M):
            self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")


class ContentGuardTests(unittest.TestCase):
    def found(self, name, data):
        blobs = SimpleNamespace(read=lambda _blob: (len(data), data))
        return check_content.problems(name, "blob", blobs)

    def test_what_the_generator_writes_is_refused(self):
        # header() as engine/source/recomp/gen.py has it, run without the rest of the generator (which needs numpy),
        # with the engine guard's mark, the one gen.py imports
        source = (ROOT / "engine/source/recomp/gen.py").read_text(encoding="utf-8")
        engine_guard = (ROOT / "engine/source/tools/check_content.py").read_text(encoding="utf-8")
        scope = {}
        for text, name in ((engine_guard, "GENERATED_MARKER"), (source, "header")):
            node = next(n for n in ast.parse(text).body
                        if getattr(n, "name", None) == name
                        or (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == name))
            exec(compile(ast.Module([node], []), name, "exec"), scope)
        written = scope["header"]("part 1 of main").encode()
        for name in ("main_0001.c", "functions.h", "table.txt", "src/anything"):
            self.assertIn("generated game code", self.found(name, written), name)
        # deep in a file too
        self.assertIn("generated game code", self.found("a.c", b"// x\n" * 2000 + written))

    def test_keys_and_switch_executables_are_refused_by_what_they_hold(self):
        key = b"header_" + b"key = " + b"0" * 64 + b"\n"
        self.assertIn("a key in prod.keys format", self.found("notes.txt", b"# mine\n" + key))
        for data in (b"NSO0" + bytes(32), bytes(16) + b"NRO0" + bytes(32)):
            self.assertIn("Switch executable", self.found("blob.bin", data))
        self.assertEqual(self.found("notes.txt", b"The key of the map is in the menu.\n"), [])

    def test_build_folders_are_refused_at_the_top_and_in_the_engine(self):
        # A name alone (no blob): only the path rules run.
        for name in ("work/game/main_0001.c", "out/release/a.zip", "engine/source/work/build/hwaoi.ini",
                     "engine/source/generated/main.c", "engine/source/game/hwaoi.exe.txt",
                     "engine/source/toolchain/bin/x"):
            self.assertIn("file inside an ignored build/dump folder", check_content.problems(name, None, None), name)
        for name in ("engine/source/runtime/vk_rec.c", "engine/source/tools/hwaoi.py", "docs/CHANGELOG.md"):
            self.assertEqual(check_content.problems(name, None, None), [], name)


if __name__ == "__main__":
    unittest.main()
