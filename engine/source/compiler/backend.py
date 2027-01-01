"""Local NUP-to-native build workflow: the setup step of Age of Decomp's launcher (apps/launcher prepare.rs) runs it.

Both systems build with the bundle's own tools: Windows x64 with Python, llvm-mingw, deps and Ninja; Linux x86-64 with
Python, LLVM's clang and lld, the Steam Runtime sniper sysroot (glibc 2.31) in llvm/sysroot, deps (SDL3, Opus,
libvpx, zstd, Vulkan) and Ninja, so the player's PC needs no development packages (docs/hwaoi/linux.md)."""
from __future__ import annotations
import argparse
from collections import deque
import contextlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import traceback
import time

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "tools"))
from hwrecomp.nup import Nup, extract_exefs, safe_relative
from hwaoi_romfs import verified_application, verified_game
import hwaoi_aoc
import hwaoi
import hwaoi_icon
if str(SOURCE) not in sys.path:
    sys.path.insert(0, str(SOURCE))
from compiler import cache

STATE = "hwaoi-compiler.json"
FORMAT = "hwaoi-local-build-v1"
# auto: the game takes its screen's size at each start (runtime/resolution.c) and the build leaves the setting alone
RESOLUTIONS = ("auto", "1280x720", "1920x1080", "2560x1440", "3840x2160", "2560x1080", "3440x1440", "3840x1600", "5120x2160", "5120x1440")
WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
# What a bundle must hold besides the sources: its whole compiler on both systems.
TRANSLATOR = "translator/totk_xlate.exe" if WINDOWS else "translator/totk_xlate"
REQUIRED = (("python/python.exe", "llvm/bin/clang.exe", "bin/ninja.exe", "bin/zlib1.dll", "translator/totk_xlate.exe",
             "translator/totk_xlate.id", "deps/include/vma/vk_mem_alloc.h") if WINDOWS else
            ("python/bin/python3", "llvm/bin/clang", "llvm/bin/ld.lld", "bin/ninja", "translator/totk_xlate",
             "translator/totk_xlate.id", "deps/include/vma/vk_mem_alloc.h", "deps/lib/libSDL3.so.0"))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def save(path, value):
    cache.write_synced(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def need_free(folder, gib, what):
    """Stops with the sizes a player can act on. "GB" as Windows counts them."""
    free = shutil.disk_usage(folder).free
    require(free >= gib << 30, f"{what} needs {gib} GB free on the game folder's drive, and only {free / 2**30:.1f} GB "
                               "are free. Free some space and start the setup again.")


def bundle_check(bundle, *, defer_materialized=False, hashes=None):
    """Validate the bundle; build-only inputs may be hash-checked during synchronization. With `hashes`, a file found
    unchanged since a setup hashed it is not read again (cache.Hashes)."""
    bundle = Path(bundle).resolve(strict=True)
    manifest = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    require(manifest.get("format") == "hwaoi-compiler-v1", "Unsupported compiler bundle")
    # Each path resolved once: Windows takes about 0.15 ms a call, and the bundle has some 9,000 files
    resolved = {relative: (bundle / relative).resolve() for relative in manifest["files"]}
    missing = [relative for relative, path in resolved.items() if not (path.is_relative_to(bundle) and path.is_file())]
    if missing:
        # Windows' own "Extract all" leaves out a file whose whole path is over 260 characters (GitHub #110: the
        # player's setup stopped here); RecompLauncher recognises "path is too long" and gives its own advice.
        longest = max(len(str(bundle / relative)) for relative in missing)
        why = (f" The path is too long for Windows ({longest} characters): extract the ZIP again into a short folder, "
               "such as C:\\Games\\AgeOfDecomp." if WINDOWS and longest >= 250 else " Extract the ZIP again.")
        require(False, f"Missing bundle file: {missing[0]}" +
                (f" and {len(missing) - 1} more" if len(missing) > 1 else "") + "." + why)
    for relative, expected in manifest["files"].items():
        path = resolved[relative]
        critical_source = relative.startswith(("source/compiler/", "source/tools/hwrecomp/", "source/config/games/")) or relative in (
            "source/tools/hwaoi.py", "source/tools/hwaoi_romfs.py", "source/tools/hwaoi_aoc.py")
        deferred = defer_materialized and not critical_source and (relative.startswith(("source/", "llvm/", "deps/", "translator/")) or
                                           relative in ("bin/ninja.exe", "bin/zlib1.dll", "bin/ninja"))
        if not deferred:
            require((hashes.digest(path) if hashes is not None else hwaoi.sha256(path)) == expected,
                    f"Bundle file changed: {relative}. Extract the ZIP again.")
    for relative in (*REQUIRED, "source/tools/hwaoi.py", "source/tools/hwaoi_romfs.py"):
        require(relative in manifest["files"], f"Incomplete bundle: {relative}")
    return manifest


def bundle_python(bundle):
    """The bundle's interpreter."""
    return Path(bundle) / ("python/python.exe" if WINDOWS else "python/bin/python3")


def nup_profile():
    profile = json.loads((SOURCE / "config/games/hwaoi-update-196608.json").read_text(encoding="utf-8"))
    return {**profile, "exefs_sha256": {**profile["modules"], "main.npdm": profile["npdm_sha256"]}}


def list_packages(archive, label):
    for package in archive.packages[:16]:
        kind = {0: "base", 1: "update", 2: "addon", 3: "addon_update", 4: "system"}[package.kind]
        print(f"  {label} package {package.index}: {kind}, title={package.title_id:016X}, "
              f"NCM={package.version}, standalone={bool(package.flags & 1)}", flush=True)


def identity_of(archive):
    return {"header": archive.header_sha256, "toc": archive.toc_sha256, "size": archive.file_size}


def inspect_nup(path, update=None):
    """Reject the wrong title/build or incomplete resources before extraction.

    update: an optional separate update NUP for a base-only game NUP; it becomes part of the build identity.
    """
    with Nup(path) as archive, (Nup(update) if update else contextlib.nullcontext()) as update_archive:
        list_packages(archive, "NUP")
        if update_archive is not None:
            require(update_archive.path != archive.path, "Select a different file as Update NUP, or leave it empty")
            list_packages(update_archive, "Update NUP")
        chosen, _, _ = verified_game(archive, nup_profile(), update_archive)
        addons = sum(p.kind in (2, 3) for a in (archive, update_archive) if a is not None for p in a.packages)
        if addons:
            print(f"  Found {addons} DLC/addon package(s); they are installed for the game after the base resources.",
                  flush=True)
        if update_archive is not None:
            print(f"  Using the base game with the update from the Update NUP (NCM {chosen[-1][1].version}); "
                  "its files are copied into the local resource cache.", flush=True)
        elif chosen[0][1].kind == 1:
            print("  No base record: using the standalone update with the complete verified game inventory.", flush=True)
        identity = identity_of(archive)
        if update_archive is not None:
            identity["update"] = identity_of(update_archive)
        return identity


def inspect_dlc_nup(path, game_paths):
    """A DLC NUP must hold at least one HWAoI add-on; it changes no game identity."""
    with Nup(path) as archive:
        require(all(archive.path != Path(p).resolve() for p in game_paths if p),
                "Select a different file as DLC NUP, or leave it empty")
        list_packages(archive, "DLC NUP")
        addons, _ = hwaoi_aoc.select_addons(archive, int(nup_profile()["title_id"], 16))
        require(bool(addons), "The DLC NUP contains no HWAoI DLC. Leave DLC NUP empty, or select the game's DLC dump.")
        print(f"  DLC NUP: {len(addons)} add-on(s) will be installed: " +
              ", ".join(f"{i} ({t:016X} v{v})" for i, (t, v, _) in addons.items()), flush=True)


def extract_game_exefs(nup, output, update=None):
    with Nup(nup) as archive, (Nup(update) if update else contextlib.nullcontext()) as update_archive:
        # Keep extraction on exactly the same selection as preflight and RomFS.
        if update_archive is None:
            packages, _, _ = verified_application(archive, nup_profile())
            return extract_exefs(archive, output, packages[0].index if len(packages) == 1 else None)
        _, exefs, _ = verified_game(archive, nup_profile(), update_archive)
        output = Path(output).resolve()
        require(not output.exists(), "output directory exists; choose a fresh directory")
        output.mkdir(parents=True)
        for name, (source, member) in exefs.items():
            target = output / safe_relative(name)
            require(target.resolve().is_relative_to(output), "extraction path escaped output directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(source.read_member(member))
        return {"output": str(output), "files": sorted(exefs)}


def install_game_dlc(nups, output, hashes=None):
    """Installs the HWAoI add-ons of the given NUPs (game, update, DLC) as work/game/aoc/<index> for runtime/aoc.c: of an
    add-on that several hold, the newest version, and of two equal ones the later NUP's. An installed one is reused while
    each of its files is as its manifest says; with `hashes`, a file unchanged since a setup hashed it is not read."""
    return hwaoi_aoc.install_from_nups(
        [n for n in ([nups] if isinstance(nups, (str, Path)) else nups) if n], Path(output) / "work/game/aoc",
        int(nup_profile()["title_id"], 16), log=lambda line: print(line, flush=True),
        digest=lambda path: cache.file_digest(path, hashes), patiently=cache.patiently)


def fresh_output(output, bundle, nup, allow_lock=False, extra_nups=()):
    output, bundle, nup = Path(output).resolve(), Path(bundle).resolve(), Path(nup).resolve()
    require(not output.is_relative_to(bundle) and not bundle.is_relative_to(output),
            "Choose an output folder outside the extracted compiler folder")
    require(not nup.is_relative_to(output), "The output folder must not contain the source NUP")
    require(not any(Path(p).resolve().is_relative_to(output) for p in extra_nups if p),
            "The output folder must not contain the update or DLC NUP")
    require(not output.exists() or (output.is_dir() and all(allow_lock and p.name == ".hwaoi-compiler.lock"
            and p.is_file() and p.stat().st_size <= 1 for p in output.iterdir())),
            "Output folder is not empty. Choose a new empty folder; existing files are never overwritten.")
    parent = output
    while not parent.exists():
        parent = parent.parent
    need_free(parent, 20, "Building the game")
    return output


def clean_environment(bundle):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("HWAOI_", "DKB_", "TOTK_", "PYTHON"))}
    env["PYTHONUTF8"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    if WINDOWS:
        # No dependency on tools installed on the build author's PC or on the user's PATH.
        env["PATH"] = os.pathsep.join(str(p) for p in (
            bundle / "llvm/bin", bundle / "bin", Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32"))
    else:
        # Linux: the bundle's tools first; the system's folders after them for /bin/sh, which Ninja runs commands with.
        env["PATH"] = os.pathsep.join([str(bundle / "llvm/bin"), str(bundle / "bin"),
                                       os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin"])
    return env


SHADER_LINES = ("gfx_shader: prepare", "gfx_shader: prepared", "preparation done", "prepare-shaders:")


def prepare_shaders(bundle, game):
    """Prepares, before the game starts, the shader variants it met in earlier play: hwaoi --prepare-shaders
    (runtime/vk_pipeline.c) translates each one into the build's shader cache and builds its stage library into the
    graphics driver's own disk cache, so the first start after a build, an update or a move does not do it while the
    player plays. The game records what it meets in shader-answers.bin and shader-programs.bin next to it, kept across
    builds; they are the seed (seed-*.bin, removed afterwards). A first build has none yet. A failure leaves the build
    as it is: the game then prepares them at its start, as before."""
    recorded = [(game / f"shader-{kind}.bin", game / f"seed-{kind}.bin") for kind in ("answers", "programs")]
    if not all(source.is_file() and source.stat().st_size > 16 for source, _ in recorded):
        print("  No shaders met in play yet: the game prepares each one when it first needs it.", flush=True)
        return
    translator = game / "xlate-managed-irbanks" / ("totk_xlate.exe" if WINDOWS else "totk_xlate")
    env = clean_environment(bundle)
    env.update(HWAOI_GPU="vulkan", HWAOI_IR_BANKS="1", HWAOI_XLATE=str(translator))
    if WINDOWS:
        env["HWAOI_ZLIB_DLL"] = str(game / "zlib1.dll")
    began = time.perf_counter()
    try:
        for source, seed in recorded:
            shutil.copyfile(source, seed)
        completed = subprocess.run([str(game / hwaoi.GAME_EXE), "--prepare-shaders"], cwd=game, env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=3600,
                                   creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
        said = set()   # the runtime says some lines on both of its outputs
        for line in (completed.stdout + completed.stderr).decode("utf-8", "replace").splitlines():
            line = line.removeprefix("[host] ")
            if any(key in line for key in SHADER_LINES) and line not in said:
                said.add(line)
                print("  " + line[:240], flush=True)
        if completed.returncode:
            print(f"  The shaders could not be prepared now (exit code {completed.returncode}): the game prepares "
                  "them at its start.", flush=True)
        else:
            print(f"  Shaders met in play prepared in {time.perf_counter() - began:.1f}s.", flush=True)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"  The shaders could not be prepared now ({error}): the game prepares them at its start.", flush=True)
    finally:
        for _, seed in recorded:
            with contextlib.suppress(OSError):
                seed.unlink()


def check_translator(program, env, seconds=120):
    """The shader translator starts and answers on this PC: a malformed request gets "fail ? ..." without a shader
    (tools/xlate/Program.cs). When it cannot start (a Windows without the updates .NET needs, an antivirus that holds
    it back), the finished game would have no picture and say nothing: the setup stops with the reason instead."""
    try:
        run = subprocess.run([str(program), "--serve"], input=b"?\n", capture_output=True, timeout=seconds, env=env,
                             creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
    except subprocess.TimeoutExpired:
        reason = f"no answer in {seconds} seconds"
    except OSError as error:
        reason = str(error)
    else:
        if run.returncode == 0 and run.stdout.startswith(b"fail ? "):
            return
        said = " ".join(run.stderr.decode("utf-8", "replace").split())[:300]
        reason = f"exit code {run.returncode & 0xFFFFFFFF:#x}" + (f": {said}" if said else "")
    advice = (" Install all Windows updates, allow totk_xlate.exe in your antivirus, and start the setup again."
              if WINDOWS else "")
    raise ValueError(f"The shader translator (totk_xlate) does not start on this PC ({reason}). Without it the game has "
                     "no picture." + advice)


STEPS = {"prepare-romfs": "Preparing the game's resources", "generate": "Translating the game's code",
         "build": "Compiling the game"}
# What the system says when a step cannot go on, in the words of the tools that meet it, and what a player can do.
SHORT_OF = ((re.compile(r"no space left on device|not enough space on the disk|errno 28\b|winerror 112\b|disk full", re.I),
             "The drive with the game folder is full. Free some space and start the setup again."),
            (re.compile(r"out of memory|cannot allocate memory|bad_alloc|MemoryError|paging file is too small|"
                        r"insufficient system resources", re.I),
             "This PC ran out of memory. Close other programs and start the setup again."))


def failure_reason(lines):
    """Why a step failed, for the player, from its last lines: a full disk or memory in plain words, the compiler's
    first error, a tool's own message, a Python error, or the last line there is."""
    lines = [line.strip() for line in lines if line.strip() and not line.startswith(("+ ", "ninja: build stopped"))]
    for pattern, plain in SHORT_OF:
        found = next((line for line in lines if pattern.search(line)), None)
        if found:
            return f"{plain} ({found[:200]})"
    own = [line.removeprefix("hwaoi: ") for line in lines if line.startswith("hwaoi: ")]
    for found in (next((line for line in lines if re.search(r"(?:^|\s)(?:fatal )?error: ", line)), None),
                  next((line for line in reversed(own) if not line.startswith("command failed")), None),
                  next((line for line in reversed(lines) if re.match(r"[\w.]*(?:Error|Exception): ", line)), None),
                  next((line for line in reversed(lines) if not line.startswith("hwaoi: command failed")), None)):
        if found:
            return found[:400]
    return "it said nothing"


def run_tool(bundle, output, *arguments):
    # -X utf8: -E leaves PYTHONUTF8 out, and this process reads the tool's output as UTF-8
    command = [str(bundle_python(bundle)), "-E", "-s", "-X", "utf8", str(output / "tools/hwaoi.py"), *map(str, arguments)]
    print("+ " + subprocess.list2cmdline(command), flush=True)
    process = subprocess.Popen(command, cwd=output, env=clean_environment(bundle), stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    last = deque(maxlen=400)
    for line in process.stdout:
        print(line, end="", flush=True)
        last.append(line)
    process.stdout.close()
    code = process.wait()
    step = next((STEPS[a] for a in arguments if isinstance(a, str) and a in STEPS), "A build step")
    require(code == 0, f"{step} failed (exit {code}): {failure_reason(last)} compiler.log in the game folder has every line.")


class Tee:
    def __init__(self, stream, log):
        self.stream, self.log = stream, log
    def write(self, value):
        if self.stream:
            try:
                self.stream.write(value)
            except UnicodeEncodeError:
                # Dump names often use U+A789 for ':'; a cp1252 console cannot show it. compiler.log keeps
                # the exact text, the console gets a replacement character instead of a failed build.
                encoding = getattr(self.stream, "encoding", None) or "ascii"
                self.stream.write(value.encode(encoding, "replace").decode(encoding))
            self.stream.flush()
        self.log.write(value)
        self.log.flush()
    def flush(self):
        self.log.flush()


def build(bundle, nup, output, jobs=0, resolution="auto", update_nup=None, dlc_nup=None):
    started = time.perf_counter()
    require((WINDOWS or LINUX) and platform.machine().lower() in ("amd64", "x86_64"),
            "Windows x64 or Linux x86-64 is required")
    require(0 <= jobs <= 8 and resolution in RESOLUTIONS, "Invalid build settings")
    bundle = Path(bundle).resolve(strict=True)
    nup = Path(nup).resolve(strict=True)
    update_nup = Path(update_nup).resolve(strict=True) if update_nup else None
    dlc_nup = Path(dlc_nup).resolve(strict=True) if dlc_nup else None
    print("[1/6] Checking compiler files and game identity...", flush=True)
    # Read before the lock, written under it: the hashes of the files the last setup found, by their size and times.
    hashes = cache.Hashes(Path(output).resolve())
    manifest = bundle_check(bundle, defer_materialized=True, hashes=hashes)
    checked = time.perf_counter()
    print(f"  Bundle preflight: {checked - started:.2f}s; managed inputs verified before use.", flush=True)
    check_translator(bundle / TRANSLATOR, clean_environment(bundle))   # before the long build, and once installed
    identity = inspect_nup(nup, update_nup)
    if dlc_nup:
        inspect_dlc_nup(dlc_nup, (nup, update_nup))
    before = nup.stat()
    output = Path(output).resolve()
    marker = output / STATE
    existing = cache.read_record(marker)
    if existing is None and marker.is_file():
        # A PC that lost its power can leave the last setup's record without its text, and every later setup stopped
        # there. The folder is still the engine's: each stage below checks what it finds there against its hashes.
        print("  The last setup's record cannot be read: every part of the build is checked again.", flush=True)
        existing = {"format": FORMAT, "nup_identity": identity, "source_files": cache.managed_files(output, manifest)}
    if existing is None:
        output = fresh_output(output, bundle, nup, allow_lock=True, extra_nups=(update_nup, dlc_nup))
    else:
        # The same copy (identity: header, TOC, size, update) may have moved since the last build: the state and the
        # resource cache's index then follow it.
        require(existing.get("format") == FORMAT and existing.get("nup_identity") == identity,
                "This output belongs to a different source NUP or update NUP. Choose a new output folder.")
        if Path(existing.get("nup", "")).resolve() != nup:
            print(f"  The source NUP moved since the last build: now {nup}", flush=True)
        require(not output.is_relative_to(bundle) and not bundle.is_relative_to(output) and not nup.is_relative_to(output),
                "Choose an output folder outside the compiler and source NUP")
        need_free(output, 2, "Updating the game")
    output.mkdir(parents=True, exist_ok=True)
    with cache.workspace_lock(output):
        # Recheck after acquiring the lock, before replacing managed source files.
        if marker.is_file():
            current = cache.read_record(marker) or existing
            require(current is not None and current.get("nup_identity") == identity and current.get("format") == FORMAT,
                    "Output identity changed while waiting for its lock")
            existing = current
        else:
            require(all(p.name == ".hwaoi-compiler.lock" for p in output.iterdir()), "Unmarked output folder is not empty")
        game = output / "work/build/hwaoi196608"
        if (game / hwaoi.GAME_EXE).is_file():
            try:
                with (game / hwaoi.GAME_EXE).open("r+b"):
                    pass
            except OSError as error:
                raise ValueError("Close the compiled game before updating this output folder") from error
        state = dict(existing or {})
        state.update(format=FORMAT, status="incomplete", source_revision=manifest["source_revision"],
                     aod_prepare_version=manifest.get("aod_prepare_version"),
                     nup=str(nup), nup_identity=identity, resolution=resolution, rate_unlock=True,
                     update_nup=str(update_nup) if update_nup else None, dlc_nup=str(dlc_nup) if dlc_nup else None)
        save(marker, state)
        backup = Path("work/backups") / f"compiler-{time.time_ns()}"
        sources = {p: sha for p, sha in manifest["files"].items() if p.startswith("source/")}
        syncing = time.perf_counter()
        cache.synchronize(bundle, output, sources, lambda p: Path(p).relative_to("source"), backup, state.get("source_files"),
                          hashes)
        state["source_files"] = sources
        toolchain_stamp = cache.prepare_tools(bundle, output, manifest, backup, hashes)
        # The runtime compiled once when the bundle was made (engine.py stage_runtime_lib): copied beside the compiler, so
        # a release unpacked over the bundle does not change it under a running build. An older bundle has none: the
        # copy of the last one goes, and runtime/ compiles here as before.
        prebuilt = {p: sha for p, sha in manifest["files"].items() if p.startswith(cache.RUNTIME_LIB_DIR + "/")}
        cache.synchronize(bundle, output, prebuilt, lambda p: Path("work/toolchain") / p, backup,
                          state.get("runtime_lib_files"), hashes)
        state["runtime_lib_files"] = prebuilt
        hashes.save()
        print(f"  Source/tool synchronization: {time.perf_counter() - syncing:.2f}s", flush=True)
        state["setup_timings"] = {"preflight": round(checked - started, 3),
                                  "source_tools": round(time.perf_counter() - syncing, 3)}
        save(marker, state)
        log_path = output / "compiler.log"   # each setup appends to it: past 8 MiB the newest run starts a new one
        if log_path.is_file() and log_path.stat().st_size > (8 << 20):
            cache.patiently(log_path.replace, output / "compiler.log.old")
        with log_path.open("a", encoding="utf-8") as log, contextlib.redirect_stdout(Tee(sys.stdout, log)):
            try:
                return build_stages(bundle, nup, output, jobs, resolution, state, manifest, before, toolchain_stamp, started,
                                    hashes)
            finally:
                hashes.save()


def build_stages(bundle, nup, output, jobs, resolution, state, manifest, before, toolchain_stamp, total_started,
                 hashes=None):
    started = time.perf_counter()
    timings = dict(state.get("setup_timings", {}))
    def done(stage, began):
        timings[stage] = round(time.perf_counter() - began, 3)
        state["timings"] = timings
        save(output / STATE, state)
        print(f"  {stage}: {timings[stage]:.2f}s", flush=True)
    try:
        exefs = output / "work/game/exefs"
        print("[2/6] Extracting and hashing executable modules...", flush=True)
        began = time.perf_counter()
        try:
            verified = hwaoi.verify(exefs)
            print("  Reusing verified executable modules.", flush=True)
        except (OSError, ValueError):
            cache.quarantine(output, exefs)
            extract_game_exefs(nup, exefs, state.get("update_nup"))
            verified = hwaoi.verify(exefs)
        done("exefs", began)
        print("[3/6] Preparing the read-only game resource cache...", flush=True)
        began = time.perf_counter()
        common = ["--exefs", exefs]
        romfs = output / "work/game/romfs"
        resource = cache.resource_cache(romfs, state["nup_identity"], verified["exefs_sha256"], nup, state.get("resource_cache"))
        if resource is None:
            freed = cache.discard(output, romfs)
            if freed:
                print(f"  Removed a resource cache that was cut short ({freed / 2**30:.1f} GB): it is made again.", flush=True)
            # What the later stages need beside it: a game that was built before has its code and objects already.
            built = (output / "work/build/hwaoi196608" / hwaoi.GAME_EXE).is_file()
            run_tool(bundle, output, *common, "prepare-romfs", "--nup", nup, "--reserve-gib", 2 if built else 8,
                     *(["--update-nup", state["update_nup"]] if state.get("update_nup") else []))
            resource = cache.resource_cache(romfs, state["nup_identity"], verified["exefs_sha256"], nup, None, prepared=True)
            require(resource is not None, "Prepared resource cache failed validation")
        else:
            print("  Reusing verified resource cache.", flush=True)
        state["resource_cache"] = resource
        done("resources", began)
        print("[3/6] Installing DLC (add-on content)...", flush=True)
        began = time.perf_counter()
        installed = install_game_dlc([nup, state.get("update_nup"), state.get("dlc_nup")], output, hashes)
        state["dlc"] = sorted(installed)
        done("dlc", began)
        print("[4/6] Translating ARM64 game code to C...", flush=True)
        began = time.perf_counter()
        generated = output / "work/generated/hwaoi196608-full"
        generation_key = cache.generation_key(output, manifest)
        recorded = state.get("generated_files") or {}
        if not state.get("generated_checked"):
            # 0.4.8 kept a chunk that a power cut had left as zeros, and then recorded it as good. Looked at once.
            recorded = {name: sha for name, sha in recorded.items() if not cache.ends_in_zeros(generated / name)}
        reuse = state.get("generation_key") == generation_key and recorded
        try:
            hwaoi.require_successful_generation(generated)
            reuse = reuse and cache.generated_files(generated, hashes) == recorded
        except (OSError, ValueError):
            reuse = False
        if reuse:
            print("  Reusing verified generated C; generator and profile unchanged.", flush=True)
        else:
            if generated.exists() and "exefs_sha256" not in (cache.read_record(generated / "hwaoi-input.json") or {}):
                cache.quarantine(output, generated)   # no marker, or one that a power cut left without its text
            dropped = cache.drop_unverified(generated, recorded)
            if dropped:
                print(f"  {dropped} generated files are not as a finished setup left them: they are made again.", flush=True)
            # Every game has the rate profile; its sets are on when it starts at 90 or 120 (runtime/patches.c).
            run_tool(bundle, output, *common, "generate", "--rate-unlock",
                     "--out", "work/generated/hwaoi196608-full", "--limit", "0", "--jobs", jobs)
            state["generation_key"] = generation_key
            state["generated_files"] = cache.generated_files(generated, hashes)
        state["generated_checked"] = True
        done("generation", began)
        print(f"[5/6] Compiling and linking the native {'Windows' if WINDOWS else 'Linux'} game "
              "(this can take a while)...", flush=True)
        began = time.perf_counter()
        icon = output / "work/game/icon.ico"   # the cover from the user's own NUP; never shipped with the source
        has_icon = False
        if WINDOWS:   # an icon resource of the executable; a Linux executable has none
            try:
                has_icon = hwaoi_icon.write_icon(nup, icon, state.get("update_nup"))
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(f"  The game icon could not be prepared ({error}); building without it.", flush=True)
        if not has_icon and icon.is_file():
            icon.unlink()
        tools = ["--deps", output / "work/toolchain/deps", "--toolchain", output / "work/toolchain/llvm",
                 "--ninja", output / "work/toolchain" / ("ninja.exe" if WINDOWS else "ninja")]
        if not WINDOWS:   # every compile and the link read the sniper sysroot: the game needs glibc 2.31, no more
            tools += ["--sysroot", output / "work/toolchain/llvm/sysroot"]
        library = output / "work/toolchain" / cache.RUNTIME_LIB_DIR / cache.RUNTIME_LIB
        run_tool(bundle, output, *common, "build", "--romfs", "work/game/romfs", *tools,
                 "--toolchain-stamp", toolchain_stamp, "--compiler-stamp", cache.compiler_stamp(output),
                 *(["--runtime-lib", library] if library.is_file() else []),
                 "--jobs", jobs, *(["--icon", icon] if has_icon else []))
        game = output / "work/build/hwaoi196608"
        require((game / hwaoi.GAME_EXE).is_file(), "The linker did not produce the game executable")
        done("compile_link", began)
        print("[6/6] Installing the shader translator and launch settings, preparing shaders...", flush=True)
        game = output / "work/build/hwaoi196608"
        delivery = {p: sha for p, sha in manifest["files"].items() if p.startswith("translator/") or p == "bin/zlib1.dll"}
        def destination(relative):
            return Path("work/build/hwaoi196608") / ("zlib1.dll" if relative == "bin/zlib1.dll" else
                Path("xlate-managed-irbanks") / Path(relative).relative_to("translator"))
        cache.synchronize(bundle, output, delivery, destination, Path("work/backups") / f"delivery-{time.time_ns()}",
                          state.get("delivery_files"), hashes)
        state["delivery_files"] = delivery
        check_translator(game / "xlate-managed-irbanks" / Path(TRANSLATOR).name, clean_environment(bundle))
        if not (game / "hwaoi.ini").is_file():
            asked = "" if resolution == "auto" else "output_res=" + resolution + "\n"
            (game / "hwaoi.ini").write_text("[settings]\n" + asked + "render_scale=100\nfps_limit=60\n", encoding="utf-8")
        elif resolution != "auto":   # a size asked for with this build; otherwise the player's own setting stays
            lines = (game / "hwaoi.ini").read_text(encoding="utf-8").splitlines(keepends=True)
            found = False
            for i, line in enumerate(lines):
                if line.split("=", 1)[0].strip().lower() == "output_res" and "=" in line:
                    found = True
                    if line.split("=", 1)[1].strip() != resolution:
                        lines[i] = f"output_res={resolution}\n"
            if not found:
                lines.append(f"\n[display]\noutput_res={resolution}\n")
            cache.write_changed(game / "hwaoi.ini", "".join(lines).encode("utf-8"))
        prepare_shaders(bundle, game)
        after = nup.stat()
        require((before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns), "Source NUP changed during build")
        state.update(status="complete", executable_sha256=hwaoi.sha256(game / hwaoi.GAME_EXE))
        state["timings"]["stages_total"] = round(time.perf_counter() - started, 3)
        state["timings"]["total"] = round(time.perf_counter() - total_started, 3)
        save(output / STATE, state)
        freed = cache.tidy(output, game)
        if freed >= 1 << 20:
            amount = f"{freed / 1073741824:.1f} GiB" if freed >= 1 << 30 else f"{freed / 1048576:.0f} MiB"
            print(f"  Removed {amount} that earlier setups left behind.", flush=True)
        print("BUILD COMPLETE.\n"
              "Keep the NUP at its original location: the game reads resources from it.\n"
              "This local output contains game-derived files and is not for redistribution.", flush=True)
    except Exception:
        # The frames are for compiler.log: a launcher shows the last lines of the output, and main() ends it with the reason.
        traceback.print_exc(file=getattr(sys.stdout, "log", sys.stdout))
        raise
    return output


def launch(bundle, output):
    bundle, output = Path(bundle).resolve(strict=True), Path(output).resolve(strict=True)
    bundle_check(bundle)
    state = json.loads((output / STATE).read_text(encoding="utf-8"))
    require(state.get("format") == FORMAT and state.get("status") == "complete", "Build is incomplete")
    require(inspect_nup(state["nup"], state.get("update_nup")) == state["nup_identity"],
            "Source NUP or update NUP has moved or changed")
    game = output / "work/build/hwaoi196608" / hwaoi.GAME_EXE
    require(game.is_file(), "The compiled game is missing; click Compile / update")
    require(hwaoi.sha256(game) == state["executable_sha256"], "Compiled executable has changed; rebuild in a fresh folder")
    env = clean_environment(bundle)
    command = [str(bundle_python(bundle)), "-E", "-s", str(output / "tools/hwaoi.py"), "launch",
               "--exe", str(game), "--zlib", str(game.parent / "zlib1.dll"), "--no-captures"]
    completed = subprocess.run(command, cwd=output, env=env)
    require(completed.returncode == 0, "Game launch failed; see the launch report under work/reports")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "launch", "check"))
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--nup", type=Path)
    parser.add_argument("--update-nup", type=Path, help="optional separate update NUP for a base-only game NUP")
    parser.add_argument("--dlc-nup", type=Path, help="optional NUP holding the game's DLC")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--jobs", type=int, default=0)
    parser.add_argument("--resolution", choices=RESOLUTIONS, default="auto")
    parser.add_argument("--unlock", action="store_true", help="from older launchers: every game has the rate profile now")
    args = parser.parse_args()
    try:
        if args.action == "check":
            bundle_check(args.bundle)
            if args.nup:
                print(json.dumps(inspect_nup(args.nup)))
            print("Compiler bundle checks passed")
        elif args.action == "build":
            require(args.nup and args.output, "Choose a game NUP and output folder")
            build(args.bundle, args.nup, args.output, args.jobs, args.resolution, args.update_nup, args.dlc_nup)
        else:
            require(args.output, "Choose the completed output folder")
            launch(args.bundle, args.output)
        return 0
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
