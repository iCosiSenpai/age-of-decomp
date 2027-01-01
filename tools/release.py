#!/usr/bin/env python3
"""Age of Decomp release tooling (Python 3.12+, standard library only).

  py tools/release.py manifest            write packaging/recomplauncher.json from the settings catalogue
  py tools/release.py docs                write docs/SETTINGS.md from the settings catalogue
  py tools/release.py windows [--zip]     stage out/release/AgeOfDecomp-v<ver>-Windows-x64/ (+ .zip, SHA256SUMS.txt)
  python3 tools/release.py linux [--appimage] [--bin-dir D] [--dest D]
                                          stage the AppDir AgeOfDecomp-v<ver>-Linux-x64.AppDir (+ .AppImage and
                                          .tar.xz of the same folder, SHA256SUMS-Linux.txt)
  py tools/release.py check <folder>      refuse any game material in a folder (also run by `windows` and `linux`)
  py tools/release.py notes [--out F]     the GitHub release notes of VERSION: its docs/CHANGELOG.md section with the
                                          wrapped lines joined (GitHub keeps a Markdown file's line breaks), then the
                                          changelog's note on what is not tested here

The release holds the launcher, aod-cli, the engine bundle (out/engine/<os>: engine sources, shader translator,
Python and the whole compiler) and recomplauncher.json. It never holds anything from the game: the game is built on the
player's PC, which needs nothing installed on either system. Linux: the launcher binaries come from
packaging/linux/build-launcher.sh (Ubuntu 22.04, glibc 2.35; the frontend built first with `pnpm build`), the AppImage
from mksquashfs (squashfs-tools) + the pinned AppImage type 2 runtime (tools/engine.py PINS). Every ELF file of the
AppDir is checked: no glibc newer than LINUX_GLIBC (LINUX_WINDOW_GLIBC for the launcher's window and its usr/), and no
library that is neither in the folder nor on every PC.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "apps/launcher/src/lib/settings/catalog.json"
TAURI = ROOT / "apps/launcher/src-tauri"
MANIFEST = ROOT / "packaging/recomplauncher.json"
PREPARE_VERSION = (ROOT / "packaging/prepare-version.txt").read_text(encoding="ascii").strip()
BUILD_ID = "659cb288b5c5b2b49853add616c0d5bf4ea4e1ba"  # update NCM 196608 exefs/main ModuleId (ADR-005)
GAME_DIR = "{install}/game"
INI = GAME_DIR + "/work/build/hwaoi196608/hwaoi.ini"
SAVES = GAME_DIR + "/work/saves/hwaoi196608"
# Linux: the newest glibc any program or library of the AppImage may ask for (LLVM's release binaries and the
# programs built on Ubuntu 22.04 need 2.34; the game the PC builds needs the sniper sysroot's 2.31), and the libraries
# an ELF file may need from the PC: the C runtime, Vulkan's loader, and for the launcher's window GTK 3 and WebKitGTK
# 4.1 (the AppRun checks those before it opens the window; aod-cli and the game need none of them).
LINUX_GLIBC = (2, 34)
# The launcher's window (AgeOfDecomp) and the WebKitGTK 4.1, GTK 3 and the rest of usr/ it brings come from Ubuntu 22.04
# (packaging/linux/bundle-window.sh), and three of those libraries take `hypot` from its libm at GLIBC_2.35
# (libcairo.so.2, libjavascriptcoregtk-4.1.so.0, libwebkit2gtk-4.1.so.0; release 0.4.0's first build): the window needs
# 2.35. RecompLauncher never opens it (AppRun hands `cli` and `--play` to aod-cli), so the profile's floor stays
# LINUX_GLIBC, and on an older PC AppRun says so instead of opening the window.
LINUX_WINDOW_GLIBC = (2, 35)
# OpenSSL 3 (HTTPS: update checks, the opt-in diagnostics) is the system's on every distribution the glibc floor
# names (Ubuntu 22.04, Debian 12, Fedora 36, SteamOS 3), as in RecompLauncher's own Linux builds.
LINUX_SYSTEM_LIBS = {"libc.so.6", "libm.so.6", "libdl.so.2", "libpthread.so.0", "librt.so.1", "libutil.so.1",
                     "ld-linux-x86-64.so.2", "libgcc_s.so.1", "libstdc++.so.6", "libz.so.1", "libvulkan.so.1",
                     "libssl.so.3", "libcrypto.so.3"}
LINUX_WINDOW_LIBS = {"libgtk-3.so.0", "libgdk-3.so.0", "libgdk_pixbuf-2.0.so.0", "libcairo.so.2", "libgobject-2.0.so.0",
                     "libglib-2.0.so.0", "libgio-2.0.so.0", "libdbus-1.so.3", "libwebkit2gtk-4.1.so.0",
                     "libjavascriptcoregtk-4.1.so.0", "libsoup-3.0.so.0"}
# With the window's own WebKitGTK and GTK in usr/ (packaging/linux/bundle-window.sh, GitHub #51), what the window and
# those libraries still take from the PC: the graphics driver's OpenGL/EGL, the display server's client libraries and
# the font stack, as in that script's keep_system (the AppImage project's excludelist).
LINUX_DESKTOP_LIBS = ("libGL.so.*", "libEGL.so.*", "libGLX.so.*", "libGLdispatch.so.*", "libOpenGL.so.*",
                      "libGLESv1_CM.so.*", "libGLESv2.so.*", "libglapi.so.*", "libgbm.so.*", "libdrm.so.*", "libdrm_*",
                      "libX11.so.*", "libX11-xcb.so.*", "libxcb.so.*", "libxcb-*", "libXau.so.*", "libXdmcp.so.*",
                      "libxshmfence.so.*", "libwayland-client.so.*", "libwayland-server.so.*", "libwayland-egl.so.*",
                      "libwayland-cursor.so.*", "libfontconfig.so.*", "libfreetype.so.*", "libharfbuzz.so.*",
                      "libexpat.so.*", "libasound.so.*", "libuuid.so.*", "libcom_err.so.*", "libgpg-error.so.*",
                      "libudev.so.*", "libsystemd.so.*", "libresolv.so.*", "libmvec.so.*")
# Extensions that must never be in a release (game content, keys, dumps).
FORBIDDEN = {".nup", ".nsp", ".nsz", ".xci", ".xcz", ".nca", ".ncz", ".nso", ".nro", ".npdm", ".keys", ".tik", ".bfres",
             ".sarc", ".zs", ".bntx", ".bfsha", ".g1t", ".g1m", ".ktf2", ".ktsl2stbin", ".rdb", ".fdata"}
FORBIDDEN_NAMES = {"prod.keys", "title.keys", "dev.keys", "hwaoi.exe", "hwaoi"}
# The longest path the Windows zip may hold, its top folder included. Windows' own "Extract all" leaves out a file
# whose whole path is over 260 characters, and a Downloads folder with a folder of the zip's name around the zip's own
# takes about 70 to 110 of them: a player's setup stopped at a translator source 154 characters long in the zip
# (GitHub #110). 0.4.3's longest is 142, a licence in numpy's dist-info.
MAX_ZIP_PATH = 145


def version() -> str:
    return json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))["version"]


def with_tip(s: dict) -> str:
    return f"{s['help']} {s['tip']}" if s.get("tip") else s["help"]


def manifest() -> dict:
    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    group_label = {g["id"]: g["label"] for g in cat["groups"]}
    settings = []
    for s in cat["settings"]:
        if s["kind"] == "dynamic":
            continue  # graphics card / controller pickers need live data: the Age of Decomp window has them
        # RecompLauncher shows one text per setting: the help and, after it, how to set it best
        row = {"id": s["key"], "label": s["label"], "help": with_tip(s), "group": group_label[s["group"]]}
        if s.get("advanced"):
            row["advanced"] = True
        if s["kind"] == "toggle":
            row["choices"] = [{"label": "Off", "set": {s["key"]: "0"}}, {"label": "On", "set": {s["key"]: "1"}}]
        elif s["kind"] == "choice":
            row["choices"] = [{"label": c["label"], "set": {s["key"]: c["value"]}} for c in s["choices"]]
        elif s["kind"] == "slider":
            row["slider"] = {"key": s["key"], "min": s["min"], "max": s["max"], "step": s["step"],
                             "format": s.get("format", "%g")}
        row["defaults"] = {s["key"]: s["default"]}
        if s.get("when"):
            row["when"] = s["when"]
            for k in s["when"]:
                dep = next(x for x in cat["settings"] if x["key"] == k)
                row["defaults"][k] = dep["default"]
        settings.append(row)
    return {
        "$schema": "https://recomplauncher.com/schema/recomplauncher.json",
        "format": 1,
        "name": "Age of Decomp",
        "repo": "iCosiSenpai/age-of-decomp",
        # What the PC needs, shown on the game's page (RecompLauncher warns on an older system and never stops the
        # game): Linux's glibc is the newest any program RecompLauncher starts from the AppImage asks for (LINUX_GLIBC,
        # `release.py linux` checks it), set by LLVM's binaries and the programs built on Ubuntu 22.04; the launcher's
        # own window, which RecompLauncher never opens, needs LINUX_WINDOW_GLIBC.
        "system": {"windows": {"version": "10", "graphics": {"vulkan": "1.3"}},
                   "linux": {"glibc": ".".join(map(str, LINUX_GLIBC)), "graphics": {"vulkan": "1.3"}},
                   # the README's Requirements in the guide's words: launchers after 0.95 beta 2 show them
                   "minimum": {"cpu": "A processor with AVX2", "cpu_features": ["avx2"],
                               "gpu": "A graphics card with Vulkan 1.3 and VK_EXT_external_memory_host",
                               "ram": "16 GB", "storage": "About 25 GB free for the build"},
                   "recommended": {"ram": "32 GB"},
                   "notes": "4K needs a graphics card with 16 GB of video memory. On Linux, kernel 6.7 or newer "
                            "is faster."},
        # The player's copy is a named input: RecompLauncher's one way to ask for a file from 0.90 beta 68 on (its
        # top-level `game` section is deprecated there, and beta 65 and 66 refused it next to named inputs, player
        # report RL-1). Beta 68 is what players have (released 2026-11-23), so RecompLauncher looks at the picked
        # file itself: `check.nup_build_id` is the ModuleId of the newest title's exefs/main, and a copy without
        # update 1.0.3 is refused when it is picked. The setup step still checks the file first (modules and
        # resource inventory, exit 3 with the reason, shown by RecompLauncher as the setup's error).
        "inputs": [
            # Short: Easy Setup shows the label as the box's title and again under it until a file is chosen.
            {"id": "nup", "label": "Your Age of Imprisonment .nup with update 1.0.3", "role": "game",
             "formats": [{"type": "file", "extensions": ["nup"]}], "check": {"nup_build_id": BUILD_ID}},
            {"id": "dlc", "label": "Your DLC dump (.nup), if you have it", "role": "dlc", "optional": True,
             "formats": [{"type": "file", "extensions": ["nup"]}]},
            # DLAA (temporal = dlaa): on RTX PCs RecompLauncher fetches NVIDIA's nvngx_dlss.dll from NVIDIA's DLSS
            # repo, checks NVIDIA's signature and hands its path to --play (never shipped by us; other PCs skip it,
            # and the argument with {input:dlss} is left out).
            {"id": "dlss", "label": "NVIDIA DLSS", "role": "runtime", "shared": "nvidia.dlss", "optional": True},
        ],
        # The setup step is the program players start (RecompLauncher's guide: "Ship one program, and keep it the
        # one players start"): AgeOfDecomp.exe runs `cli …` without a window (main.rs, cli.rs), and the AppImage's
        # AppRun hands `cli …` to aod-cli. aod-cli.exe stays in the zip for a console and the launcher's updates.
        "prepare": {
            "program": ["AgeOfDecomp.exe", "AgeOfDecomp-x86_64.AppImage"],
            "args": ["cli", "prepare", "--game", "{input:nup}", "--out", GAME_DIR, "--dlc={input:dlc}"],
            "label": "Building the game for this PC from your copy (about 10 minutes on a fast PC)",
            # No `timeout` and no `version`: RecompLauncher 0.90 beta 68 took both out of its format. The step has
            # no time limit and runs again by itself after every new release (a run on a finished build of the same
            # engine reuses every stage: about ten seconds).
            "done": [GAME_DIR + f"/aod-ready-v{PREPARE_VERSION}.json"],
            # Frame generation (frame_gen) needs NVIDIA's nvngx_dlssg.dll, which is not ours to ship, and the shared
            # nvidia.dlss input is the DLSS file alone: the setup step fetches it from NVIDIA's DLSS repository into
            # {data}/ngx when the player ticks this (the SDK guide's "Vendor SDKs the build needs"). Ticking is the
            # player accepting NVIDIA's licence, which the second argument passes on; off, the step is as before.
            "options": [{
                "id": "frame_gen", "label": "NVIDIA frame generation",
                "note": "Downloads NVIDIA's frame generation file (7 MB) from NVIDIA. For GeForce RTX 40 and 50 cards.",
                "gpu": "nvidia", "os": ["windows"],
                "args": ["--fetch-frame-gen", "--accept-nvidia-license"],
                "license": {"name": "NVIDIA RTX SDKs license",
                            "url": "https://github.com/NVIDIA/DLSS/blob/v310.9.16/LICENSE.txt"},
            }],
        },
        # The copy in start too: the game reads the player's .nup while it plays (raw RomFS members stay in it);
        # --play checks it is the copy of the build and hands where it is now to the game (game.rs, HWAOI_NUP_PATH).
        # One argument, as the SDK guide asks.
        # `opens`: what a player sees after Play (RecompLauncher's guide after 64fb72f, #1852: Straight to Game in
        # Launcher Support). `--play` starts the built game without the launcher's window (lib.rs headless), the
        # guide's "Your launcher starts the game without showing its window" = "game". Older launchers ignore the key.
        "start": {
            "program": ["AgeOfDecomp.exe", "AgeOfDecomp-x86_64.AppImage"],
            "args": ["--play", "--game-dir", GAME_DIR, "--game={input:nup}", "--dlss={input:dlss}"],
            "opens": "game",
        },
        # `new`: the engine's own first hwaoi.ini (compiler/backend.py), used if RecompLauncher has to create the file
        # (a setting changed before setup): the setup step moves such an early file aside and merges it back after
        # the build (prepare.rs set_aside_early_files), because the engine only builds into an empty folder.
        "config": [{"id": "main", "format": "ini", "file": [{"path": INI}],
                    "new": {"output_res": "auto", "render_scale": "100", "fps_limit": "60"}}],
        "settings": settings,
        "groups": [{"id": "Performance", "advanced": True}, {"id": "Diagnostics", "advanced": True}],
        "saves": [SAVES],
        # mods: the game folder's own (paths.rs game_mods_dir, runtime/romfs.c), which RecompLauncher shows only through
        # an action that opens it (its guide after 548992e, #1016). It makes the folder when it opens it: before the
        # first build the setup moves it aside with the saves and puts it back (prepare.rs set_aside_early_files).
        "folders": {"saves": [{"path": SAVES}], "logs": [{"path": GAME_DIR + "/logs"}],
                    "mods": [{"path": GAME_DIR + "/mods"}]},
        "actions": [
            {"id": "saves", "label": "Saves", "help": "Your save data.", "open": "saves"},
            {"id": "logs", "label": "Logs", "help": "The game's logs, for bug reports.", "open": "logs"},
            {"id": "mods", "label": "Open Mods Folder",
             "help": "Fan translations and other mods: put each one here as <mod name>/romfs/...", "open": "mods"},
        ],
        "exit_codes": {
            "0": "ok",
            # RecompLauncher's crash window offers "Set Up Your Game Copy" only under a text that starts with "The game
            # is not built yet" or "Game files not found" (its guide at f3c218f)
            "64": "The game is not built yet for this version. Press Set Up Your Game Copy.",
            "65": "Game files not found: your .nup is missing or is not the copy the game was built from. Press Set Up "
                  "Your Game Copy and pick that copy.",
            # the runtime's rt_fatal (dispatch.c) and crash handler (main.c); the log's end is also on stderr (--play)
            "70": "The game stopped on an error. Its log says why: send the newest game-*.log from Logs with your report.",
            "71": "The game crashed. Send the newest game-*.log from Logs with your report.",
            # dispatch.h RT_EXIT_DEVICE_LOST
            "72": "The graphics driver stopped the game. Your last save is kept: start the game again, and update the "
                  "graphics driver if it comes back.",
            # main.c: a second copy of the game on one profile folder
            "73": "The game is already running with the same saves. Close that one first, then start the game "
                  "again.",
            # game.rs RESTART_EXIT, seen only when the menu's Restart comes within seconds of the start
            "75": "The game asked to start again right after it started. Press Play.",
        },
        # RecompLauncher's looks (its Shader tab: ReShade filters it adds for the game's process). The game draws with
        # Vulkan, which RecompLauncher cannot work out from the start program: AgeOfDecomp.exe is the launcher's
        # window and starts the game, which takes the Vulkan layer from the environment. On for a first test
        # (2026-11-23): the same renderer in TotK PC Recomp runs them; not yet seen here, with frame generation or HDR
        # least of all (the looks leave an HDR picture alone).
        "looks": {"graphics": "vulkan"},
        # Recomp Achievements (GitHub #196): live with the release this file is in, and nobody checks them in between. The
        # launcher gives the game the list's events (game.rs), runtime/achievements.c knows what each one means.
        "achievements": json.loads((ROOT / "packaging/achievements.json").read_text(encoding="utf-8")),
    }


def cmd_docs(_a) -> None:
    """docs/SETTINGS.md from the catalogue."""
    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    out = ["# Settings", "",
           "Generated by `py tools/release.py docs` from `apps/launcher/src/lib/settings/catalog.json`. The game reads them",
           "from `hwaoi.ini` next to `hwaoi.exe` (`<game folder>/work/build/hwaoi196608/`); an environment variable",
           "`HWAOI_<KEY>` overrides the file (and locks that row of the in-game menu). *Restart*: read at start only.", ""]
    for g in cat["groups"]:
        out += [f"## {g['label']}" + (" (advanced)" if g.get("advanced") else ""), "",
                "| Key | Setting | Values | Default | Restart |", "|---|---|---|---|---|"]
        for s in (x for x in cat["settings"] if x["group"] == g["id"]):
            if s["kind"] == "choice":
                vals = ", ".join(f"`{c['value'] or '(empty)'}` {c['label']}" for c in s["choices"])
            elif s["kind"] == "toggle":
                vals = "`0` off, `1` on"
            elif s["kind"] == "slider":
                vals = f"{s['min']} – {s['max']} (step {s['step']})"
            else:   # player 1 has no none (it would leave the game with no input: SettingRow.svelte, settings.rs)
                vals = {"gpus": "empty = automatic, or the card's name as the launcher and the log show it (a second card "
                                "of the same name: `name (2)`)",
                        "pads": "`auto`, `keyboard`, " + ("" if s["key"] == "player1_device" else "`none`, ") +
                                "`pad:<SDL GUID>:<n>`",
                        "outputs": "empty = the system's, or the output's name as the launcher and the menu show it"}[s["source"]]
            out.append(f"| `{s['key']}` | {s['label']} — {with_tip(s)} | {vals} | `{s['default'] or '(empty)'}` | "
                       f"{'yes' if s.get('restart') else ''} |")
        out.append("")
    (ROOT / "docs/SETTINGS.md").write_text("\n".join(out), encoding="utf-8", newline="\n")
    print("wrote docs/SETTINGS.md")


def cmd_manifest(_a) -> None:
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {MANIFEST.relative_to(ROOT)} ({len(manifest()['settings'])} settings)")


def check(folder: Path) -> list[str]:
    bad = []
    for p in folder.rglob("*"):
        if p.is_file() and (p.suffix.lower() in FORBIDDEN or p.name.lower() in FORBIDDEN_NAMES):
            bad.append(str(p.relative_to(folder)))
    return bad


def too_long(folder: Path, top: str) -> list[str]:
    """The files of the release folder whose path in its zip (top/...) is longer than MAX_ZIP_PATH, longest first."""
    paths = [f"{top}/{p.relative_to(folder).as_posix()}" for p in folder.rglob("*") if p.is_file()]
    return sorted((p for p in paths if len(p) > MAX_ZIP_PATH), key=len, reverse=True)


def sha256(p: Path) -> str:
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_engine(engine: Path) -> int:
    """The copied engine must be exactly what `engine.py stage` hashed into bundle.json: nothing added after staging
    (logs, saves, generated C, a test's leftovers), nothing missing or changed. Python bytecode caches, which running
    the staged Python writes, are dropped from the copy. Returns the number of files."""
    files = json.loads((engine / "bundle.json").read_text(encoding="utf-8"))["files"]
    for cache in sorted(engine.rglob("__pycache__"), reverse=True):
        if cache.is_dir() and not cache.is_symlink():
            shutil.rmtree(cache)
    found = {p.relative_to(engine).as_posix() for p in engine.rglob("*") if p.is_file()} - {"bundle.json"}
    problems = ([f"added after staging: {rel}" for rel in sorted(found - files.keys())] +
                [f"missing: {rel}" for rel in sorted(files.keys() - found)] +
                [f"changed: {rel}" for rel in sorted(found & files.keys()) if sha256(engine / rel) != files[rel]])
    if problems:
        sys.exit("the engine bundle differs from its bundle.json; run tools/engine.py stage again:\n" +
                 "\n".join(problems[:40]) + (f"\n… {len(problems) - 40} more" if len(problems) > 40 else ""))
    return len(files)


def verify_zip(z: Path, folder: Path, top: str) -> None:
    """The archive holds exactly the release folder, and every member reads back with its CRC."""
    want = {f"{top}/{p.relative_to(folder).as_posix()}": p.stat().st_size for p in folder.rglob("*") if p.is_file()}
    with zipfile.ZipFile(z) as zf:
        infos = [i for i in zf.infolist() if not i.filename.endswith("/")]
        broken = zf.testzip()
    names = [i.filename for i in infos]
    sizes = {i.filename: i.file_size for i in infos}
    if len(names) != len(set(names)) or sizes != want or broken:
        sys.exit(f"{z.name} does not match {folder.name}: {len(set(sizes.items()) ^ set(want.items()))} differing "
                 f"entries, {len(names) - len(set(names))} repeated, first bad member {broken}")


def stale_engine_files(engine: Path) -> list[str]:
    """The repository's engine files that the staged bundle does not carry as they are now (VERSION is the bundle's
    own: the stage writes the release's number there)."""
    sys.path.insert(0, str(ROOT / "tools"))   # `py -I` leaves the script's folder out of the path
    import engine as engine_tool   # tools/engine.py: the same list of files and the same hash as its stage

    staged = json.loads((engine / "bundle.json").read_text(encoding="utf-8")).get("files", {})
    current = engine_tool.source_files()
    # Both ways: a file the repository no longer has, still in the bundle, makes it stale as well
    gone = sorted({p[len("source/"):] for p in staged if p.startswith("source/")} - {*current, "VERSION"})
    return [name for name in current
            if name != "VERSION" and staged.get(f"source/{name}") != engine_tool.sha256(engine_tool.ENGINE / name)] + gone


def marked_programs(engine: Path) -> list[str]:
    """The bundle's .NET programs that would not start on a Windows 10 without later updates (engine.py cet_marked)."""
    sys.path.insert(0, str(ROOT / "tools"))
    import engine as engine_tool

    return engine_tool.cet_programs(engine)


def missing_fsr(engine: Path) -> list[str]:
    """AMD's FSR files a Windows bundle lacks (engine.py stage puts them in fsr/): the launcher copies them next to the
    game, and RecompLauncher's guide (after 55d92d5) leaves a release nothing to download that it may ship itself."""
    sys.path.insert(0, str(ROOT / "tools"))
    import engine as engine_tool

    return [name for name in engine_tool.FSR_DLLS.values() if not (engine / "fsr" / name).is_file()]


def release_info(allow_dirty: bool, engine: Path) -> dict:
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()

    dirty = bool(git("status", "--porcelain"))
    if dirty and not allow_dirty:
        sys.exit("repository has uncommitted changes; commit them or pass --allow-dirty")
    if dirty:
        print("releasing a dirty repository (--allow-dirty)")
    bundle = json.loads((engine / "bundle.json").read_text(encoding="utf-8"))
    # A clean repository is not enough: the bundle may have been staged while engine files were uncommitted, or
    # before the last engine change. A release carries the engine of its commit.
    if bundle.get("dirty") and not allow_dirty:
        sys.exit("the engine bundle was staged from uncommitted engine files; run tools/engine.py stage again "
                 "(or pass --allow-dirty)")
    stale = stale_engine_files(engine)
    if stale and not allow_dirty:
        sys.exit(f"the engine bundle is not this repository's engine: {len(stale)} file(s) differ, the first is "
                 f"{stale[0]}; run tools/engine.py stage again (or pass --allow-dirty)")
    if stale:
        print(f"releasing an engine bundle that differs from the repository in {len(stale)} file(s) (--allow-dirty)")
    runtime_version = (engine / "source/VERSION").read_text(encoding="utf-8").strip()
    if bundle.get("version") != version() or runtime_version != version():
        sys.exit("engine/compiler versions differ; run tools/engine.py stage again")
    if bundle.get("aod_prepare_version") != int(PREPARE_VERSION):
        sys.exit("engine/setup versions differ; run tools/engine.py stage again")
    return {"compiler_version": version(), "repository_revision": git("rev-parse", "HEAD"), "engine_source_revision": bundle["source_revision"],
            "dirty": dirty, "engine_dirty": bool(bundle.get("dirty", False))}


def cmd_windows(a) -> None:
    ver = version()
    name = f"AgeOfDecomp-v{ver}-Windows-x64"
    out = ROOT / "out/release" / name
    engine = ROOT / "out/engine/windows"
    # Use the Cargo binary from the same build as aod-cli. Tauri's optional
    # bundling step may have left an older renamed AgeOfDecomp.exe beside it.
    exe = TAURI / "target/release/age-of-decomp.exe"
    cli = TAURI / "target/release/aod-cli.exe"
    for need in (engine / "bundle.json", exe, cli):
        if not need.is_file():
            sys.exit(f"missing {need}: stage the engine, run `pnpm build` in apps/launcher, then "
                     "`cargo build --locked --release --bins --features tauri/custom-protocol` in src-tauri")
    info = release_info(a.allow_dirty, engine)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copy2(exe, out / "AgeOfDecomp.exe")
    shutil.copy2(cli, out / "aod-cli.exe")
    shutil.copytree(engine, out / "engine")
    print(f"engine: {verify_engine(out / 'engine')} files match bundle.json")
    marked = marked_programs(out / "engine")
    if marked:
        sys.exit(f"marked for shadow stacks, which .NET cannot use on every Windows 10: {', '.join(marked)}; build the "
                 "translator and stage the engine again")
    no_fsr = missing_fsr(out / "engine")
    if no_fsr:
        sys.exit(f"the engine bundle has no {', '.join(no_fsr)} in fsr/: run tools/engine.py stage again")
    cmd_manifest(a)
    shutil.copy2(MANIFEST, out / "recomplauncher.json")
    shutil.copy2(ROOT / "LICENSE", out / "LICENSE.txt")
    lic = out / "licenses"
    lic.mkdir()
    shutil.copy2(ROOT / "THIRD_PARTY_NOTICES.md", lic / "THIRD_PARTY_NOTICES.md")
    for f in (ROOT / "apps/launcher/src/assets/fonts").glob("OFL-*.txt"):
        shutil.copy2(f, lic / f.name)
    (out / "README.txt").write_text(
        f"Age of Decomp {ver} (Windows x64)\n\n"
        "A native PC build of your own Hyrule Warriors: Age of Imprisonment (Nintendo Switch 2). This package contains\n"
        "no game code or data: the game is built on this PC from your own .nup dump (the game with update 1.0.3).\n\n"
        "Extract this ZIP into a short folder, such as C:\\Games\\AgeOfDecomp: Windows leaves out files whose path\n"
        "is too long, and the setup then stops at its first check.\n\n"
        "1. Run AgeOfDecomp.exe and follow Setup: pick your .nup, check it, choose a folder (25 GB free), Build.\n"
        "2. Press Play. Settings: in the launcher, or in game with Esc. F10 performance overlay, F11 fullscreen.\n\n"
        "RecompLauncher: this folder carries recomplauncher.json (one-click setup, settings, Big Picture).\n"
        "Updating: use System > Updates in Age of Decomp. Rebuild through Setup after an engine update.\n"
        "Manual updates: extract the new release over this folder; your build, settings and saves are kept.\n"
        "Command line: `AgeOfDecomp.exe cli prepare|play|verify …` (RecompLauncher's setup step), or aod-cli.exe\n"
        "with the same commands in a console.\n"
        "Licences: LICENSE.txt, licenses/ and engine/licenses/. Not affiliated with Nintendo or Koei Tecmo.\n",
        encoding="utf-8")
    (out / "build-info.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8", newline="\n")
    bad = check(out)
    if bad:
        sys.exit("release contains forbidden files:\n" + "\n".join(bad))
    long_paths = too_long(out, name)
    if long_paths:
        sys.exit(f"paths longer than {MAX_ZIP_PATH} characters in the zip (Windows' Extract all would leave them out):\n"
                 + "\n".join(long_paths[:20]))
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"staged {out.relative_to(ROOT)} ({size / 2**20:.0f} MiB)")
    if a.zip:
        z = out.parent / f"{name}.zip"
        if z.exists():
            z.unlink()
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for p in sorted(out.rglob("*")):
                if p.is_file():
                    zf.write(p, Path(name) / p.relative_to(out))
        verify_zip(z, out, name)
        sums = out.parent / "SHA256SUMS.txt"
        # LF line ends: `sha256sum -c` on Linux reads a CRLF line's name with the CR and finds no file.
        sums.write_text(f"{sha256(z)}  {z.name}\n", encoding="ascii", newline="\n")
        print(f"zip {z.relative_to(ROOT)} ({z.stat().st_size / 2**20:.0f} MiB), {sums.name}")


