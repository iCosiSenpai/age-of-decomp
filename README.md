<p align="center">
  <img src="apps/launcher/src/assets/icon-256.png" alt="Age of Decomp icon" width="160">
</p>

<h1 align="center">Age of Decomp</h1>

<div align="center">
<table>
  <tr>
    <td rowspan="2"><a href="https://recompstore.com/dev/icosisenpai"><img alt="Verified developer on RecompStore" src="https://recompstore.com/assets/press/verified-dark.svg"></a></td>
    <td><a href="https://decompbuddy.com/games/hyrule-warriors-age-of-imprisonment-age-of-decomp-nintendo-switch-2"><img alt="Listed on Decomp Buddy" src="https://decompbuddy.com/badge.svg"></a></td>
  </tr>
  <tr>
    <td><a href="https://decompbuddy.com/games/hyrule-warriors-age-of-imprisonment-age-of-decomp-nintendo-switch-2?install"><img alt="Install With Decomp Buddy" src="https://decompbuddy.com/install-button.svg"></a></td>
  </tr>
</table>
</div>

<p align="center">
  <b>Hyrule Warriors: Age of Imprisonment</b>, recompiled into a native Windows and Linux game from <b>your own</b> copy.<br>
  Easy step-by-step setup · complete graphics settings · native Xbox, PlayStation, Switch and Switch 2 controllers ·
  <a href="https://recomplauncher.com/game/age-of-decomp">RecompLauncher</a> ready
</p>

<p align="center">
  <a href="https://discord.gg/4jWhecrNgd"><img alt="Senpai's Clubroom on Discord: members online" src="https://img.shields.io/discord/1574403737995452552?style=for-the-badge&logo=discord&logoColor=white&label=Discord&labelColor=5865F2&color=0f1115"></a><br>
  <a href="https://discord.gg/4jWhecrNgd"><b>Join Senpai's Clubroom on Discord</b></a>: help, news and chat about every iCosiSenpai project.
</p>

<p align="center">
  <img alt="Windows and Linux" src="https://img.shields.io/badge/windows%20%7C%20linux-x86--64-efe6d2?style=for-the-badge&labelColor=0f1115">
  <a href="LICENSE"><img alt="GPL-3.0-or-later" src="https://img.shields.io/badge/license-GPL--3.0--or--later-4fd18b?style=for-the-badge&labelColor=0f1115"></a>
  <img alt="Vulkan" src="https://img.shields.io/badge/Vulkan-1.3-3fc6ff?style=for-the-badge&labelColor=0f1115">
  <img alt="English, Italian, Russian and Simplified Chinese" src="https://img.shields.io/badge/UI-English%20%7C%20Italiano%20%7C%20%D0%A0%D1%83%D1%81%D1%81%D0%BA%D0%B8%D0%B9%20%7C%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-e7b75a?style=for-the-badge&labelColor=0f1115">
</p>

<h1 align="center">🧪 Testers wanted: handheld PCs and Linux</h1>

<p align="center">
  Do you play on a <b>Steam Deck, ROG Ally, Legion Go, MSI Claw</b> or another handheld, or on a <b>Linux</b> PC?<br>
  I am looking for you. Build the game, play for a while, then
  <a href="https://github.com/iCosiSenpai/age-of-decomp/issues/new/choose"><b>open an issue</b></a> with your device,
  what worked, what did not, and the newest <code>game-*.log</code>.<br>
  Windows handhelds use the Windows release; Linux, SteamOS and Bazzite use the Linux AppImage, best through
  RecompLauncher on a Steam Deck.
</p>

> [!NOTE]
> **What I cannot test myself.** I have no Linux PC, no SteamOS device, no AMD Radeon graphics card and no
> PlayStation controller, so I cannot see whether Age of Decomp really works with them. For those I count on your
> tests and your logs to find and fix problems: please report what you see, with the newest `game-*.log`.

> [!IMPORTANT]
> **Bring your own game.** Age of Decomp contains nothing from Nintendo or Koei Tecmo and never downloads game files,
> keys or firmware. You need your own dump of the game as a **`.nup` file with the base game and update 1.0.3
> (NCM 196608)**. The game is built **on your PC**; the result is for your own use and must not be shared.

> [!TIP]
> **Help make it better.** Age of Decomp is early, and two things help most:
> - **Share anonymous diagnostics** when the launcher asks at its first start (or in *System → Anonymous
>   diagnostics*). It sends only counts: the version, the system family, the kind of crash or build failure and the
>   frame rate rounded to 5. They go only to the developer, to find what to fix. Your logs, files, names and addresses
>   stay on your PC ([what is sent](docs/DIAGNOSTICS.md)).
> - **Send the log with your report.** On RecompLauncher, leave the log attached when you write a report. On GitHub,
>   attach the newest `game-*.log` from the game folder's `logs`.

## What it is

The game's ARM64 code is translated to C ahead of time and compiled for your processor, with a runtime that provides
the Switch 2's system services and draws through Vulkan (NVN 2 → Vulkan, Ampere shaders → SPIR-V). The engine is
Age of Decomp's own and is developed in this repository ([`engine/source`](engine/source); where it came from is in
the credits below). Around it Age of Decomp has the launcher, the setup, the settings, native controller support, packaging for Windows and Linux, and
RecompLauncher integration.

