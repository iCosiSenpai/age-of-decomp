"""Run the real menu on a synthetic offscreen Vulkan image.

Usage: py -I tests/menu_preview_test.py [--cc clang++] [--deps DIR] [--out DIR]
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
# The Age of Decomp toolchain: AOD_TOOLCHAIN_DIR, else the repository's own
# (<project>/engine/source -> <project>/.cache/toolchain/windows). --cc and --deps pick any other.
TOOLCHAIN = Path(os.environ.get("AOD_TOOLCHAIN_DIR") or ROOT.parent.parent / ".cache" / "toolchain" / "windows")
DEFAULT_CC = TOOLCHAIN / "llvm/bin/clang++.exe"
DEFAULT_DEPS = TOOLCHAIN / "deps" if os.name == "nt" else Path("/usr")

# Rows of the Controls page above the first binding row with the preview's default devices (the keyboard and one
# Xbox pad): 2 devices, 5 player rows, the buttons the game shows, the menus' confirm button (with a gamepad), motion
# controls (greyed: an Xbox pad sends no gyro), rumble strength and curve, trigger rumble, dead zone, camera speed,
# mouse, and the bindings' player row (the Button layout row is gone since 0.2.0).
CONTROLS_TO_BINDS = 17
ROW_HOVER = (700, 280)
CONTINUE = (1660, 968)
FULLSCREEN_SEGMENT = (1635, 223)
RAIL_SOUND = (250, 334)
SLIDER_START = (1370, 283)
SLIDER_END = (1580, 283)
SEGMENT_HOVER = (1635, 223)


def build(cc, deps, out):
    windows = os.name == "nt"
    sources = [
        "tests/menu_preview.cpp", "tests/menu_preview_stubs.cpp",
        "runtime/ui/menu.cpp", "runtime/ui/option_rows.cpp", "runtime/ui/binds_page.cpp",
        "runtime/ui_text.c", "runtime/cfg.c", "runtime/input_map.c",
        "runtime/platform/common.c", "runtime/platform/win32.c" if windows else "runtime/platform/linux.c",
        *("runtime/third_party/imgui/" + f + ".cpp" for f in
          ("imgui", "imgui_draw", "imgui_tables", "imgui_widgets", "backends/imgui_impl_vulkan")),
    ]
    common = ["-O2", "-g", "-Wall", "-fno-strict-aliasing", "-march=x86-64-v3",
              *(["-D_WIN32_WINNT=0x0A00"] if windows else []), "-I", str(ROOT / "runtime"),
              "-I", str(ROOT / "runtime/third_party/imgui"),
              "-I", str(deps / "include"), "-I", str(deps / "include/vma")]
    objdir = out / "objects"
    objdir.mkdir(parents=True, exist_ok=True)
    objects = []
    log = []
    for i, source in enumerate(sources):
        obj = objdir / f"{i}.o"
        command = [str(cc), *common, *(["-std=c++20"] if source.endswith(".cpp") else ["-x", "c", "-std=gnu11"]),
                   "-c", str(ROOT / source), "-o", str(obj)]
        result = subprocess.run(command, capture_output=True, text=True)
        log.append("$ " + subprocess.list2cmdline(command) + "\n" + result.stdout + result.stderr)
        if result.returncode:
            (out / "build.log").write_text("\n".join(log), encoding="utf-8")
            print(result.stderr, file=sys.stderr)
            raise RuntimeError(f"compile failed: {source}")
        objects.append(str(obj))
    exe = out / ("menu-preview.exe" if windows else "menu-preview")
    libs = (["-lvulkan-1", "-lpsapi", "-lbcrypt", "-luser32", "-lgdi32",
             "-lwinmm", "-lpdh", "-lrstrtmgr", "-lshell32", "-lole32",
             "-l:libc++.a", "-l:libc++abi.a", "-l:libunwind.a", "-l:libwinpthread.a"]
            if windows else ["-lvulkan", "-lSDL3", "-ldl", "-lpthread", "-lm"])
    command = [str(cc), *objects, "-o", str(exe), "-L", str(deps / "lib"), *libs]
    result = subprocess.run(command, capture_output=True, text=True)
    log.append("$ " + subprocess.list2cmdline(command) + "\n" + result.stdout + result.stderr)
    (out / "build.log").write_text("\n".join(log), encoding="utf-8")
    if result.returncode:
        print(result.stderr, file=sys.stderr)
        raise RuntimeError("link failed")
    return exe


def scenarios():
    yield "text", "text-check\n"
    yield "glyphs", "open\nframes 2\nglyph-check\n"
    yield "keyboard", """
