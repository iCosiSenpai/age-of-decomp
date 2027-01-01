# RecompLauncher integration

Age of Decomp publishes, from its public GitHub repository, a Windows portable ZIP and a Linux AppImage with a
`.tar.xz` of the same folder, both of one version.

## Install it

Age of Decomp has been in RecompLauncher's catalog since November 2026: <https://recomplauncher.com/game/age-of-decomp>.

1. In RecompLauncher, open Age of Decomp in the catalog and install it.
2. Supply your own NUP containing the base game and update 1.0.3 (NCM 196608).
3. Complete Easy Setup, then press Play. The game continues reading resources from that NUP.

RecompLauncher offers each new release by itself. A build of your own goes in another way: extract the ZIP and import the
folder through **Settings → Developers → Add a build**. The `recomplauncher.json` embedded in the release belongs beside
`AgeOfDecomp.exe` and `aod-cli.exe`. The profile exposes the settings of `docs/SETTINGS.md`, the setup step, direct Play,
save paths and log folders.

## Its page in the catalog

The page's text (description, what's inside, what players need, tags, setup steps) and the answers to player reports are
written in RecompLauncher's developer hub, <https://recomplauncher.com/dev>. The hub finds each release published in this
repository by its file names (`AgeOfDecomp-v*-Windows-x64.zip`, `AgeOfDecomp-v*-Linux-x64.AppImage` and `.tar.xz`), and
the embedded profile supplies the Easy Setup. When you write there: the engine is Age of Decomp's own and started from
HWAoI Recomp, the upstream credits stay, and pictures show the launcher only.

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

## Achievements

The list is `packaging/achievements.json`; `release.py manifest` puts it into `recomplauncher.json`, and it is live with the
release, without anyone's check in between (RecompLauncher's guide, *Achievements*). Players' unlocks are stored by number:
**a number never changes its achievement, and a new one goes at the end** (`test_release_guards.py` keeps the order).

An event is a counter of the game and how far it has to get. The launcher gives the game the list's events, so a new
achievement with one of these needs no rebuild:

| Event | When |
|---|---|
| `story:28` | that story mission is finished (1 to 31; 28 is the last battle of the story) |
| `challenge:101` | that challenge is finished, by the game's own number |
| `stories:10`, `challenges:10`, `quests:10`, `asides:10` | so many story missions, challenges, quests of the map, Aside Quests are finished |
| `allies:10`, `allies.50:10` | so many characters have joined, or have and are at level 50 or more |
| `level:60`, `hours:20` | the highest level, the hours played |
| `kos` `distance` (metres) `special_attacks` `weak_points` `changes` `orders` `interrupts` `dodges` `guards` `switch_attacks` `fuse_attacks` `sync_strikes` `chains` `bombs` `ignited` `frozen` `shocked` `rocket_distance` `repelled` `cannon_shots` `sludge` `balloons` `beam_kos` `water_frozen` `water_shocked` `outposts` `grass` `trees` `chests` `rations` `rupees_earned` `rupees_spent` `poes` `enhancements` `arts` `camps` `camp_materials` `trades` `timed_missions` `boulders` `capsules` `rockets` | the game's *Records* page (System → Records), each with `:number` |

What a loaded save has done already is sent as earned earlier, and with a cheat on everything counts as Casual. To try it
without RecompLauncher, start the game with the environment variable `RL_ACH_TEST=1`: the game's log has an `achievements:` line
for each.

## Where it writes, and what the PC needs

RecompLauncher (from 0.90 beta 66) moves, backs up and uninstalls a game as its folder, and gives the game and its
setup step `RECOMPLAUNCHER_DATA`: `{data}`, the `recompdata` folder inside the install folder. Age of Decomp writes only
there and under `{install}`: the build, `hwaoi.ini`, the saves and the game's logs stay in `{install}/game`, and the
launcher's own files (`launcher.json`, pending settings, its logs) go to `RECOMPLAUNCHER_DATA` when it is set
(`AOD_DATA_DIR` still wins; without either, `portable.txt` or `%LOCALAPPDATA%\AgeOfDecomp`). The launcher's own window
does not offer to move the game or to go portable there: RecompLauncher has its own Move. The setup step uses no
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