| | |
|---|---|
| 🧭 **Guided setup** | Pick your `.nup` (it is also found automatically), see every check pass, choose a folder, press *Build*: one progress bar, a list of stages, time left. Stop any time; continuing reuses everything already done. About **7 minutes** on a Core Ultra 7 265K. |
| 🖥️ **Every setting** | Game resolution (automatic, or 720p–4K), window, screen sync, frame rate, 3D resolution, upscaling with AMD FSR or NVIDIA DLSS, NVIDIA frame generation, edge smoothing, sharpness, picture shape, colour (profiles or brightness/contrast/saturation/gamma), performance overlay, graphics card, language, console mode, volume (up to 300 %), mute in the background, audio buffer, players, controller type, the buttons the game shows, dead zone, motion, rumble strength/curve/triggers, mouse, and the engine's performance and memory options. |
| 📷 **Photo mode** | F9 in a battle: a free camera with the game standing still, one picture on at a time or running, without the HUD. |
| 🎮 **Controllers, natively** | SDL 3 supports Xbox, DualSense / DualSense Edge, DualShock 4, Switch Pro, Joy-Con and GameCube controllers. Switch 2 Pro and Joy-Con 2 work over USB with our SDL build. On Windows, the Switch 2 Pro Controller can also connect over Bluetooth through the included transport. The launcher and the in-game settings menu show each controller's own buttons, and the game's own button pictures follow the controller you use, your bindings and the keyboard. |
| 🏆 **Achievements** | 65 of them, for players who start the game from RecompLauncher. |
| 🚀 **RecompLauncher ready** | Each release carries `recomplauncher.json`: one-click setup from your `.nup` (the setup checks that it is the supported copy), the settings on the game's page, Big Picture mode, save backups. |
| 🌐 **English, Italian, Russian and Simplified Chinese** | Follows your system; switch any time. |

## Screenshots

<table>
  <tr>
    <td><img src="docs/assets/screenshots/home.png" alt="Play: status, quick settings, connected controllers"></td>
    <td><img src="docs/assets/screenshots/setup.png" alt="Setup: six steps, with the checks of this PC"></td>
  </tr>
  <tr>
    <td><img src="docs/assets/screenshots/display.png" alt="Display settings"></td>
    <td><img src="docs/assets/screenshots/controllers.png" alt="Controls: every device, who plays with it and where the game's buttons are on it"></td>
  </tr>
</table>

<sub>The launcher with sample data (`?lang=en` demo mode): no game footage.</sub>

## Status

Early. The game builds, boots, plays its opening and reaches exploration and combat at 60 FPS on tested PCs. Known
limits: a full playthrough is not verified yet. The game itself runs at 30 or 60 FPS; 90 and 120 FPS are experimental
and need a fast processor. On GeForce RTX 40 and 50 cards NVIDIA frame generation shows more frames than that. Menus
and movies fill the picture at 1440p and 4K; 4K needs a graphics card with 16 GB of video memory. Ultrawide sizes go up
to 5120x2160 (21:9) and 5120x1440 (32:9), and the story's movies can move at 60 FPS (*Smoother movies*).

AMD Radeon: I have none, so players test it. Their logs show the game playing on RX 6000 and RX 9000 cards and on a
handheld with Radeon graphics. 0.4.0 fixed the stop a few minutes into play ("device lost", code 70) on RX 7000 and
RX 9000 cards, 0.4.4 the stops at the start on cards whose driver limits memory, and 0.4.5 the characters' lamps, which
gave no light. If something is wrong on yours, a report with its log helps a lot. On Intel GPUs the first start could
stop after two seconds; 0.1.2 fixes it (tested on an Intel Xe iGPU), and 0.4.6 the world tinted blue in battles
(tested on the Intel Graphics of a Core Ultra 7 265K).

Linux: the AppImage builds the game from your `.nup` with nothing installed (tested in a bare Ubuntu 22.04 container)
and plays it (tested under WSL with a software renderer); speed on real Linux PCs and on the Steam Deck is not tested
yet: a report helps.

## Requirements

Windows 10/11 x64 or Linux x86-64, a CPU with **AVX2**, a **Vulkan 1.3** GPU with `VK_EXT_external_memory_host`
(recent NVIDIA, AMD, Intel drivers), 16 GB RAM (32 GB recommended), about **25 GB** free for the build.
On Linux: glibc 2.34 or newer (SteamOS 3, Ubuntu 22.04, Debian 12, Fedora 36 or newer); the launcher's own window
needs 2.35 or newer, and on glibc 2.34 (RHEL, Rocky or Alma Linux 9) the AppImage says so instead of opening it and
points to RecompLauncher, whose setup and start need only 2.34. Kernel 6.7 or newer is recommended: an older one
(Debian 12 has 6.1) cannot tell the game which memory changed, so more goes to the graphics card again and the game is
slower; it says so when it starts. Nothing to install: the compiler that builds the game is inside the AppImage, and so
are WebKitGTK 4.1 and GTK 3 for the launcher's own window, so it opens on a Steam Deck too; RecompLauncher needs no
window from us.