open
key DownArrow tap
key RightArrow tap
expect WINDOW_SIZE=1366x768
shot keyboard-focus
expect-color 3fc6ff 8 100
expect-color e7b75a 8 100
key E tap
shot keyboard-tab-game
key Q tap
key RightArrow tap
expect FULLSCREEN=1
key Escape tap
expect-open 0
frames 2
expect-ini WINDOW_SIZE=1366x768
expect-ini FULLSCREEN=1
"""
    yield "gamepad", """
open
padtap DOWN
padtap UP
padtap A
expect FULLSCREEN=1
shot gamepad-focus
expect-color 3fc6ff 8 100
padtap R
shot gamepad-tab-game
stick 0 -1
frames 2
shot gamepad-stick-down
stick 0 0
padtap B
expect-open 0
"""
    yield "mouse-controls", f"""
open
click {FULLSCREEN_SEGMENT[0]} {FULLSCREEN_SEGMENT[1]}
expect FULLSCREEN=1
click {RAIL_SOUND[0]} {RAIL_SOUND[1]}
shot mouse-rail-sound
drag {SLIDER_START[0]} {SLIDER_START[1]} {SLIDER_END[0]} {SLIDER_END[1]}
expect VOLUME=285
shot mouse-slider
wheel -3
shot mouse-wheel
"""
    yield "mouse", f"""
open
mouse {ROW_HOVER[0]} {ROW_HOVER[1]}
shot mouse-hover
click {CONTINUE[0]} {CONTINUE[1]}
expect-open 0
"""
    yield "remap", """
open
key E tap
key E tap
key E tap
""" + "key DownArrow tap\n" * CONTROLS_TO_BINDS + """key Enter tap
key K tap
sleep 500
expect BIND_MENU=key:k, pad:default
expect-ini BIND_MENU=key:k, pad:default
"""
    yield "quit", "open\n" + "key DownArrow tap\n" * 30 + """
key Enter tap
expect-quit 1
"""
    yield "resize-and-cycle", """
open
size 1280x800
lang ru
shot resized-ru
close
key F10 tap
expect PERF_OVERLAY=fps
key F10 tap
expect PERF_OVERLAY=full
"""
    yield "remap-pad", """
open
key E tap
key E tap
key E tap
""" + "key DownArrow tap\n" * CONTROLS_TO_BINDS + """
key RightArrow tap
key RightArrow tap
key Enter tap
padtap A
sleep 500
key Enter tap
padtap X
sleep 500
expect BIND_MENU=key:default, pad:north
expect-ini BIND_MENU=key:default, pad:north
expect BIND_A=key:default, pad:east
"""


def restart_scenarios():
    """The Restart button: shown while a setting read at start differs from its value at start, gone when it is back,
    and only when the launcher restarts the game (AOD_RESTART_EXIT); pressing it ends with the restart."""
    yield "restart-button", """
open
frames 2
expect-status 0
set OUTPUT_RES=2560x1440
frames 2
expect-status 2
shot restart-shown
set OUTPUT_RES=auto
frames 2
expect-status 0
shot restart-gone
set AUDIO_LATENCY=high
frames 2
expect-status 2
""" + "key DownArrow tap\n" * 30 + """
key LeftArrow tap
key Enter tap
expect-restart 1
expect-ini AUDIO_LATENCY=high
""", {"AOD_RESTART_EXIT": "75"}, 1920, 1080, "en"
    yield "restart-unavailable", """
open
frames 2
set OUTPUT_RES=2560x1440
frames 2
expect-status 2
shot restart-unavailable
""" + "key DownArrow tap\n" * 30 + """
key Enter tap
expect-restart 0
expect-quit 1
""", {"AOD_RESTART_EXIT": ""}, 1920, 1080, "en"
    # The frame rate is a live setting, but 90 and 120 need a game started with them (frame_rate.c; the stubs are a game
    # started at 60): picking one asks for a restart, and going back to 60 takes that away.
    for lang in ("en", "it", "ru"):
        yield "restart-frame-rate-" + lang, f"""
open
key E tap
frames 2
expect-status 0
key RightArrow tap
expect FPS_LIMIT=90
frames 2
expect-status 2
key RightArrow tap
expect FPS_LIMIT=120
frames 2
expect-status 2
shot restart-frame-rate-{lang}
sleep 500
expect-ini FPS_LIMIT=120
key LeftArrow tap
key LeftArrow tap
expect FPS_LIMIT=60
sleep 500
expect-status 1
expect-ini FPS_LIMIT=60
""", {"AOD_RESTART_EXIT": "75"}, 1280, 720, lang
    # GitHub #152: the "restart" mark of a setting read at start is amber (ffb547) only while the setting has another
    # value than the one the running game started with. Fourth row down: the graphics card, whose description strip says
    # when it applies; then the frame rate, a live setting that needs a restart only for 90 and 120.
    yield "restart-mark", """