def cmd_linux(a) -> None:
    """The AppImage's AppDir: AppRun (a leading `cli` goes to aod-cli, anything else to the launcher), the launcher,
    aod-cli, usr/ (the window's WebKitGTK and GTK, from window.tar beside the programs: bundle-window.sh), engine/
    (out/engine/linux), recomplauncher.json, the .desktop file and icon, licences."""
    ver = version()
    name = f"AgeOfDecomp-v{ver}-Linux-x64"
    dest = Path(a.dest).expanduser().resolve() if a.dest else ROOT / "out/release"
    out = dest / f"{name}.AppDir"
    engine = ROOT / "out/engine/linux"
    bins = Path(a.bin_dir).expanduser() if a.bin_dir else TAURI / "target/release"
    exe = bins / "age-of-decomp"
    cli = bins / "aod-cli"
    for need in (engine / "bundle.json", exe, cli):
        if not need.is_file():
            sys.exit(f"missing {need}: run tools/engine.py stage and build the launcher on Linux first "
                     "(pnpm build; cargo build --release --features tauri/custom-protocol)")
    info = release_info(a.allow_dirty, engine)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    linux = ROOT / "packaging/linux"
    for src, dst in ((exe, "AgeOfDecomp"), (cli, "aod-cli"), (linux / "AppRun", "AppRun")):
        shutil.copyfile(src, out / dst)
        os.chmod(out / dst, 0o755)
    # The window's WebKitGTK and GTK (bundle-window.sh, beside the programs as window.tar: a tar keeps the helpers'
    # modes through the release workflow's artifacts). A release needs them; a developer's AppDir may use the PC's.
    window = bins / "window.tar"
    if window.is_file():
        with tarfile.open(window) as t:
            t.extractall(out / "usr", filter="tar")
        unlicensed = unlicensed_window_files(out / "usr")
        if unlicensed:
            sys.exit(f"no licence in usr/share/licenses for {', '.join(unlicensed[:8])}: see bundle-window.sh")
        print(f"window: {sum(1 for p in (out / 'usr').rglob('*') if p.is_file())} files of WebKitGTK and GTK in usr/")
    elif a.appimage:
        sys.exit(f"missing {window}: run packaging/linux/bundle-window.sh after build-launcher.sh (GitHub #51)")
    else:
        print(f"window: no {window.name}, so the window needs WebKitGTK 4.1 from the PC")
    shutil.copytree(engine, out / "engine", symlinks=True)
    print(f"engine: {verify_engine(out / 'engine')} files match bundle.json")
    shutil.copyfile(linux / "age-of-decomp.desktop", out / "age-of-decomp.desktop")
    shutil.copyfile(TAURI / "icons/128x128@2x.png", out / "age-of-decomp.png")   # 256x256
    (out / ".DirIcon").symlink_to("age-of-decomp.png")
    cmd_manifest(a)
    shutil.copy2(MANIFEST, out / "recomplauncher.json")
    shutil.copy2(ROOT / "LICENSE", out / "LICENSE.txt")
    lic = out / "licenses"
    lic.mkdir()
    shutil.copy2(ROOT / "THIRD_PARTY_NOTICES.md", lic / "THIRD_PARTY_NOTICES.md")
    for f in (ROOT / "apps/launcher/src/assets/fonts").glob("OFL-*.txt"):
        shutil.copy2(f, lic / f.name)
    (out / "README.txt").write_text(
        f"Age of Decomp {ver} (Linux x86-64 AppImage)\n\n"
        "A native PC build of your own Hyrule Warriors: Age of Imprisonment (Nintendo Switch 2). This package contains\n"
        "no game code or data: the game is built on this PC from your own .nup dump (the game with update 1.0.3).\n\n"
        "Needs a 64-bit Linux with glibc 2.34 or newer (SteamOS 3, Ubuntu 22.04, Debian 12, Fedora 36 or newer) and a\n"
        "Vulkan 1.3 driver (Mesa or NVIDIA); Linux 6.7 or later is faster. Nothing to install: the compiler that\n"
        "builds the game on this PC is inside, and so are WebKitGTK 4.1 and GTK 3 for the launcher's own window\n"
        "(usr/), so it opens on a Steam Deck too. RecompLauncher can also set up and play the game without it.\n\n"
        "1. Run the AppImage and follow Setup: pick your .nup, check it, choose a folder (25 GB free), Build.\n"
        "2. Press Play. Settings: in the launcher, or in game with Esc. F10 performance overlay, F11 fullscreen.\n\n"
        "Command line: `AgeOfDecomp-…AppImage cli prepare|play|verify …` and `--play` run aod-cli (RecompLauncher\n"
        "uses them). Licences: LICENSE.txt, licenses/ and engine/licenses/. Not affiliated with Nintendo or Koei Tecmo.\n",
        encoding="utf-8")
    (out / "build-info.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8", newline="\n")
    bad = check(out)
    if bad:
        sys.exit("release contains forbidden files:\n" + "\n".join(bad))
    check_linux_programs(out)
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file() and not p.is_symlink())
    print(f"staged {out} ({size / 2**20:.0f} MiB)")
    if a.appimage:
        # An AppImage (type 2) is the runtime ELF followed by a squashfs of the AppDir, which is all appimagetool does
        # without update information or signatures: mksquashfs (squashfs-tools) + the pinned runtime.
        if not shutil.which("mksquashfs"):
            sys.exit("mksquashfs not found: install squashfs-tools")
        sys.path.insert(0, str(ROOT / "tools"))
        import engine as eng   # the pinned downloads (tools/engine.py PINS)
        runtime = eng.fetch("appimage-runtime")
        image = dest / f"{name}.AppImage"
        squash = dest / f"{name}.squashfs"
        for old in (image, squash):
            if old.exists():
                old.unlink()
        subprocess.run(["mksquashfs", str(out), str(squash), "-root-owned", "-noappend", "-quiet",
                        "-comp", "zstd", "-Xcompression-level", "19", "-b", "1M"], check=True)
        with image.open("wb") as f:
            f.write(runtime.read_bytes())
            with squash.open("rb") as s:
                shutil.copyfileobj(s, f, 1 << 20)
        squash.unlink()
        os.chmod(image, 0o755)
        tarball = dest / f"{name}.tar.xz"
        pack_tarball(out, tarball, name)
        sums = dest / "SHA256SUMS-Linux.txt"
        sums.write_text(f"{sha256(image)}  {image.name}\n{sha256(tarball)}  {tarball.name}\n", encoding="ascii",
                        newline="\n")
        print(f"AppImage {image} ({image.stat().st_size / 2**20:.0f} MiB), {tarball.name} "
              f"({tarball.stat().st_size / 2**20:.0f} MiB), {sums.name}")


