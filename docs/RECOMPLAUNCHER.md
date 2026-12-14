# RecompLauncher integration

Age of Decomp publishes, from its public GitHub repository, a Windows portable ZIP and a Linux AppImage with a
`.tar.xz` of the same folder, both of one version.

## Install directly from the project

1. In RecompLauncher choose **Add a Recomp** and paste `https://github.com/iCosiSenpai/age-of-decomp`.
2. Once the team enables the preview/beta release, install its Windows x64 ZIP. Until then, use the local-folder method below.
3. Supply your own NUP containing the base game and update 1.0.3 (NCM 196608).
4. Complete Easy Setup, then press Play. The game continues reading resources from that NUP.

Alternatively extract the ZIP and import the folder through **Settings → Developers → Add a build**.
The `recomplauncher.json` embedded in the release belongs beside `AgeOfDecomp.exe` and `aod-cli.exe`.
The profile exposes the settings of `docs/SETTINGS.md`, the setup step, direct Play, save paths and log folders.

## Catalog submission

Adding a project by URL works separately from a listing in the Catalog. The catalog form is at
<https://recomplauncher.com/submit?platform=pc>. GitHub projects require sign-in with the owning GitHub account.
A developer account also requires manual review by RecompLauncher. Submission or an account application does
not itself mean that a listing has been approved.

Use the public repository URL, the Windows asset pattern `AgeOfDecomp-v*-Windows-x64.zip`, Nintendo Switch 2,
and the player's NUP requirements above. The embedded profile supplies Easy Setup metadata. Describe the project
as a compiler/launcher built on HWAoI Recomp, keep the existing upstream credits, and use launcher demo art only.

## Verify a release

Run `py -I tools/recomplauncher_check.py --release out/release/AgeOfDecomp-v<version>-Windows-x64`.
This compiles RecompLauncher's own Developer-tab checks in a scratch worktree. An optional `--nup` checks the
player's build ID through its NUP reader. A new folder normally reports that no game has been set up and no
saves exist yet. It must otherwise report level 3 and zero errors.

The expected commands are `AgeOfDecomp.exe cli prepare --game <nup> --out <install>/game` and
`AgeOfDecomp.exe --play --game-dir <install>/game --game=<nup>`: one program for the setup step and the game, as
RecompLauncher's guide asks ("Ship one program"). `AgeOfDecomp.exe` has no console of its own: a program that pipes
its output, as RecompLauncher does, gets every line, but PowerShell and cmd neither show its output nor wait for it.
In a console, run `aod-cli.exe`, which takes the same commands. The profile asks for the player's NUP as the named
input `nup` (`{input:nup}`): named inputs are RecompLauncher's one way to ask for a file from 0.90 beta 68 on, and its
top-level `game` section is deprecated there (beta 65 and 66 refused a `game` section next to named inputs: "That
copy didn't work: Choose your copy of the game first"). The setup step checks the file itself first (modules and
resource inventory) and stops with exit 3 and the reason, which RecompLauncher shows as the setup's error; a DLC
file that is the game's own .nup, no .nup or a .nup without the game's add-ons stops it the same way before the build.
The wrong file is also named on stdout as `wrong-input nup <reason>` or `wrong-input dlc <reason>` before those lines:
RecompLauncher's Easy Setup after beta 70 then sends that row back to the player with the reason (its SETUP-INPUTS.md,
"Saying which file is wrong"). DLC inside the player's .nup needs no DLC file: RecompLauncher shows it as included and
leaves `--dlc=` out, and the build installs the add-ons of the game's .nup. A copy of the right game that is damaged or
stopped before its end is a wrong file too (exit 3, `wrong-input nup <reason>`): the step reads the last file of the
.nup before it builds and all the others while the engine compiles, or, when the game is already built, before anything
else. A copy read whole once is remembered in `{data}/nup-checked.json` and not read again while it stays the same file. The game
reads the player's NUP while it plays, so `start` passes it too. `--game` may point to the copy's new place; it must be
the copy of the build (same header, TOC and size), and the game then reads it there. Exit 64 means the build is
absent/incomplete; exit 65 means the player's NUP is missing or is another file. Updates preserve player settings and
saves.

RecompLauncher 0.90 beta 68 changed the format, and the profile follows it (players are offered beta 68 or newer at
every start):

- The setup step has no `timeout` and no `version`: beta 68's schema refuses both, its step has no time limit and
  runs again by itself after every new release.
- The `nup` input carries `check.nup_build_id`, so RecompLauncher refuses a copy without update 1.0.3 as soon as it
  is picked (beta 67 and older drop the whole profile for that field). The full check stays in `prepare`.

A run of the setup step on a finished build of the same engine reuses every stage and ends in about ten seconds, so
beta 68's run after every release costs little; after an engine change it builds again what changed. The number in the
done marker (`aod-ready-v<n>.json`, from `packaging/prepare-version.txt`) changes when a build of an older release
cannot be played, which sends a player through Setup again in any launcher.

The in-game menu's Restart (a setting read only at start was changed) ends the game with exit 75; `--play`, `aod-cli
play` and the launcher window start it again in the same process, so RecompLauncher sees one session.

## Where it writes, and what the PC needs

RecompLauncher (from 0.90 beta 66) moves, backs up and uninstalls a game as its folder, and gives the game and its
setup step `RECOMPLAUNCHER_DATA`: `{data}`, the `recompdata` folder inside the install folder. Age of Decomp writes only
there and under `{install}`: the build, `hwaoi.ini`, the saves and the game's logs stay in `{install}/game`, and the
launcher's own files (`launcher.json`, pending settings, its logs) go to `RECOMPLAUNCHER_DATA` when it is set
(`AOD_DATA_DIR` still wins; without either, `portable.txt` or `%LOCALAPPDATA%\AgeOfDecomp`). The setup step uses no
temp files it needs later, never asks anything, and neither it nor `--play` updates Age of Decomp: only the launcher
window offers updates, and RecompLauncher starts the game with `--play`.

The profile's `system` says what each build needs: Windows 10 and Vulkan 1.3; on Linux glibc 2.34 (the newest any
program RecompLauncher starts from the AppImage asks for: LLVM's binaries and aod-cli, built on Ubuntu 22.04;
`release.py linux` checks every ELF file against it) and Vulkan 1.3. The launcher's own window, which RecompLauncher
never opens, and the WebKitGTK 4.1 and GTK 3 it brings need 2.35 (`LINUX_WINDOW_GLIBC`, checked the same way); on an
older glibc AppRun says so instead of opening it. The game's page shows it and RecompLauncher warns on an older system without
stopping the game.

On Linux RecompLauncher never runs an AppImage: it unpacks it and starts `AppRun` from a plain folder, with `APPDIR`
set and `APPIMAGE` unset. Our `AppRun` finds its files from its own path, so it works the same both ways, and it hands
`cli …` (the setup step) and `--play …` (Play) to aod-cli, which needs no GTK and no WebKitGTK: a Steam Deck sets up
and plays with nothing installed, in RecompLauncher's Flatpak too. The launcher's own window brings its WebKitGTK 4.1
and GTK 3 in `usr/` (`packaging/linux/bundle-window.sh`, GitHub #51) and takes only the graphics driver, the display
server's libraries and the fonts from the PC; `AppRun` says so when one of those is missing.
`python3 tools/release.py linux --appimage` packs the same AppDir as `AgeOfDecomp-v<ver>-Linux-x64.AppImage` and
`AgeOfDecomp-v<ver>-Linux-x64.tar.xz` (installed when an AppImage will not unpack); publish both together.