open
key DownArrow tap
key DownArrow tap
key DownArrow tap
shot restart-mark-nothing
expect-no-color ffb547 6 0
set OUTPUT_RES=2560x1440
frames 2
shot restart-mark-another-row
expect-color ffb547 6 100
set OUTPUT_RES=auto
key RightArrow tap
expect GPU_NAME=NVIDIA GeForce RTX 5070 Ti
shot restart-mark-this-row
expect-color ffb547 6 100
key LeftArrow tap
expect GPU_NAME=
frames 2
shot restart-mark-back
expect-no-color ffb547 6 0
key E tap
shot restart-mark-rate-60
expect-no-color ffb547 6 0
key RightArrow tap
expect FPS_LIMIT=90
frames 2
shot restart-mark-rate-90
expect-color ffb547 6 100
""", {"AOD_RESTART_EXIT": ""}, 1920, 1080, "en"
    # The narrowest bar: the longest words (Russian) at 720p, with the Restart button beside Quit and Continue.
    for lang in ("ru", "it"):
        yield "restart-" + lang + "-720p", """
open
frames 2
set OUTPUT_RES=2560x1440
frames 2
expect-status 2
shot restart-""" + lang + """-720p
""", {"AOD_RESTART_EXIT": "75"}, 1280, 720, lang
    # The same at 200 %, where the key hints have no room: the status line keeps its own (the menu says when it is cut).
    for lang in ("en", "it", "ru", "zh-Hans"):
        yield "restart-" + lang + "-720p-dpi192", """