UNTESTED_MARK = "**Not tested here:**"
UNTESTED_TAIL = " Every release's notes say so."


def untested_note(changelog: str) -> str:
    """The changelog's opening paragraph on what the maintainer cannot test (Linux, SteamOS, Radeon, PlayStation
    controllers), on one line and without its last sentence: every release's notes end with it (Senpai, 2026-11-26)."""
    lines = changelog.split("\n## ", 1)[0].splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(UNTESTED_MARK)), None)
    if start is None:
        sys.exit(f"docs/CHANGELOG.md has no paragraph starting with {UNTESTED_MARK} before its first version")
    end = next((i for i in range(start, len(lines)) if not lines[i].strip()), len(lines))
    text = " ".join(line.strip() for line in lines[start:end])
    return text.removesuffix(UNTESTED_TAIL)


# The invite to the project's Discord server (README, the launcher's bottom bar: lib.rs LINKS), in every release's notes:
# GitHub's release page and RecompLauncher, which shows the notes to players when it updates the game.
COMMUNITY = "**Help, news and chat:** [Senpai's Clubroom on Discord](https://discord.gg/4jWhecrNgd)."


def release_notes(changelog: str, ver: str) -> str:
    """The section `## <ver> (…)` of the changelog, its lines joined the way GitHub's release page needs them: a list
    item or a paragraph on one line (the changelog wraps them at 120 columns; GitHub keeps those breaks), then the
    invite to the Discord server and the changelog's note on what is not tested here, which ends them."""
    note = untested_note(changelog)
    lines = changelog.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(f"## {ver} ")), None)
    if start is None:
        sys.exit(f"docs/CHANGELOG.md has no section for {ver}")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    out: list[str] = []
    for line in lines[start + 1:end]:
        joinable = out and out[-1] and not out[-1].startswith("#")
        nested = line.lstrip().startswith("- ")                    # an item of a list inside an item: a line of its own
        if line.startswith("  ") and line.strip() and joinable and not nested:   # a wrapped list item goes on
            out[-1] += " " + line.strip()
        elif line and not line.startswith(("#", "- ", "  ")) and joinable and not out[-1].startswith("- "):
            out[-1] += " " + line.strip()                             # a wrapped paragraph goes on
        else:
            out.append(line.rstrip())
    while out and not out[0]:
        out.pop(0)
    while out and not out[-1]:
        out.pop()
    if COMMUNITY not in out:
        out += ["", COMMUNITY]
    if note not in out:
        out += ["", note]
    return "\n".join(out) + "\n"