## Quick start

1. Download `AgeOfDecomp-v<version>-Windows-x64.zip` from [Releases](../../releases) and unpack it into a short
   folder, such as `C:\Games\AgeOfDecomp`: Windows leaves out files whose whole path is too long.
2. Run **AgeOfDecomp.exe** and follow *Setup*. Keep your `.nup` where it is: the game reads its resources from it.
3. Press **Play**. In game: **Esc** settings, **F9** photo mode, **F10** performance overlay, **F11** fullscreen.

*System → Folders* shows where the game, its saves and the launcher's data are and what they take, moves the built game
to another folder or drive, and has *Portable*, which keeps the launcher's data next to the program.

On Linux: download `AgeOfDecomp-v<version>-Linux-x64.AppImage`, make it executable (`chmod +x`) and run it; the same
steps follow. A `.tar.xz` of the same folder is there for a PC that does not run AppImages: unpack it and start
`AppRun`.

With **RecompLauncher**: Age of Decomp is in its catalog ([its page](https://recomplauncher.com/game/age-of-decomp)).
Install it there, pick your `.nup` in its setup, then press Play; RecompLauncher offers each new release by itself. A
folder you extracted yourself can be added through **Settings → Developers → Add a build**.
See [RecompLauncher integration](docs/RECOMPLAUNCHER.md).

## Mods

Fan translations and other changed files go in the game folder's `mods` folder, one folder per mod:
`mods/<mod name>/romfs/<the file's path in the game's RomFS>`, the layout emulators use (a mod copied with its title ID
folder works too). The game reads those files in place of its own, or adds them; your `.nup` is never changed.
**System → Folders → Mods** in the launcher opens the folder (in RecompLauncher: **Open Mods Folder**). Mods load in
name order, and the game's log lists what each one changes (its `mods:` lines). A mod's `exefs` folder (code patches)
is not loaded: the game's code is built on your PC from your `.nup`.

## Updating

The compiler checks GitHub releases at startup. **System → Compiler updates** also has **Check for updates** and,
when a newer Windows package is available, **Update and restart**. The updater verifies the GitHub asset's SHA-256,
stages the package beside the installation, then replaces release-owned files after the compiler exits. It keeps
an installation backup in `.aod-update-*/backup`; the game folder, settings and saves are preserved. Close the game
and finish or cancel Setup before updating. An update does not touch the game you built: it still plays, with the engine it
was built with, and when the new version has another engine the *Play* page offers to rebuild it. The engine's fixes and new
settings come with that rebuild, which reuses your build folder, settings and saves. Only when an update changes what the
build itself needs must the game be rebuilt before it plays. The first line of each `game-*.log` says which version built the
game.

Diagnostics are optional and off until you opt in. See [what is collected](docs/DIAGNOSTICS.md).

This repository and its release downloads are public. Update checks and downloads need no GitHub account, and the
launcher neither looks for nor sends a GitHub login (`GH_TOKEN`, `GITHUB_TOKEN` or the GitHub CLI's). Linux automatic
installation is not available yet: use the new download in place of the old one, and with *Portable* on first copy `data`
and `portable.txt` from the old folder into the new one.

## Building from source

```powershell
py tools/engine.py toolchain     # pinned toolchain into .cache/ (llvm-mingw, SDL 3, Python, …)
py tools/engine.py translator    # shader translator (.NET 10 SDK), from engine/source
py tools/engine.py stage         # portable engine bundle → out/engine/windows
cd apps/launcher; pnpm install; pnpm tauri build --no-bundle
py tools/release.py windows --zip
```

Linux (the same steps with `python3`; `toolchain` fetches LLVM and the Steam Runtime 3 SDK and builds SDL in the SDK's
own image, so it needs docker or podman, make and tar; the translator needs the .NET 10 SDK):

```bash
python3 tools/engine.py toolchain
python3 tools/engine.py translator && python3 tools/engine.py stage    # → out/engine/linux
(cd apps/launcher && pnpm install && pnpm build)
docker run --rm -v "$PWD:/src" -w /src ubuntu:22.04 sh packaging/linux/build-launcher.sh   # the two programs
python3 tools/release.py linux --appimage --bin-dir apps/launcher/src-tauri/target/release
```

Details: [AGENTS.md](AGENTS.md) (also the rules for AI agents working on this repository).

## Credits and licence

GPL-3.0-or-later. The engine comes from HWAoI Recomp (Alano6678, LibertyPrime27, ripps818, fgabe, PrimeWalkerVN and
contributors) and, before it, DKB Recomp; it also uses Ryujinx, Eglantine, SDL and more:
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), [engine/ORIGIN.md](engine/ORIGIN.md).

Age of Decomp is an independent, non-commercial fan project, not affiliated with or endorsed by Nintendo or
Koei Tecmo. *Hyrule Warriors*, *The Legend of Zelda* and *Nintendo Switch 2* are trademarks of Nintendo.