open
set OUTPUT_RES=2560x1440
frames 2
expect-status 2
shot restart-""" + lang + """-720p-dpi192
expect-color ffb547 8 60
""", {"AOD_RESTART_EXIT": "75"}, 1280, 720, lang, 192


def fitting():
    """Every description has room in the strip under its page (it is as high as the page's longest needs), and no page
    of a window at 100 % needs more than the usual three lines: shorten a text rather than taking rows away. With pads,
    FSR, HDR, and frame generation there are the most rows."""
    env = {"AOD_PREVIEW_PADS": "ps5,xbox", "MENU_PREVIEW_FG": "4", "AOD_RESTART_EXIT": "75"}
    for lang in ("en", "it", "ru", "zh-Hans"):
        for w, h, dpi, lines in ((1280, 720, 96, 3), (1280, 800, 96, 3), (1920, 1080, 96, 3), (3840, 2160, 96, 3),
                                 (1920, 1080, 192, 100), (1280, 720, 144, 100), (1280, 720, 192, 100),
                                 (1024, 768, 96, 100)):
            page = f"frames 2\nexpect-strip {lines}\n"
            yield (f"fits-{lang}-{w}x{h}-dpi{dpi}",
                   "set TEMPORAL=fsr\nset HDR=1\nopen\n" + page + ("key E tap\n" + page) * 5, w, h, dpi, lang, env)
        # HDR rows greyed: a two-line reason beside the description
        yield (f"fits-{lang}-no-hdr", "open\nframes 2\nexpect-strip 3\n", 1280, 720, 96, lang,
               {"MENU_PREVIEW_NO_HDR": "1"})


def shots():
    # 1280x720 at 200 % (DPI 192): a small window on a high-DPI laptop screen, where the menu's scale used to exceed
    # the window and the side bar's tabs ran under the version line (the layout check in run()).
    sizes = [(1280, 720, 96), (1280, 800, 96), (1920, 1080, 96),
             (2560, 1440, 96), (3440, 1440, 96), (3840, 2160, 96), (1280, 720, 144), (1280, 720, 192)]
    for lang in ("en", "ru", "it", "zh-Hans"):
        for w, h, dpi in sizes:
            suffix = f"-dpi{dpi}" if dpi != 96 else ""
            commands = ["open", "frames 3"]
            for tab in range(6):
                commands.append(f"shot {lang}-{w}x{h}{suffix}-tab{tab}")
                if tab != 5:
                    commands.append("key E tap")
            yield f"shots-{lang}-{w}x{h}{suffix}", "\n".join(commands), w, h, dpi, lang
    yield "overlay", """
set PERF_OVERLAY=full
sleep 100
shot overlay-full
set PERF_OVERLAY=fps
sleep 650
shot overlay-fps
""", 1920, 1080, 96, "en"


ONLY = set()   # --only: the scenarios to run (all when empty)


def run(exe, out, name, script, w=1920, h=1080, dpi=96, lang="en", hook=False, extra_env=None, block_ini=False,
        log_has=(), log_lacks=()):
    if ONLY and name not in ONLY:
        return True
    scratch = Path(tempfile.mkdtemp(prefix=name + "-", dir=out / "runs"))
    local_exe = scratch / exe.name
    shutil.copy2(exe, local_exe)
    script_path = scratch / "scenario.txt"
    script_path.write_text(script, encoding="utf-8")
    command = [str(local_exe), "--size", f"{w}x{h}", "--dpi", str(dpi),
               "--lang", lang, "--script", str(script_path), "--out", str(out)]
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    if block_ini:
        (scratch / "hwaoi.ini").mkdir()
    if hook:
        hook_dir = scratch / "hook"
        hook_dir.mkdir()
        env["TOTK_MENU_TEST"] = "5:10"
        env["TOTK_MENU_TEST_DIR"] = str(hook_dir)
    try:
        # the preview logs UTF-8 (the menu's Russian or Chinese texts): not the console's code page
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                                env=env)
        log = "$ " + subprocess.list2cmdline(command) + "\n" + result.stdout + result.stderr
        (scratch / "run.log").write_text(log, encoding="utf-8")
        if result.returncode:
            print(f"FAIL {name}: exit {result.returncode}; {scratch / 'run.log'}", flush=True)
            print(result.stderr, file=sys.stderr)
            return False
        if hook and len(list(hook_dir.glob("menu-test-*.png"))) != 6:
            print(f"FAIL {name}: expected six hook PNGs in {hook_dir}", flush=True)
            return False
        for text in log_has:
            if text not in result.stderr:
                print(f"FAIL {name}: the log lacks {text!r}; {scratch / 'run.log'}", flush=True)
                return False
        for text in log_lacks:
            if text in result.stderr:
                print(f"FAIL {name}: the log has {text!r}; {scratch / 'run.log'}", flush=True)
                return False
        for text in ("side bar's tabs run under the version line", "menu: a description is cut",
                     "menu: the status line is cut", "menu: the side bar's tab hints overlap each other"):
            # the menu's own layout checks
            if text in result.stderr:
                print(f"FAIL {name}: {text}; {scratch / 'run.log'}", flush=True)
                return False
    except subprocess.TimeoutExpired as e:
        (scratch / "run.log").write_text(str(e), encoding="utf-8")
        print(f"FAIL {name}: timeout; {scratch / 'run.log'}", flush=True)
        return False
    finally:
        # the scenario's copy of the program (9 MB) goes; its log, ini and pictures stay (a full suite left about 0.9 GB
        # of copies per run: the 2026-12-03 audit's runs filled the disk)
        local_exe.unlink(missing_ok=True)
    print(f"PASS {name}", flush=True)
    return True


def states():
    controls = "open\n" + "key E tap\n" * 3 + "key DownArrow tap\n" * CONTROLS_TO_BINDS
    for lang, w, h in (("en", 1920, 1080), ("it", 1280, 720)):
        suffix = f"{lang}-{w}x{h}"
        yield (f"state-bindings-{suffix}",
               controls + f"""
expect-capture 0
shot state-bindings-{suffix}
key Enter tap
expect-capture 1
expect-popup 1
shot state-capture-{suffix}
key Escape tap
sleep 500
expect-capture 0
""", w, h, 96, lang, None, False)
    advanced = "open\nkey Q tap\n"
    yield ("state-advanced-buttons",
           advanced + "key DownArrow tap\n" * 35 + """
expect-open 1
shot state-advanced-buttons
key Enter tap
expect-popup 1
shot state-reset-confirm
key Escape tap
expect-popup 0
expect-open 1
""", 1920, 1080, 96, "en", None, False)
    yield ("state-env-fixed", """
open
expect-env FULLSCREEN=1
expect-env-name FULLSCREEN=HWAOI_FULLSCREEN
key LeftArrow tap
expect FULLSCREEN=1
shot state-env-fixed
""", 1920, 1080, 96, "en", {"HWAOI_FULLSCREEN": "1"}, False)
    yield ("state-env-controls", """
open
key DownArrow tap
expect-env WINDOW_SIZE=1366x768
key LeftArrow tap
expect WINDOW_SIZE=1366x768
key DownArrow tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
expect-env SHARPNESS=50
key RightArrow tap
expect SHARPNESS=50
shot state-env-controls
key E tap
key E tap
key E tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
key DownArrow tap
expect-env MOTION=1
key LeftArrow tap
expect MOTION=1
shot state-env-toggle
""", 1920, 1080, 96, "en", {
               "HWAOI_WINDOW_SIZE": "1366x768", "HWAOI_SHARPNESS": "50", "HWAOI_MOTION": "1",
               "AOD_PREVIEW_PADS": "pro2"
           }, False)
    yield ("state-saved", """
open
key RightArrow tap
expect FULLSCREEN=1
sleep 500
expect-status 1
expect-ini FULLSCREEN=1
shot state-saved
""", 1920, 1080, 96, "en", None, False)
    yield ("state-restart", """
open
key DownArrow tap
key DownArrow tap
key DownArrow tap
key RightArrow tap
expect GPU_NAME=NVIDIA GeForce RTX 5070 Ti
expect-status 2
shot state-restart
""", 1920, 1080, 96, "en", None, False)
    # The saved card cannot run the game: the row shows it, with the card in use, and offers only those that can.
    yield ("state-gpu-unusable", """
set GPU_NAME=Intel(R) UHD Graphics
set GPU_INDEX=1
open
key DownArrow tap
key DownArrow tap
key DownArrow tap
shot state-gpu-unusable
key RightArrow tap
expect GPU_NAME=
expect-status 2
key RightArrow tap
expect GPU_NAME=NVIDIA GeForce RTX 5070 Ti
key RightArrow tap
expect GPU_NAME=NVIDIA GeForce RTX 5070 Ti
sleep 500
expect-ini GPU_NAME=NVIDIA GeForce RTX 5070 Ti
""", 1920, 1080, 96, "it", None, False)
    yield ("state-restart-dpi144", advanced + """
key RightArrow tap
expect ASYNC_PREEMPT=2
expect-status 2
shot state-restart-dpi144
""", 1280, 720, 144, "en", None, False)
    for lang in ("ru", "it"):
        yield (f"state-restart-{lang}-dpi144", advanced + f"""
key RightArrow tap
expect ASYNC_PREEMPT=2
expect-status 2
shot state-restart-{lang}-dpi144
""", 1280, 720, 144, lang, None, False)
    yield ("state-save-failed", """
open
key RightArrow tap
expect FULLSCREEN=1
sleep 500
expect-status 3
shot state-save-failed
expect-color ff5a4f 8 20
""", 1920, 1080, 96, "en", None, True)
    # Frame generation: asked for at 6x on a card that reaches 4x. The row says what is in use; its list is Off, 2x to
    # 4x and the 6x that is set (5x, which the card cannot do, is not offered); another value needs a restart; the
    # overlay shows the frames shown and the ones drawn. Nine rows down since 0.4.0's HUD position row (eight before).
    for lang in ("en", "it"):
        yield (f"state-frame-gen-{lang}", """
set FRAME_GEN=6
open
""" + "key DownArrow tap\n" * 9 + f"""
expect FRAME_GEN=6
shot state-frame-gen-{lang}
key LeftArrow tap
expect FRAME_GEN=4
key LeftArrow tap
expect FRAME_GEN=3
expect-status 2
close
set PERF_OVERLAY=fps
sleep 650
shot state-frame-gen-overlay-{lang}
""", 1920, 1080, 96, lang, {"MENU_PREVIEW_FG": "6"}, False)
    # An upscaler asked for at start that does not run: its row and frame generation's say "in use: Off". With the console's
    # own 3D path the quality row takes no change and says why.
    for lang, mode in (("en", "fsr"), ("it", "dlss"), ("ru", "fsr"), ("zh-Hans", "dlss")):
        yield (f"state-upscaler-off-{lang}", f"""
set TEMPORAL={mode}
set FRAME_GEN=4
set RENDER_SCALE=game
open
""" + "key DownArrow tap\n" * 8 + f"""
key RightArrow tap
expect TEMPORAL={mode}
expect {mode.upper()}_QUALITY=native
shot state-upscaler-off-{lang}
""", 1920, 1080, 96, lang, {"MENU_PREVIEW_UPSCALER_OFF": "1", "MENU_PREVIEW_FG": "4"}, False)
    # Greyed rows: Window size in fullscreen ("in use" the screen's size, 2560x1440 in the stubs), and the HDR rows on a
    # screen without HDR (MENU_PREVIEW_NO_HDR=1). A greyed row takes the cursor (its note shows) but no change. The HDR
    # case goes down past the page's last row to the action bar, then up once onto that row.
    for lang in ("en", "it"):
        yield (f"state-greyed-window-{lang}", f"""
set FULLSCREEN=1
set WINDOW_SIZE=1920x1080
open
key DownArrow tap
key RightArrow tap
expect WINDOW_SIZE=1920x1080
shot state-greyed-window-{lang}
""", 1920, 1080, 96, lang, None, False)
        yield (f"state-greyed-hdr-{lang}", """
set HDR=1
set HDR_UI_NITS=200
open
""" + "key DownArrow tap\n" * 40 + f"""
key UpArrow tap
key RightArrow tap
expect HDR_UI_NITS=200
shot state-greyed-hdr-{lang}
""", 1920, 1080, 96, lang, {"MENU_PREVIEW_NO_HDR": "1"}, False)
    yield ("state-segment-hover", f"""
open
mouse {SEGMENT_HOVER[0]} {SEGMENT_HOVER[1]}
expect FULLSCREEN=0
shot state-segment-hover
""", 1920, 1080, 96, "en", None, False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default=str(DEFAULT_CC) if DEFAULT_CC.is_file() else shutil.which("clang++"))
    parser.add_argument("--deps", type=Path, default=DEFAULT_DEPS)
    parser.add_argument("--out", type=Path, default=ROOT / "build/tests/menu-preview")
    parser.add_argument("--shots-only", action="store_true")
    parser.add_argument("--only", action="append", default=[], metavar="NAME",
                        help="run only the scenario of this name (may be given more than once)")
    args = parser.parse_args()
    ONLY.update(args.only)
    if not args.cc:
        parser.error("pass --cc with clang++")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "runs").mkdir(exist_ok=True)
    try:
        exe = build(args.cc, args.deps.resolve(), out)
    except RuntimeError as e:
        print(f"FAIL build: {e}; see {out / 'build.log'}", file=sys.stderr)
        return 1
    results = [run(exe, out, name, script, w, h, dpi, lang)
               for name, script, w, h, dpi, lang in shots()]
    for family, value in (("xbox", "3"), ("ps4", "5"), ("ps5", "6")):
        results.append(run(exe, out, "glyphs-" + family, "open\npadtap DOWN\nshot " + family + "-buttons\n",
                           extra_env={"AOD_PREVIEW_PAD_TYPE": value}))
    # A pad SDL knows by no maker (type 1, "standard"): its shoulder buttons are named by their place, in words as long as
    # "Dorsale sinistro", and the side bar's tab hints must still leave its title free (MENU-RAIL-LR, 2026-12-25).
    for lang in ("en", "it", "ru", "zh-Hans"):
        for w, h, dpi in ((1280, 720, 96), (1920, 1080, 96), (3840, 2160, 96), (1280, 720, 192)):
            name = f"rail-generic-{lang}-{w}x{h}-dpi{dpi}"
            results.append(run(exe, out, name, f"open\npadtap DOWN\nframes 2\nshot {name}\n", w, h, dpi, lang,
                               extra_env={"AOD_PREVIEW_PAD_TYPE": "1"},
                               log_lacks=("menu: the side bar's title left out",)))
    # The tab buttons bound to the D-pad of a DualSense: Russian names them in words wider than the rail, the title
    # gives way and the two hints are drawn smaller, never over each other.
    for w, h, dpi in ((1280, 720, 96), (1920, 1080, 96)):
        name = f"rail-dpad-ru-{w}x{h}"
        results.append(run(exe, out, name, f"open\npadtap DOWN\nframes 2\nshot {name}\n", w, h, dpi, "ru",
                           extra_env={"AOD_PREVIEW_PAD_TYPE": "6", "HWAOI_BIND_L": "key:default, pad:dpad_left",
                                      "HWAOI_BIND_R": "key:default, pad:dpad_right"},
                           log_has=("menu: the side bar's title left out",)))
    if not args.shots_only:
        results.extend(run(exe, out, name, script) for name, script in scenarios())
        results.extend(run(exe, out, name, script, w, h, dpi, lang, extra_env=env)
                       for name, script, w, h, dpi, lang, env in fitting())
        results.append(run(exe, out, "menu-test-hook", "frames 80\nexpect-open 0\n", hook=True))
        # A set-up fails as when video memory is short (GitHub #71): the menu closes at once (the game keeps its input),
        # the window's title says it could not open, and it stays closed (round 6: it used to open by itself about 2 s
        # later, over play). The player's next press tries again and draws it; the title is the game's name again (the
        # shot is the menu's first frame after the recovery).
        results.append(run(exe, out, "menu-setup-retry", """
open
frames 2
expect-open 0
sleep 2300
expect-open 0
open
expect-open 1
shot menu-setup-recovered
""", extra_env={"TOTK_MENU_SETUP_FAIL": "1"}, log_has=("window note: Menu could not open (graphics memory may be full)", "window note: (none)")))
        # Three frames in a row cannot be drawn (the back end's buffers, video memory short): the menu closes, gives the
        # game its input back and stays closed; the next press opens it and it draws.
        results.append(run(exe, out, "menu-draw-retry", """
open
frames 6
expect-open 0
sleep 2300
expect-open 0
open
expect-open 1
shot menu-draw-recovered
""", extra_env={"TOTK_MENU_DRAW_FAIL": "3"}, log_has=("window note: Menu could not open (graphics memory may be full)",)))
        # Round 7: the menu sets itself up once the game shows pictures (its 120th frame), buffers included, so a later
        # opening needs no new memory; it then opens and draws.
        results.append(run(exe, out, "menu-ready-early", """
frames 140
expect-open 0
open
expect-open 1
""", log_has=("menu: set up when the game started", "its frames' buffers reserved")))
        # Round 8: the same with the frame rate overlay on (round 7 set itself up only with the overlay off).
        results.append(run(exe, out, "menu-ready-early-overlay", """
set PERF_OVERLAY=fps
frames 140
open
expect-open 1
""", log_has=("menu: set up when the game started", "its frames' buffers reserved")))
        # Round 9: a new window size during play makes no new atlas (91 ms on the present thread, a stutter in round 8);
        # the menu's next opening makes it.
        results.append(run(exe, out, "menu-no-font-rebuild-in-play", """
frames 140
size 2560x1440
frames 90
expect-open 0
""", log_has=("menu: set up when the game started",), log_lacks=("font atlas at 33.3",)))
        # Round 10: the same with the frame rate overlay on (round 9's overlay frames still made the atlas during play,
        # and with video memory full tried again every 30 s).
        results.append(run(exe, out, "overlay-no-font-rebuild-in-play", """
set PERF_OVERLAY=fps
frames 140
size 2560x1440
frames 90
expect-open 0
""", log_has=("menu: set up when the game started",), log_lacks=("font atlas at 33.3",)))
        results.append(run(exe, out, "menu-fonts-at-opening-after-resize", """
frames 140
size 2560x1440
frames 5
open
expect-open 1
""", log_has=("menu: font atlas at 33.3 px",)))
        # Round 9: at a new window size with video memory full, the new atlas cannot be uploaded: the menu opens all the
        # same with the letters it has (drawn at the new size), and says so in the log.
        results.append(run(exe, out, "menu-opens-with-kept-letters", """
frames 140
size 2560x1440
frames 5
open
expect-open 1
shot menu-kept-letters
""", extra_env={"TOTK_MENU_FONT_FAIL": "1"},
            log_has=("could not be uploaded (video memory short?); the letters already made are kept",)))
        # A-135 (Codex's review of PR #75): the first atlas cannot be uploaded when the game starts, so there are no
        # letters at all; an opening within 30 s skipped the atlas (fonts_due waited for the replacement's 30 s) and
        # laid the menu out with no font: a crash (exit 71 in the game). Now a menu with no atlas tries one at every
        # set-up (2 s apart for the overlay, at once for a press).
        results.append(run(exe, out, "menu-first-atlas-fails", """
frames 140
open
expect-open 1
""", extra_env={"TOTK_MENU_FIRST_FONT_FAIL": "1"},
            log_has=("could not set itself up when the game started", "menu: font atlas at 25.0 px, merged")))
        # A-135, the frame rate overlay's side: its first set-up and the start's both fail to upload the atlas; the
        # overlay's next try, 2 s later, drew with no font before (a crash) and makes the atlas now.
        results.append(run(exe, out, "overlay-first-atlas-fails", """
set PERF_OVERLAY=fps
frames 160
sleep 2100
frames 30
sleep 700
frames 30
expect-open 0
""", extra_env={"TOTK_MENU_FIRST_FONT_FAIL": "2"},
            log_has=("could not set itself up when the game started", "menu: font atlas at 25.0 px, merged")))
        # Round 8: the menu could not open after its early set-up: a notice is drawn in the picture with what the set-up
        # made (the title is not seen in borderless fullscreen), and the next press opens the menu. Round 9: two lines.
        results.append(run(exe, out, "menu-notice-in-picture", """
frames 140
open
frames 3
expect-open 0
shot menu-notice
open
expect-open 1
""", extra_env={"TOTK_MENU_SETUP_FAIL": "1"},
            log_has=("menu: notice in the picture: Menu could not open: video memory may be full. / ",)))
        # Round 9: the same after a new window size (its atlas is of the old size): the notice still shows.
        results.append(run(exe, out, "menu-notice-after-resize", """
frames 140
size 2560x1440
frames 5
open
frames 3
expect-open 0
shot menu-notice-resized
""", extra_env={"TOTK_MENU_SETUP_FAIL": "1"},
            log_has=("menu: notice in the picture: Menu could not open",)))
        # Round 9: a menu that was on screen and then could not draw three frames: the notice says it closed.
        results.append(run(exe, out, "menu-notice-after-undrawn", """
open
frames 3
fail-draws 3
frames 8
expect-open 0
""", log_has=("menu: notice in the picture: Menu closed: video memory may be full.",)))
        # Round 9: the notice's own frame cannot be drawn either: it goes at once, the log says so, and those failures are
        # not taken for the frame rate overlay's (which is off).
        results.append(run(exe, out, "menu-notice-fails-too", """
open
frames 3
fail-draws 6
frames 12
expect-open 0
""", log_has=("its notice could not be drawn either",), log_lacks=("frame rate overlay",)))
        # A notice another part of the runtime asks for (menu_notice): before the first picture, without the menu, until
        # its time is up or the player opens the menu.
        results.append(run(exe, out, "menu-notice-asked", """
notice 2
frames 20
expect-open 0
shot menu-notice-asked
sleep 2200
frames 3
shot menu-notice-asked-gone
notice 60
frames 3
open
expect-open 1
""", log_has=("menu: notice in the picture: ",), log_lacks=("could not be drawn",)))
        # Round 9: the window title's note goes when its time is up (30 s in play; 1.5 s here), not at the end of the run.
        results.append(run(exe, out, "menu-title-note-expires", """
open
frames 2
expect-open 0
sleep 2000
frames 3
expect-open 0
""", extra_env={"TOTK_MENU_SETUP_FAIL": "1", "TOTK_MENU_NOTE_MS": "1500"},
            log_has=("window note: Menu could not open", "window note: (none)")))
        # Round 9: the notice's shipped text at 1280x720 at 200 % in English, Russian and Italian, and next to the full
        # frame rate overlay (it keeps left of it).
        for lang in ("en", "ru", "it"):
            results.append(run(exe, out, f"menu-notice-{lang}-1280x720-dpi192", f"""
frames 140
open
frames 3
expect-open 0
shot notice-{lang}-1280x720-dpi192
""", 1280, 720, 192, lang, extra_env={"TOTK_MENU_SETUP_FAIL": "1"}))
        results.append(run(exe, out, "menu-notice-overlay-full", """
frames 140
open
frames 1
expect-open 0
set PERF_OVERLAY=full
frames 40
shot notice-overlay-full
""", 1280, 720, 192, "en", extra_env={"TOTK_MENU_SETUP_FAIL": "1"}))
        # A menu that was on screen on its fourth tab and then cannot draw (the frame rate overlay on): it closes, the title
        # says it closed, and the next opening starts on the first tab even though the overlay's frames ran meanwhile.
        results.append(run(exe, out, "menu-first-tab-after-failure", """
set PERF_OVERLAY=fps
open
key E tap
key E tap
key E tap
expect-tab 3
fail-draws 3
frames 6
expect-open 0
sleep 2300
open
expect-open 1
expect-tab 0
""", log_has=("window note: Menu closed (graphics memory may be full)",)))
        # The player's press right after a failed set-up (well inside the 2 s the overlay waits) tries again at once.
        # Before round 6 the press only kept a re-open due, and nothing showed for 2 s.
        results.append(run(exe, out, "menu-press-retries-at-once", """
open
frames 2
expect-open 0
open
expect-open 1
""", extra_env={"TOTK_MENU_SETUP_FAIL": "1"}))
        # The frame rate overlay alone (its first text after about half a second) cannot be drawn for three frames: it
        # is tried again in 2 s, the log does not say that a menu was closed (none was open), and the window's title
        # gets no note (the menu was not asked for).
        results.append(run(exe, out, "overlay-draw-retry", """
set PERF_OVERLAY=fps
sleep 1500
expect-open 0
""", extra_env={"TOTK_MENU_DRAW_FAIL": "3"}, log_has=("frame rate overlay in a row could not be drawn",),
            log_lacks=("closed", "window note")))
        results.extend(run(exe, out, name, script, w, h, *(dpi or [96]), lang, extra_env=env)
                       for name, script, env, w, h, lang, *dpi in restart_scenarios())
        results.extend(run(exe, out, name, script, w, h, dpi, lang, extra_env=env, block_ini=blocked)
                       for name, script, w, h, dpi, lang, env, blocked in states())
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