def cmd_notes(a) -> None:
    text = release_notes((ROOT / "docs/CHANGELOG.md").read_text(encoding="utf-8"), version())
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {a.out}")
    else:
        # UTF-8 whatever the console's code page: on Windows stdout is cp1252 and the notes have arrows and dashes.
        sys.stdout.flush()
        sys.stdout.buffer.write(text.encode("utf-8"))
        sys.stdout.buffer.flush()


def elf_info(path: Path) -> tuple[list[str], list[str], tuple[int, ...]]:
    """An ELF file's DT_NEEDED libraries, its RUNPATH/RPATH folders and the newest GLIBC_ symbol version it asks for
    (binutils' readelf)."""
    import re
    dyn = subprocess.run(["readelf", "-d", "-W", str(path)], capture_output=True, text=True, check=True).stdout
    ver = subprocess.run(["readelf", "-V", "-W", str(path)], capture_output=True, text=True, check=True).stdout
    needed = re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", dyn)
    runpath = [d for found in re.findall(r"\((?:RUNPATH|RPATH)\)\s+Library r(?:un)?path: \[([^\]]*)\]", dyn)
               for d in found.split(":") if d]
    newest = max((tuple(map(int, v.split("."))) for v in re.findall(r"GLIBC_(\d+(?:\.\d+)+)", ver)), default=(0,))
    return needed, runpath, newest


def unlicensed_window_files(usr: Path) -> list[str]:
    """The window's libraries and helpers in usr/lib whose package, or whose package's licence file, is not in
    usr/share/licenses (packaging/linux/bundle-window.sh writes both). Up to 0.4.9 seven libraries had neither."""
    licences = usr / "share" / "licenses"
    table = licences / "libraries.txt"
    owners = dict(line.rsplit(" ", 1) for line in table.read_text(encoding="utf-8").splitlines()) if table.is_file() else {}
    return sorted(rel for p in (usr / "lib").rglob("*") if p.is_file() and p.name != "loaders.cache"
                  for rel in [p.relative_to(usr).as_posix()]
                  if rel not in owners or not (licences / f"{owners[rel]}.copyright").is_file())


def check_linux_programs(out: Path) -> None:
    """Every ELF file of the AppDir (the sysroot aside: glibc itself, which only the build's link reads) asks for no
    glibc newer than LINUX_GLIBC (the launcher's window and usr/: LINUX_WINDOW_GLIBC), and each library it needs is one every PC has or one the loader finds in the folder
    through the file's own RUNPATH ($ORIGIN), as the loader would. The launcher's window and its libraries in usr/ may
    also need what a PC with a desktop has (LINUX_DESKTOP_LIBS), and GTK and WebKitGTK only when usr/ lacks them. The
    two programs must be x86-64 Linux executables, and no link may lead outside the folder."""
    if not shutil.which("readelf"):
        sys.exit("readelf not found: install binutils")
    for name in ("AgeOfDecomp", "aod-cli"):
        head = (out / name).read_bytes()[:20]
        if head[:4] != b"\x7fELF" or head[4] != 2 or int.from_bytes(head[18:20], "little") != 62:
            sys.exit(f"{name} is not an x86-64 Linux program: build it with packaging/linux/build-launcher.sh")
    sysroot = out / "engine" / "llvm" / "sysroot"
    usr = out / "usr"
    bundled = (usr / "lib" / "libwebkit2gtk-4.1.so.0").is_file()
    if bundled:
        needed, runpath, _ = elf_info(out / "AgeOfDecomp")
        if "$ORIGIN/usr/lib" not in runpath:
            problems_head = f"AgeOfDecomp's RUNPATH is {runpath}, not $ORIGIN/usr/lib: bundle-window.sh sets it"
            sys.exit(problems_head)
    # the newest glibc asked for and by whom: [0] the game's side (aod-cli, the engine), [1] the window and usr/
    newest, by, problems, count = [(0,), (0,)], [[], []], [], [0, 0]
    for p in sorted(out.rglob("*")):
        if p.is_symlink():
            target = p.resolve()
            if not target.exists() or not target.is_relative_to(out.resolve()):
                problems.append(f"{p.relative_to(out)} links to {os.readlink(p)}, outside the folder or to nothing")
            continue
        if not p.is_file() or sysroot in p.parents:
            continue
        with p.open("rb") as f:
            if f.read(4) != b"\x7fELF":
                continue
        needed, runpath, need = elf_info(p)
        dirs = [Path(d.replace("$ORIGIN", str(p.parent)).replace("${ORIGIN}", str(p.parent))) for d in runpath]
        window = p.name == "AgeOfDecomp" or usr in p.parents
        side = 1 if window else 0
        count[side] += 1
        system = LINUX_SYSTEM_LIBS | (LINUX_WINDOW_LIBS if window and not bundled else set())
        for lib in needed:
            if "/" in lib:   # a path the loader opens as it is, $ORIGIN expanded
                found = Path(lib.replace("$ORIGIN", str(p.parent)).replace("${ORIGIN}", str(p.parent))).is_file()
            else:
                found = lib in system or any((d / lib).is_file() for d in dirs) or \
                    (window and any(fnmatch.fnmatch(lib, pat) for pat in LINUX_DESKTOP_LIBS))
            if not found:
                problems.append(f"{p.relative_to(out)} needs {lib}, neither on every PC nor in its RUNPATH")
        if need > newest[side]:
            newest[side], by[side] = need, []
        if need == newest[side]:
            by[side].append(p.relative_to(out).as_posix())
    floors = (LINUX_GLIBC, LINUX_WINDOW_GLIBC)
    for side in (0, 1):
        if newest[side] > floors[side]:
            problems.append(f"{', '.join(by[side][:6])} need glibc {'.'.join(map(str, newest[side]))}, above "
                            f"{'.'.join(map(str, floors[side]))}{' (the window and usr/)' if side else ''}")
    if problems:
        sys.exit("the Linux programs need more than the PCs they are for:\n" + "\n".join(problems[:30]))
    for side, what in ((0, "programs"), (1, "the window and usr/")):
        print(f"{what}: {count[side]} ELF files need glibc {'.'.join(map(str, newest[side]))} at most (floor "
              f"{'.'.join(map(str, floors[side]))}: {', '.join(by[side][:4])}"
              f"{' and others' if len(by[side]) > 4 else ''}) and no library a PC may lack")


def pack_tarball(folder: Path, tarball: Path, top: str) -> None:
    """`folder` as `top/` in a .tar.xz, owned by root like the AppImage, modes and symlinks kept. RecompLauncher's SDK
    guide asks for one portable Linux folder packed both ways: it unpacks the AppImage and plays from a plain folder
    (AppRun, APPIMAGE unset), and installs the tarball when an AppImage will not unpack."""
    def owner(ti: tarfile.TarInfo) -> tarfile.TarInfo:
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = "root"
        return ti
    if tarball.exists():
        tarball.unlink()
    with tarfile.open(tarball, "w:xz") as t:
        t.add(folder, arcname=top, filter=owner)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("manifest")
    sub.add_parser("docs")
    w = sub.add_parser("windows")
    w.add_argument("--zip", action="store_true")
    w.add_argument("--allow-dirty", action="store_true")
    li = sub.add_parser("linux")
    li.add_argument("--allow-dirty", action="store_true")
    li.add_argument("--appimage", action="store_true", help="also pack the AppImage (mksquashfs + pinned runtime) and a .tar.xz of the same folder")
    li.add_argument("--bin-dir", help="folder with the Linux launcher binaries (default src-tauri/target/release)")
    li.add_argument("--dest", help="output folder (default out/release; under WSL use the Linux file system)")
    c = sub.add_parser("check")
    c.add_argument("folder", type=Path)
    n = sub.add_parser("notes")
    n.add_argument("--out", help="write the notes to this file instead of standard output")
    a = ap.parse_args()
    if a.cmd == "manifest":
        cmd_manifest(a)
    elif a.cmd == "docs":
        cmd_docs(a)
    elif a.cmd == "windows":
        cmd_windows(a)
    elif a.cmd == "linux":
        cmd_linux(a)
    elif a.cmd == "notes":
        cmd_notes(a)
    else:
        if not a.folder.is_dir():
            sys.exit(f"{a.folder} is not a folder")
        bad = check(a.folder)
        print("\n".join(bad) or "clean")
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
