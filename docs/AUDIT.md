# Audit of the build, setup and launch flows (2026-11-18)

> Since 2026-11-21 the engine is in `engine/source` (see `engine/ORIGIN.md`), no longer a pin plus
> `engine/patches`. The paths and the workflow below are the ones at the time of this audit.

Scope: Age of Decomp at `5da1dbc5e2d15abbd1173a972077354b056e74ad` (launcher, `aod-cli`, `crates/aod-nup`, `tools/`,
`packaging/`, `.github/`) and the engine as the project builds it: hwaoi-recomp `ce035e02f5d77ced2ba967905e45c7226a063656`
with `engine/patches/0001`–`0004`. Windows and Linux paths were both read; Windows is where things were executed.
The in-game menu redesign of the same session is a separate engine patch. The problems below are outside it: they are
documented here with a proposed fix and are **not** changed by that patch, so its diff stays reviewable.

Method: the GUI → Rust → Python → engine paths were followed in the source. The confirmed findings were reproduced
with synthetic NUP files written by a small stdlib script (`work/audit/make_bad_nup.py`, in Appendix A) and with
temporary Rust tests (Appendix B), deleted after they ran. No game file, dump, key or firmware was used or looked for.

Severity is the impact on a player or on the project if the finding is hit: **High** = data loss or code execution
without unusual prerequisites; **Medium** = data loss, a stuck or broken flow, or non-reproducible releases under
plausible conditions; **Low** = needs unusual prerequisites, or only hardening. Confidence: **high** = reproduced, or
a direct reading of a short code path; **medium** = code reading with a timing or environment assumption.

## Follow-up on 2026-11-18

The findings below describe the starting revision and retain its original file references. The status table records
subsequent fixes in 69523de, ba5c717, e62e5a3 and bebc5fa. Verification includes 7 NUP tests, 18 launcher/CLI tests,
4 release-guard tests, clippy, and the huge/DAG/cycle synthetic NUP regressions. The updater added four regression
tests, taking launcher/CLI tests to 23 (including the later config-save guard). Read partial and mitigated entries together with these limits.

A-17 remains a hypothesis. The runtime's `cfg_save_to` rereads the current file and merges dirty keys, reducing
ordinary sequential overwrites. Simultaneous read-modify-write operations still have no shared interprocess lock.
A-02 handles GUI close and Windows process death; killing the Linux CLI with SIGKILL can leave grandchildren.
A-18 backs up bad configuration before defaults are used. A save guard now refuses to overwrite an invalid or
unreadable file even when its backup rename failed. NuGet dependency locks, real Linux GPU/Steam Deck and the remaining physical controller matrix are open.
The final menu patch series clean-applied with tree 680fe17205f4bbfbc684ef76a501b37ed37b250c, matching the local
engine. The latest real-game run exited 0 and produced six menu captures; the Italian Screen and Menu pages were
visually inspected, including the corrected two-line version label. Player-game captures stay in ignored work/.

## Summary

| ID | Finding | Severity | Confidence | Status |
|---|---|---|---|---|
| A-01 | A `hwaoi.ini` that cannot be read as UTF-8 is treated as empty: the next launcher write erases every other setting | Medium | high | Fixed — 69523de |
| A-02 | Closing the launcher during setup leaves the engine build running with nothing to show or stop it | Medium | high | Partial — ba5c717; Linux SIGKILL limitation remains |
| A-03 | `start_prepare` stays "busy" for good when the job cannot be built from the config | Medium | high | Fixed — ba5c717 |
| A-04 | `engine.py stage` ships the engine's working tree and labels it with `HEAD` | Medium | high | Fixed — bebc5fa |
| A-05 | CI never checks that `engine/patches` apply to the pin, nor any engine code | Medium | high | Partial — patch application checked in CI; runtime builds remain local |
| A-06 | A NUP entry can declare any decompressed size: `read_all` aborts the process on the allocation | Low | high | Fixed — e62e5a3 |
| A-07 | NUP folders can share sub-folders: a 2.8 KB file lists 8,000,000 files | Low | high | Fixed — e62e5a3 |
| A-08 | Setting values with line breaks pass validation and inject `hwaoi.ini` lines | Low | high | Fixed — 69523de |
| A-09 | `packaging/recomplauncher.json` and `docs/SETTINGS.md` can drift from the catalogue unnoticed | Low | high | Fixed — regenerated files and CI comparison |
| A-10 | Release workflow: actions pinned by tag in a `contents: write` job; Linux AppImage built only locally | Low | high | Partial — actions pinned and release permissions split; Linux artifact remains local |
| A-11 | Cancel racing the end of a build reports a finished build as cancelled | Low | medium | Fixed — ba5c717 |
| A-12 | Launch check ignores the identity of a separate update NUP | Low | high | Fixed — ba5c717 |
| A-13 | `aod-cli --jobs` accepts values the engine refuses (exit 4 instead of 2) | Low | high | Fixed — ba5c717 |
| A-14 | `aod-ready.json` survives a later failed or cancelled prepare | Low | high | Fixed — ba5c717 |
| A-15 | Bare-name `SDL3.dll` fallback uses the default DLL search order | Low | high | Fixed for SDL fallback — ba5c717; global DLL-search hardening remains optional |
| A-16 | The developer engine search (`out/engine/<os>` in 8 parent folders) is active in release builds | Low | high | Mitigated — development search requires repository markers |
| A-17 | Three writers of `hwaoi.ini` (launcher, RecompLauncher, the running game) without coordination | Low | medium | Open hypothesis — not reproduced; runtime merges dirty keys |
| A-18 | An unreadable `launcher.json` silently becomes the defaults and is overwritten on the next save | Low | high | Fixed — backups plus save guard on unpreserved bad config |
| A-19 | PyPI and NuGet packages pinned by version only (no hashes, no lock file) | Low | high | Partial — hashed Python wheels; NuGet restore lock remains open |

Checked and refuted: see "Hypotheses that did not hold" at the end.

## Findings

### A-01 — unreadable `hwaoi.ini` is replaced by a one-line file (Medium, high, confirmed)
- Prerequisites: `hwaoi.ini` (or the pending file) contains bytes that are not UTF-8 — e.g. the player edited a comment
  in Notepad with an ANSI code page (`è` = 0xE8 in Windows-1252) — or the read fails for another reason (sharing
  violation, permissions).
- Path: Settings page → `set_setting` (`apps/launcher/src-tauri/src/lib.rs:169-174`) → `settings::write`
  (`settings.rs:76-82`) → `Ini::load` (`ini.rs:51-55`: `read_to_string(...).unwrap_or_default()`) → `set` → `save`.
  The same load-then-save is in `settings::merge_pending` (`settings.rs:101-118`) and `prepare::stash_early_settings`
  (`prepare.rs:147-153`), and `reset` (`settings.rs:84-98`).
- Impact: every other setting, comment and unknown key in the file is lost; the game falls back to its defaults.
- Evidence: Appendix B test 1 wrote a file with one Windows-1252 byte, `[display] output_res = 2560x1440` and
  `[audio] volume = 150`, then set `motion = 0`: the file afterwards held only `[input]\nmotion = 0`.
- Fix: `Ini::load` returns `io::Result<Ini>`; `NotFound` gives an empty file, any other error is returned and the
  write is refused with a message ("hwaoi.ini could not be read: … — nothing was changed"). For non-UTF-8 content,
  either refuse the same way or keep the lines as bytes (`Vec<Vec<u8>>`) so untouched lines are written back unchanged.
- Verify: turn Appendix B test 1 into a unit test in `ini.rs` that expects an error (or unchanged foreign lines).

### A-02 — closing the launcher during setup orphans the build (Medium, high, confirmed by code)
- Prerequisites: a build is running (stages 2–6 take minutes) and the player closes the window (title-bar ✕,
  `TitleBar.svelte:18`), or the launcher is killed. Same for `aod-cli prepare` killed by its caller.
- Path: `prepare::run` spawns `python … backend.py build` (`prepare.rs:182-208`); nothing handles
  `CloseRequested`/exit (no `on_window_event` or `RunEvent` handler in `lib.rs`), and Windows does not end child
  processes with their parent unless they are in a job object. On Linux the build is in its own process group
  (`prepare.rs:202-206`), which also outlives the launcher.
- Impact: Python, Ninja and clang keep compiling with no window; the engine's workspace lock stays held, so the next
  Setup fails with "This output folder is already being compiled" (`compiler/cache.py:51-70`) until the orphan ends.
- Fix: while `preparing`, intercept `CloseRequested` and ask "Stop the build and close?" → `prepare::cancel`, wait for
  the child, then exit. Windows: create the child inside a job object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (covers
  crashes and `aod-cli` being killed). Linux: `prctl(PR_SET_PDEATHSIG, SIGTERM)` in `pre_exec`, plus a group kill on
  exit.
- Verify: start a build in the GUI, close the window during stage 5, then `tasklist | findstr /i "python clang ninja"`
  (Windows) or `pgrep -a clang` (Linux): today the processes are still there.

### A-03 — `start_prepare` stays busy after an early error (Medium, high, confirmed by code)
- Path: `lib.rs:130-141` sets `preparing = true`, then `prepare::Job::from_config(...)?` can return early (no NUP in
  the config: "Choose your game file first", `prepare.rs:63-73`) without resetting the flag.
- Impact: every later "Build" answers "A build is already running" until the launcher restarts.
- Fix: build the `Job` before taking the flag, or reset it on every early return (a small guard type).
- Verify: with an empty `launcher.json`, invoke `start_prepare` twice from the devtools console
  (`window.__TAURI__.core.invoke('start_prepare')`): the second error is "already running".

### A-04 — the engine bundle is staged from the working tree (Medium, high, confirmed by code)
- Path: `tools/engine.py` `source_files()` lists tracked names (`:473-479`) but `cmd_stage` copies them from the
  working tree (`:511-515`) and records `source_revision = HEAD` (`:530`). `cmd_stage` never checks
  `git status`. `tools/release.py windows|linux` packs whatever is in `out/engine/<os>` and the repository's working
  tree (catalogue, docs) the same way.
- Impact: a bundle or release can carry uncommitted engine edits that `engine/patches` does not reproduce, while
  untracked new files are silently left out (a build on the player's PC would then miss them). On 2026-11-18 the engine
  checkout held exactly such uncommitted edits (an unfinished Italian menu language), so a `stage` that day would have
  shipped them.
- Fix: refuse `stage` when `git status --porcelain` (outside `work/`) is not empty, or stage from
  `git archive HEAD`; write `"dirty": true` and the diff's SHA-256 into `bundle.json` when a developer forces it.
  Stamp releases with `git describe --always --dirty`.
- Verify: edit a tracked runtime file, `py -I tools/engine.py stage`, then compare
  `out/engine/windows/source/<file>` with `git -C .cache/engine/hwaoi-recomp show HEAD:<file>`.

### A-05 — no CI coverage of the engine patch queue (Medium, high, confirmed by code)
- Path: `.github/workflows/ci.yml` runs the content guard, the NUP crate and the launcher only.
- Impact: a patch that no longer applies to the pin, or engine code that no longer compiles, is found only when a
  developer runs `fetch`/`game` locally; the release workflow is the first automated place it would fail.
- Fix: an Ubuntu job: `AOD_CACHE_DIR=$RUNNER_TEMP/aod python3 tools/engine.py fetch` (clone + `git am` of every patch),
  then the engine's own game-free tests, and the menu preview harness (`tests/menu_preview_test.py`, added by the menu
  patch) on Mesa's lavapipe (`mesa-vulkan-drivers`).
- Verify: introduce a conflicting hunk in a patch: today CI stays green.

### A-06 — NUP entry size is trusted for the allocation (Low, high, confirmed by PoC)
- Prerequisites: the player selects a crafted or badly damaged `.nup` (drag and drop, "Choose file", RecompLauncher).
- Path: `inspect_nup` (`lib.rs:105-114`) / `aod-cli verify|prepare` / `aod-nup check` → `profile::check`
  (`crates/aod-nup/src/profile.rs:151-163`) → `Nup::read_all` (`crates/aod-nup/src/lib.rs:426-449`):
  `Vec::with_capacity(e.size as usize)` with `size` from the TOC, and `read_to_end` on the zstd decoder without an
  output cap. The TOC SHA-256 is checked, but the file carries its own TOC hash, and the module hashes the check
  compares against are public (`engine/profile/*.json`).
- Impact: Rust aborts the whole process on a failed allocation — in the GUI the launcher window disappears; with a real
  zstd stream, memory grows without bound before the size check.
- Evidence: `huge.nup` (409 bytes, Appendix A: an update package whose `main.npdm` declares the profile hash, zstd,
  size 2^40) → `aod-nup check huge.nup` printed `memory allocation of 1099511627776 bytes failed` and aborted.
- Fix: refuse entries whose `size` is above a bound for their use (ExeFS modules: 512 MiB) before reading; reserve
  `min(size, 64 MiB)`; decode through `.take(size + 1)` and fail when more comes out.
- Verify: `py -I work/audit/make_bad_nup.py huge huge.nup` then `aod-nup check huge.nup` → expected "damaged" (exit 2).

### A-07 — folder sharing amplifies a tiny NUP (Low, high, confirmed by PoC)
- Path: `Nup::walk` (`lib.rs:383-404`) follows `children` (`lib.rs:343-367`) without remembering visited folders;
  only depth is limited (64). Reached by `profile::check` (ExeFS and RomFS walks, `profile.rs:143`, `:177`) and
  `aod-nup info` (`romfs_stats`).
- Impact: CPU and memory grow as fan-out^depth: a stuck "Checks" step or an out-of-memory abort.
- Evidence (Appendix A `dag<N>`: root → N × dir1 → N × dir2 → N × dir3 → 1 file): 1025 B → 125,000 files listed in
  0.07 s; 1633 B → 1,000,000 in 0.27 s; 2225 B → 3,375,000 in 0.88 s; 2833 B → 8,000,000 in 2.05 s (`aod-nup info`,
  release build). A cycle is caught quickly by the depth limit (see refuted R-2).
- Fix: a visited bit per folder (a NUP TOC is a tree: a folder seen twice is corrupt), and stop when the number of
  listed files exceeds `file_count`.
- Verify: the `dag200` file must fail with "damaged" in milliseconds.

### A-08 — setting values can carry line breaks (Low, high, confirmed by test)
- Prerequisites: a value reaching `set_setting` that the UI would never send (the webview is local, CSP-restricted
  content, so this is defence in depth against a future bug or an injected script).
- Path: `settings::validate` (`settings.rs:43-62`): a `pads` value only needs `pad:` and two `:`-separated parts; a
  `slider` value is any `f64` text (`1e2`); `Ini::set` (`ini.rs:74-81`) writes it verbatim.
- Evidence: Appendix B test 2: `pad:00ff\nfps_limit = 120:1` was accepted and read back as two keys
  (`player1_device = pad:00ff`, `fps_limit = 120:1`).
- Fix: reject control characters, `=`, `#`, `;`, `[` in every value; `pad:` + 32 hex digits + `:` + decimal index;
  sliders as plain decimal numbers.
- Verify: the same test must get `Err`.

### A-09 — generated manifest and docs are not checked (Low, high, confirmed)
- Path: `packaging/recomplauncher.json` and `docs/SETTINGS.md` are written by `tools/release.py manifest|docs`
  (`release.py:47-150`) from `apps/launcher/src/lib/settings/catalog.json`; CI does not compare them.
- Evidence: with the uncommitted catalogue entry `menu_lang` present on 2026-11-18, `release.manifest()` differs from
  the tracked `packaging/recomplauncher.json` (`menu_lang` missing from the tracked file).
- Fix: in CI, regenerate both and `git diff --exit-code packaging/recomplauncher.json docs/SETTINGS.md`.
- Verify: `py -I -c "import sys,json; sys.path.insert(0,'tools'); import release; print(json.dumps(release.manifest(), indent=2, ensure_ascii=False)+'\n' == open('packaging/recomplauncher.json', encoding='utf-8').read())"`.

### A-10 — release workflow hardening (Low, high, confirmed by code)
- Path: `.github/workflows/release.yml:7-30`: `permissions: contents: write` for the whole job, every action by a
  mutable tag (`actions/checkout@v5`, `astral-sh/setup-uv@v6`, `dtolnay/rust-toolchain@stable`, …),
  `workflow_dispatch` on any ref; only the Windows zip is built, the AppImage exists only as local builds.
- Fix: pin actions by commit SHA (tag in a comment), build in a read-only job and upload in a small `contents: write`
  job, run dispatch only for `refs/tags/v*`; add an Ubuntu job for `release.py linux --appimage`.

### A-11 — cancel racing completion (Low, medium, confirmed by code)
- Path: `prepare::run` checks `control.cancel` (`prepare.rs:263-266`) before `complete && status.success()`; `cancel`
  sets the flag whenever `pid != 0` (`prepare.rs:289-305`). A click after Python wrote `BUILD COMPLETE` but before
  `pid` is reset reports "cancelled": no `aod-ready.json`, no `merge_pending`.
- Fix: decide on `status.success() && complete` first; ignore a cancel that arrives after the child exited.

### A-12 — the separate update NUP is not part of the launch check (Low, high, confirmed by code)
- Path: `game::check` (`game.rs:12-29`) compares header/TOC/size of the main NUP only; the engine records
  `nup_identity.update` and its own `launch` compares the whole identity (`compiler/backend.py:419`).
- Impact: a moved or replaced update NUP is not reported as exit 65 (RecompLauncher's message); the update's files are
  copied into the resource cache during the build, so play usually still works — the behaviour differs from the engine.
- Fix: open `state.update_nup` when present and compare `nup_identity.update`.

### A-13 — `aod-cli --jobs` range (Low, high, confirmed by code)
- `aod-cli.rs:91` passes any number; the engine requires `0 <= jobs <= 8` (`backend.py:229`) and fails with
  "Invalid build settings", reported as exit 4 "build failed". Clamp to 0..8 (as the GUI does, `prepare.rs:69`) or
  exit 2.

### A-14 — stale `aod-ready.json` (Low, high, confirmed by code)
- `aod-cli.rs:120-123` writes the marker on success and nothing removes it. After a failed re-prepare (for example
  after a `prepare.version` bump) RecompLauncher still sees the done marker; Play then exits 64. Remove the marker
  when `prepare` starts and write it atomically (`.part` + rename).

### A-15 — bare-name SDL fallback (Low, high, confirmed by code)
- `gamepad.rs:435-445` ends the candidate list with `SDL3.dll` by name; `Library::new` (`gamepad.rs:159-163`) then uses
  the default search order (application folder, system folders, current folder, `PATH`). Only reached when the
  engine's own copy is missing (development or damaged install), so the risk is low. The `libusb-1.0.dll` that SDL
  opens by name is already preloaded by full path (`gamepad.rs:150-160`), see R-1.
- Fix (Windows): load only absolute paths, and call `SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS)` at
  start-up so later name-only loads (e.g. `ash::Entry::load()`, `system.rs:49`) skip the current folder.

### A-16 — development engine search in release builds (Low, high, confirmed by code)
- `paths.rs:61-74` tries `<ancestor>/out/engine/<os>` for 8 parent folders of the executable, in every build. A
  release copied without its `engine/` folder could pick up an unrelated `out/engine/windows` and run its Python.
  Limit that search to `cfg(debug_assertions)` or to `AOD_ENGINE_DIR`.

### A-17 — concurrent `hwaoi.ini` writers (Low, medium, hypothesis)
- The launcher (`ini.rs:119-129`, read-modify-write), RecompLauncher (writes on every change) and the running game's
  in-game menu (`runtime/cfg.c` `cfg_save_to`) each rewrite the file without a lock; a change made in the launcher
  while the game runs can be overwritten by the game's next save, and the reverse. Not reproduced.
- Fix: the launcher refuses settings writes while `game_running`, or compares the file's mtime before writing and
  re-reads on a change.

### A-18 — `launcher.json` errors are silent (Low, high, confirmed by code)
- `config.rs:33-35` turns any read or parse error into the defaults; the next `save` (`config.rs:37-43`) overwrites the
  player's file (game path, output folder). Keep the bad file as `launcher.json.bad` and tell the player.

### A-19 — package pins without hashes (Low, high, confirmed by code)
- Python wheels: `tools/engine.py:277-281` (Windows), `:388-389` (Linux) install `numpy==2.5.4 lz4==4.4.5
  zstandard==0.25.0 capstone==5.0.7` by version only. The translator's NuGet restore (`engine.py` passes `--online`
  to upstream `tools/build_xlate_hwaoi.py:264-270`) has no `packages.lock.json`. Everything else downloaded by
  `engine.py` is pinned by SHA-256 (`PINS`) and verified before unpacking.
- Fix: a requirements file with `--hash=sha256:` lines and `--require-hashes`; NuGet lock file with
  `RestoreLockedMode`.

## Areas reviewed without findings
- NUP superblock/TOC parsing: file size, TOC size (≤ 256 MiB), TOC hash, table bounds, package folder indices, meta
  block (≤ 16 MiB) and name bounds are all checked (`crates/aod-nup/src/lib.rs:154-238`, `:302-340`).
- Base/Update/DLC selection mirrors the engine (`profile.rs:63-77`); the engine re-validates title, NCM version,
  module hashes and RomFS inventory, and refuses an output that contains any input NUP (`backend.py:161-176`).
- Engine output folder: per-folder OS lock (msvcrt/flock), identity re-checked after the lock, state written
  atomically, the game executable must not be running (`backend.py:243-275`, `compiler/cache.py:51-76`).
- Launcher IPC: CSP `default-src 'self'`, capabilities limited to window controls and the open dialog
  (`capabilities/default.json`); folders are opened by kind, never by a path from the webview (`lib.rs:242-259`).
- Python is started with `-E -s` and `PYTHONNOUSERSITE` (`prepare.rs:183`, `:195`); engine output is read as bytes.
- Toolchain downloads: SHA-256 before use, resumable `.part`, `tarfile` with `filter="data"`, zip members sanitised by
  `zipfile` (`engine.py:140-190`).
- Launch environment: absolute `HWAOI_ZLIB_DLL`, the translator and the NUP identity checked before start
  (`game.rs:36-113`).

## Hypotheses that did not hold
- R-1 *SDL could load a `libusb-1.0.dll` from the current folder in the launcher*: no — the launcher loads the engine's
  copy by full path before SDL asks for it by name (`gamepad.rs:150-160`).
- R-2 *A folder that lists itself makes `walk` loop for ever*: no — the depth-first walk reaches depth 65 at once and
  returns "folder tree too deep" (`cycle.nup`, Appendix A, answered in milliseconds). Sharing without a cycle is A-07.
- R-3 *RecompLauncher cannot find `AgeOfDecomp-x86_64.AppImage` because the asset is versioned*: no — RecompLauncher
  rebinds `.AppImage` program entries to the installed AppImage (`refs/RecompLauncher/docs/DEVELOPERS.md:96-111`).

## Already tracked, not repeated here
Real Linux / Steam Deck tests and kernel ≥ 6.7 write watch (X-4), portable Linux base and bundled toolchain (X-5),
our own `libSDL3.so.0` (X-6), the real RecompLauncher app (R-3b), the controller matrix (C-5): `plan&activity/TASKS.md`.

## Appendix A — synthetic NUP generator
`work/audit/make_bad_nup.py` (stdlib only; layout of `refs/nup/SPEC.md`, as in `crates/aod-nup/src/lib.rs`
`tests::synthetic`). Usage: `py -I make_bad_nup.py cycle|huge|dag<N> <out.nup>`; then
`crates/aod-nup/target/release/aod-nup.exe info|check <out.nup>`. The files contain no game data.

## Appendix B — temporary tests (run with `cargo test --test <name> -- --nocapture` in `apps/launcher/src-tauri`)
1. `non_utf8_ini_is_replaced_by_one_line`: write `# … \xe8 …\n[display]\noutput_res = 2560x1440\n[audio]\nvolume =
   150\n`, `Ini::load` → `set("motion","0","input")` → `save`; the file then reads `[input]\nmotion = 0` only.
2. `pad_value_with_newline_injects_a_key`: `settings::validate("player1_device", "pad:00ff\nfps_limit = 120:1")` is
   `Ok`; after `set` + `save`, `Ini::values()` holds `fps_limit = 120:1`.

## Second audit (2026-11-19)

An independent read-only review by codex-cli (gpt-6.2-astra) of revision e612ffb. Each finding below was checked in
the code before it was fixed; severity is ours. Findings A-28 to A-35 were checked on 2026-11-22.

| ID | Finding | Severity | Status |
|---|---|---|---|
| A-20 | The tag release build never received `AOD_DIAGNOSTICS_URL`, so CI binaries could not report even after the endpoint exists | Medium | Fixed — repository variable `AOD_DIAGNOSTICS_URL`, unset or empty keeps diagnostics off |
| A-21 | The Windows Bluetooth bridge DLL was searched up to four folders above each SDL location, outside the installation | Medium | Fixed — only `<engine>/nintendo`, the folder the game launch already uses |
| A-22 | The packager copied the whole staged engine and only checked names and extensions | Medium | Fixed — the copy must match `bundle.json` exactly (bytecode caches dropped), the ZIP is read back against the folder |
| A-23 | The pre-commit guard listed staged names but read working-tree bytes | Medium | Fixed — sizes and contents come from the index blobs |
| A-24 | Moving early RecompLauncher settings could follow a link out of the chosen game folder before deleting the file | Medium | Fixed — links are never followed and count as other files |
| A-25 | `engine.py fetch` accepted any branch `aod` on the pin, even a partial or stale patch queue | Medium | Fixed — commits are compared with `engine/patches` by patch id in `fetch` and `stage` |
| A-26 | A re-run of the release workflow could replace assets of a published release | Medium | Fixed — uploads go only into a draft, and the tag must equal `v` + `VERSION` |
| A-27 | NUP metadata was limited per package only | Low | Fixed — at most 256 packages and 64 MiB of metadata in total |
| A-33 | The menu preview test named one maintainer's toolchain folder | Low | Fixed — engine patch 0021: `AOD_TOOLCHAIN_DIR` or the toolchain beside the checkout |
| A-28 | Turning diagnostics off may race an upload already authorised | Low | Checked — the choice is read again right before each upload, so only an upload already being written can still arrive; left as it is |
| A-29 | `hwaoi.ini` and config writes use fixed temporary names without a cross-process lock | Low | Fixed — each process writes a temporary file of its own name, so none renames another's; two writers at once still mean the last one wins |
| A-30 | Play forced `HWAOI_PIPE_PREBUILD=1`, so "Prepare shaders early" could not be turned off | Medium | Fixed — no override; the runtime default stays on and `hwaoi.ini` decides |
| A-31 | A colour profile chosen in the launcher or RecompLauncher wrote only `color_preset`, which the picture ignored | Medium | Fixed — engine patch 0022: a named profile sets the four values, custom uses the player's |
| A-32 | Patch 0016 counts a skipped depth/stencil copy as handled | Low | Checked, left as it is: see the third audit |
| A-34 | Setup: repeated NUP scan without results, Vulkan 1.3 shown as passed without a GPU, cancel lost during preflight | Medium | Fixed — one search per visit, the check asks each card for its own Vulkan version, a Cancel before the engine has started is kept |
| A-35 | Smaller items: NUP index checks, optimistic UI after a failed save, ninja licence, English backend text in the Italian UI | Low | Fixed, but the last: folder indices are checked, a failed save shows the file's value again, the bundle carries Ninja's licence. Backend messages are still English in the Italian UI |

## Third audit (2026-11-22, before 0.2.0; prepared as 0.1.3)

A read of the launcher's backend by hand and a second independent read-only review by codex-cli (gpt-6.2-astra) of
the tracked files. Each finding was checked in the code before it was changed; severity is ours.

| ID | Finding | Severity | Status |
|---|---|---|---|
| A-36 | Copying a save into a new game folder: a finished save that waited in `save-tx` was copied under its final name, so a copy cut short could be loaded as the newest save, and the error was dropped | High | Fixed — everything is copied into a folder of the attempt's own and renamed into place when it is whole; a failure is reported and tried again at the next start |
| A-37 | The same copy deleted `save/<account>.partial` without knowing who made it | Medium | Fixed — only the attempt's own folder is removed, and one left by a crash only after an hour |
| A-38 | A folder holding only `save-tx/new` or `old` counted as having no save, and a first save that still waited was not taken | Medium | Fixed — the runtime's own rule for what a commit left |
| A-39 | A DLSS file the player picks was read, and then the picked path was verified again: the bytes verified could differ from the bytes installed | Medium | Fixed — the launcher's own copy is what Windows verifies |
| A-40 | Settings written before the first build lost every key the launcher has no row for | Low | Fixed — such keys are carried over as they are |
| A-41 | `tools/release.py` could package an engine bundle staged from uncommitted files, or older than the repository's engine, once the tree was clean | Medium | Fixed — both are refused without `--allow-dirty` |
| A-42 | `aod-nup`: a folder listing could run into the name pool and read names as node ids; `children` and `dir_name` took any index | Medium | Fixed |
| A-43 | Logs were read whole and as UTF-8 for their last lines, the frame rate and the end shown after a failure | Medium | Fixed — the end is read as bytes |
| A-44 | The RecompLauncher check passed below level 3 as long as there was no error, and looked for the wrong folder on Linux | Medium | Fixed |
| A-45 | Opt-in diagnostics looked for Vulkan error names the game never writes: a lost graphics card and a stop for lack of memory were both "unexpected exit" | Medium | Fixed |
| A-46 | The engine bundle shipped libvpx, Vulkan Memory Allocator and Ninja without their licence texts: the toolchain step skipped a licence file it did not find | Medium | Fixed — the texts are there and a missing one stops `toolchain` and `stage` |
| A-47 | Free disk space was looked up by the longest mount point that is a prefix of the path, so `/mnt/games` matched a disk at `/mnt/game` | Low | Fixed — whole folder names |
| A-48 | `aod-cli prepare` said nothing when the built game could not be recorded for the launcher's window | Low | Fixed — it says so; the build still counts |
| A-49 | `tools/menu_texts.py` looked for the menu's texts in a folder that is gone since the engine moved | Low | Fixed |
| A-50 | HDR output has rows in the game's menu only, and the language values `zh-CN` / `zh-TW` the runtime accepts are unknown to the launcher | Low | Fixed — four HDR rows in the catalogue (Picture), so in the launcher and in RecompLauncher; `zh-CN` and `zh-TW` are shown and written as `zh-Hans` and `zh-Hant`. The game started on an HDR10 swapchain on an HDR screen here (600 frames, a clean exit); how the picture looks on it was not judged |
| A-32 | (second audit, checked now) a skipped depth/stencil copy counted as handled | Low | Checked, left as it is — `vk_exec_xfer.c copy_depth_stencil` skips on purpose a copy whose two sides may share memory (Vulkan forbids it), with a warning in the log the first time; the generic copy it would otherwise fall to cannot copy a combined depth/stencil image. Doing it right needs a copy through a temporary image: not done |

## Fourth audit (2026-11-27 and 2026-11-28, before 0.3.6)

A read of the changes since 0.3.5 and of the launcher's backend, the tools and the content guard by hand, with
vulture over the Python of `tools/` and the engine. Each finding was checked in the code before it was changed.

| ID | Finding | Severity | Status |
|---|---|---|---|
| A-51 | The Steam Deck profile (`runtime/cfg.c` DECK, also `device_profile = deck`) asked for a 1280x800 game resolution and 40 FPS, which HWAoI refuses: code 70 at every start unless `output_res` was set | High | Fixed — 1280x720 and the game's own frame rate (PR #38); not run on a Steam Deck |
| A-52 | Every in-app update kept the whole replaced release in a hidden `.aod-update-*` folder (807 MiB for 0.3.5) | Medium | Fixed — the next update removes the folders of updates that went in (PR #38) |
| A-53 | The Simplified Chinese menu text of the frame rate spoke of 90 and 120 FPS | Low | Fixed (PR #38) |
| A-54 | `cli prepare --resolution` with a size the engine does not build for ended with 4 (build failed) instead of 2 (arguments) | Low | Fixed — checked against the catalogue's game resolutions before the build; a test keeps them equal to `compiler/backend.py RESOLUTIONS` |
| A-55 | A game that ended with the menu's Restart (75) within 3 s, so was not started again, was reported as a crash by the opt-in diagnostics | Low | Fixed — no report for 75 |
| A-56 | `runtime/sha256.c` asked for SHA-NI with `__builtin_cpu_supports("sha")`, which clang 18 refuses, so `tests/hwaoi/test_hud_prompts.py` failed to build with a system clang before 19 | Low | Fixed — CPUID leaf 7 / leaf 1 directly |
| A-57 | The content guard refused files under the top's `work/`, `build/`, `generated/` but not under the engine's own (`engine/source/work/` and the others in `engine/source/.gitignore`) | Low | Fixed — both, with a test |
| A-58 | Developer tools of the engine that nothing calls (`tools/check_platform.py`, `hwaoi_probe.py`, `hwaoi_input.py`, `perf_summary.py`, `fetch_fsr_dlls.py`, `dkb_lower_test.cpp`) ship in the bundle every player's setup copies | Low | Checked, left as they are — each is a tool run by hand and documented in its header; they are small next to the bundle |
| A-59 | With DLSS or DLAA, a character the camera turned around got no motion in the upscaler's motion vectors (`temporal_mv.comp` took "stayed on the screen" whenever its error was the smaller, and a character standing in the world while the camera orbits matches both), so DLSS left trails (GitHub #35) | Medium | Fixed — the camera's motion stands wherever last frame's picture confirms it; tested on an RTX 5070 Ti at 2560 × 1440, DLSS Quality, the camera orbiting in the training field |
| A-60 | A texture slot whose own texture was dropped under VRAM pressure followed any live texture at its storage, even one of a format its view cannot read as, and `get_view` then stopped the game with code 70 (RecompLauncher report of 2026-11-27, RTX 3080 Ti, four hours in: BC3 over BC1) | Medium | Fixed — a slot whose view sets a format follows only a texture it can read, else its own is made again from storage; the crash itself was not reproduced |
| A-61 | The launcher's own updater offered and installed updates when RecompLauncher started it (`RECOMPLAUNCHER` set), which RecompLauncher's guide asks to keep off (its issue #653); its setup and Play show no window, so no player met it | Low | Fixed — no update offered and none installed there |
| A-62 | `py tools/release.py notes` without `--out` stopped with UnicodeEncodeError on a Windows console (cp1252: the notes have "→" and "…"), so the 0.3.6 notes needed `-X utf8` | Low | Fixed — the notes are written to stdout as UTF-8, with a test on a cp1252 stream |

## Fifth audit (2026-11-29, before 0.3.7)

The changes since 0.3.6 and the logs players attached to the issues opened since (#43 to #51), read by hand, with
`cargo audit` over both lock files and `pnpm audit`. Each finding was checked in the code or the logs before it was
changed.

| ID | Finding | Severity | Status |
|---|---|---|---|
| A-63 | The launcher started every game with `HWAOI_TRACE=perf` (`game.rs`, since the first commit), and a setting the environment fixes is greyed out in the game's menu, so the performance log could not be turned off (GitHub #43) | Medium | Fixed — no longer in the launch environment; the runtime's own default is `perf` and `off` turns it off, from the game's menu, the launcher or RecompLauncher (catalogue `trace`) |
| A-64 | Every Play and every setup wrote a new `game-*.log`, `launch-*.log` or `prepare-*.log`, and nothing removed them (GitHub #43: over 20 MB a session) | Medium | Fixed — the 10 newest of each kind are kept (`paths::prune_logs`, with a test) |
| A-65 | With the performance log on, the memory and texture lines were written every 60 frames: 40 % of the bytes of #16's log | Low | Fixed — every 600 frames, as the video memory lines; the frame time lines stay every 60 |
| A-66 | The runtime's 64 MiB cap and its rotation of five logs do not apply when the launcher gives the game a file as its stderr (`main.c log_open`), so one session's log has no bound | Low | Open — the volume is a third smaller and the old logs go; a cap there needs the game's output to pass through the launcher, or the runtime to cap a file it was given (tasks) |
| A-67 | `runtime/vk_vma.cpp` included the memory allocator's header without the pragma `vk.h` has: 902 nullability warnings, half of the bytes of the setup's `compiler.log` (#35's) | Low | Fixed |
| A-68 | `runtime/svc.c` redefined the C library's `R_OK` (a mode of `access`) and `runtime/nvn_api_obj.c` the SIMD helpers' `VW`, both warned at every build; `vk_exec_probe.c dr_hex` was never called | Low | Fixed — renamed `SVC_R_OK` and `VIEW_ARG`; `dr_hex` removed. `romfs.c verify_image` is used only without the NUP mode and stays |
| A-69 | The launcher's lock file had cookie 0.18.2 (RUSTSEC-2026-0594) and url 2.5.8 (RUSTSEC-2026-0592) | Low | Fixed — 0.18.3 and 2.5.9. Left: chrono and proc-macro-error unmaintained, glib 0.18 (RUSTSEC-2024-0429), which come with Tauri's GTK 3 stack on Linux. `pnpm audit`: none |
| A-70 | RecompLauncher's developer guide changed (beta 70; GitHub #46, opened by the daily check) | Low | Checked — nothing in the manifest needed a change; `packaging/recomplauncher-guide.txt` names the version read |
| A-71 | *amiibo settings* in the game's title menu ended the game with code 70 (`svc #0x26`, the SDK aborted; the end of GitHub #36's log has the same game frames): the game calls `nn::time::ClaimPeriodicBenefitWithUserSystemClock`, which checks that the SDK's own time service is open, and it never is, because `nn::time::Initialize` is one of the runtime's overrides | High | Fixed — the runtime answers that function too, with the SDK's own arithmetic (its detail function) and the two times it asks the service for; a snapshot now has the type the SDK asks for, which that arithmetic needs |
| A-72 | The thread that records the game's GPU commands called `getenv("HWAOI_RT_TRACE")` at every recorded draw, clear and target change (`nvn_api_cmd.c cmd_rt_trace`, the same line as upstream's): 26.5 % of that thread's samples in a battle on Windows, where getenv walks the whole environment under a lock. That thread sets the frame rate when the game is held by the processor (battle at a 120 target stopped at 65 fps) | Medium | Fixed — the switch is read once. Measured on the maintainer's PC (Core Ultra 7 265K, training field, 1080p DLAA): the thread's work 13.8 → 9.4 ms a frame at 60 fps |
| A-73 | The temporal path (DLSS, DLAA, FSR, frame generation) lost the scene's camera in every frame where a character glows with a ready Sync Strike: the game then makes one draw into the G-buffer's third target, which has the lighting's format and size, and `vk_temporal_pass` took that for another lighting target and dropped the camera read before it (`vk_temporal.c`, in every release since the temporal path). A scene without a camera resets the history, makes no motion vectors and tells frame generation of a cut. The "N without a camera" log line is written only at scenes 1, 300 and every 3600, so nobody saw it. Second: an effect's c3 block bound as 0x100 bytes could give a camera from the lighting block of four frames ago (blocks are bound in steps of 0x100) | Medium | Fixed — a camera already read stays until a lighting draw of another target brings its own, and a camera is read only from a block of at least 0x200 bytes. Measured on the maintainer's PC (training field with the glow, 1080p DLAA, 60 fps): 608 of 1105 scenes without a camera before, 0 of 1117 after; a 140 s story scene 0 of 2889. Frame generation, FSR, Radeon and Linux not run with it yet |
| A-74 | The temporal path's camera test took only a near plane of 64 ± 1 (`vk_temporal.c CAM_NEAR`), and Zelda's special move has a near plane of 10: its shots had no camera (no history, no motion vectors, frame generation told of a cut). In every release since the temporal path; found with an FSR run. FSR was also always given 64 as the near plane | Medium | Fixed — a camera with any near plane between 1 and 1000 is taken and FSR gets its own; the log says when 60 scenes in a row have no camera and when it is back. Measured on the maintainer's PC (A, A, X, Y, A in the field, DLAA): 159, 154 and 157 of about 480 scenes without a camera before, 0 of 812 after. Only Zelda's special move tried |
| A-75 | On Windows the game's end (`win32.c plat_exit`) called ExitProcess, which ends the other threads and then runs every DLL's detach code: `nvngx_dlssg.dll` waits there for a thread of its own that is already gone (ExitProcess > LdrShutdownProcess > nvngx_dlssg > SleepConditionVariableSRW), so after a game with frame generation the process could stay, window gone, holding 7.6 GB of video memory. `rt_fatal` used the C runtime's `_Exit`, which does the same on Windows | Medium | Fixed — `plat_exit` flushes every C stream and calls TerminateProcess, and `rt_fatal` calls `plat_exit(70)`; `tests/hwaoi/test_exit.py` (a DLL that waits in its detach code; fails on the old code). Seen once in eight closes with frame generation on the maintainer's PC; not run again with frame generation after the fix |
| A-76 | About one start in a hundred ended in the early load with code 71, a read of null+0x30 in main+0x162a60: the game's pool allocator main+1adce64 answered null to main+1672e8 (size 0x58) while its 16,000-slot job pool was full for a moment, and the game uses the result at once. The engine's bounded retry (`hwaoi_pool_backpressure.h`) covered the same submitter's first two sites (1668b4, 1669e8) but not this third one | Medium | Fixed — main+1672ec is retried like its sister sites (audited: both free-list locks released, the parent's count already set, the child published after); the first null at any other caller is logged once with its address, and the "recovered" line names its caller. Forced failure there: recovered, the game starts. Thirty normal starts: no crash (at 1 in 100 that alone proves nothing). The other 0x58/0x50/0x70/0x38 callers that use the result at once are not audited |
| A-94 | The in-game menu's small and title type had no Chinese characters: `menu.cpp fonts_up` merged the system font into the rows' type only, so in Simplified Chinese every description, badge, button hint, note and page title was drawn as question marks (found with the pictures of the notes of 0.3.8 in `tests/menu_preview_test.py`, which had no Chinese) | Medium | Fixed — the system font's glyphs are merged into the small type, the page titles' into the title type; the preview takes zh-Hans and its `glyph-check` looks for a glyph for every character of every menu text in every language (zh-Hans only where a system font is found) |

## Sixth audit (2026-12-01, for 0.3.8)

A read by hand of the launcher's backend and window, the engine's runtime warnings, the developer tools and CI, after
the 90/120 FPS work (PR #57) was merged. Each finding was checked in the code before it was changed; `pnpm audit`
found nothing (`cargo audit` was not run this time: the fifth audit's is two days old, and the only change to a
Cargo lock file since is its own fix, A-69). Tests: `cargo clippy --all-targets -D warnings` and `cargo test` in `apps/launcher/src-tauri` (Linux),
`pnpm check` and `pnpm build`, the browser preview of Home, Setup and Controls, `tools/test_*.py`. Nothing here was run
on Windows or with the game. A-90 to A-93 were then done on the maintainer's word, and A-95 to A-97 came from the engine's
tests' first run in CI (`tools/engine_tests.py`: on Linux here, and in CI's Windows and Linux jobs).

| ID | Finding | Severity | Status |
|---|---|---|---|
| A-77 | The launcher read the controllers twice until the first press reached it from SDL: the backend's thread (`gamepad.rs`, `pad-nav` events) and the window's own Gamepad API reading (`nav.ts installWebGamepadNav`), which stayed on until a `pad-nav` event had come (`App.svelte sdlNav`), so the first press could move the focus twice | Low | Fixed — the state says when the backend reads the controllers (`controllers`), and the window's reading stays off then. Codex's review of PR #58 found that the backend counted as reading from the moment SDL 3 loaded, so a failed `SDL_Init` left no reading at all: `controllers` now follows `SDL_Init`'s result on the SDL thread (`Gamepads::reading`, at the start and when the controllers come back from the game), each change reaches the window as a `pads-reading` event, and the launcher's start does not wait for SDL_Init (255 to 300 ms on the maintainer's PC). Not run on Windows with a pad |
| A-78 | Setup's line under the progress bar showed the backend's stage text, which is English (`prepare.rs STAGE_TEXT`), in every language, under a list of the same stages in the player's own | Low | Fixed — the line shows the stage's own label through `tr()`; the stage list's `minutes`, read by nothing, is gone |
| A-79 | Setup's times rounded the seconds after taking the minutes, so 119.6 s read "1 min 60 s" | Low | Fixed — rounded first (the preview shows 125.6 s as "2 min 06 s" and 59.5 s as "1 min 00 s") |
| A-80 | `disk_info` was a synchronous command, so it ran on the main thread, where the disk list and, for a folder on a network drive that does not answer, the walk up to an existing folder hold the window | Low | Fixed — it runs with `spawn_blocking`, like `find_nups`; Setup also drops the answer for a folder chosen before the one shown. `get_state` and `set_game` read a few files of the game folder on the main thread too: not changed |
| A-81 | The Controls page's live test asked for the pad's state every 50 ms without waiting for the last answer, and wrote whatever came back: an answer for the pad shown before could land on the newly chosen one, and slow answers piled up | Low | Fixed — one read at a time, dropped when the pad changed or the page closed; the test restarts only when the pad's id changes |
| A-82 | Three promises of the state store (`state.svelte.ts`, after a build and after the game ended) had no `catch`, so a failed read was an unhandled rejection | Low | Fixed |
| A-83 | The browser preview's sample data (`api.ts`: states, pads, a fake build, NVIDIA answers) was in the desktop program's main script | Low | Fixed — `src/lib/demo.ts`, imported only outside Tauri: a chunk of its own (5.1 kB) that the program never loads; the main script went from 304.3 to 299.5 kB |
| A-84 | Three development packages of the launcher were asked for as `latest` (`@sveltejs/vite-plugin-svelte`, `@tsconfig/svelte`, `svelte-check`), so a `pnpm install` or Dependabot could take a new major version without a word | Low | Fixed — caret ranges of the locked versions (7.3.2, 5.0.9, 4.7.8); the lock file's entries were changed to match, nothing else in it, and `pnpm install --frozen-lockfile` takes it |
| A-85 | On Linux an empty or relative `XDG_DATA_HOME` (or `HOME`) was taken as it was, so the launcher kept its data in the folder it was started from; the XDG specification says to ignore such a value | Low | Fixed — `paths::unix_data_dir`, with a test |
| A-86 | `runtime/simd_fp.h` joins comparisons with `\|` on purpose (its macros serve the scalar and the vector code, and a vector's masks can only be joined so), and `-Wall` warned for each use in every runtime file that includes `cpu.h`: 211 warnings in a compile of the runtime on Linux here, in every setup's `compiler.log` | Low | Fixed — the header turns that one warning off for itself; with A-87, 0 warnings. The Windows count was not taken |
| A-87 | `runtime/nvn_api_cmd.c pack_scan` is called only by the packing thread, which only Windows starts: an unused-function warning in every Linux build | Low | Fixed — the packing thread runs on Linux too now (A-90), so the function is used there |
| A-88 | `tools/smoke_game.py` lost its first `--press`: the engine takes the first command of the input feed as its baseline and never applies it (`input.c feed_apply`, so that a previous run's last command does not replay), and the tool's first command was that press | Low | Fixed — the feed starts with an empty command (sequence 1); checked against `input_feed_accept` with a small C program (the next command's buttons are applied) |
| A-89 | `saves::adopt_for` took the launcher's paths and did not use them | Low | Fixed — removed |
| A-90 | Packing idle recording copies (0.4 to 1.4 GiB measured on Windows, `nvn_api_cmd.c`) runs only on Windows: a Linux PC or a Steam Deck, with less memory, keeps every copy whole | Medium | Fixed — on Linux too: the platform's own thread; a copy's pages dropped with the protection first (`nvn_copy_codec.c nvn_pack_pages_drop`), so that at `vm.max_map_count` the drop fails and the copy stays whole and in use, where dropping the contents first would have lost them; and these copies take at most an eighth of that limit's mappings. `tests/hwaoi/test_copy_pack_pages.py` (Linux, in CI) checks the budget, the drop and restore, and a drop at the limit (it fails with the old order). Not run in the game on Linux: no Linux PC or Steam Deck here, so the memory it saves there is not measured |
| A-91 | About 55 of the engine's 78 tests skip on Linux and in CI: they look for the toolchain at `F:\llvm-mingw` or need Windows | Low | Fixed — `tests/hwaoi/aod_toolchain.py` finds the compiler, deps, Ninja and zlib (variable, upstream's F: place, then `.cache/toolchain/windows`), `tools/engine_tests.py` runs every test with a summary, and CI runs it on Windows (`windows-engine`) and Linux (`engine-tests`). Their first run on Windows found A-95 and A-96 |
| A-92 | The launcher's update check could send the token of the GitHub CLI signed in on the player's PC (`update.rs existing_github_token`: `GH_TOKEN`, `GITHUB_TOKEN`, `gh auth token`) to GitHub's API, after GitHub had refused the request without one (401, 403, 404 or 429); the repository and its releases are public and need none | Low | Fixed — removed, on the maintainer's word: the check and the download never look for or send a login; at GitHub's limit (403 or 429) the launcher says to try again in an hour, in the player's language |
| A-93 | Smaller ones: the launcher's fonts are TTF files (Inter 877 kB, Cinzel 125 kB); the README shows the 1.4 MB `docs/assets/icon.png` at 160 px; `docs/assets/icon.svg` is an older drawing that nothing uses; the Cargo lock file has three versions of `libloading` (0.7, 0.8, 0.9); `dlss_status` reads the GPU list through Vulkan at each call | Low | Fixed — the fonts are lossless WOFF2 of the same files (350 kB and 48 kB, every glyph and axis kept: tables compared; the program, whose files Tauri already packs with Brotli at quality 9, is about 70 kB smaller for it, the repository's tree 604 kB); the README shows the launcher's own 256 px copy (106 kB); `icon.svg` removed; `libloading` 0.8 as `ash` 0.38 takes it (0.9 gone, Dependabot told to leave it); the GPU list is read once per run. The 1024 px masters stay as they are |
| A-95 | `compiler/cache.py synchronize` placed the backup of a replaced file by the output folder as it was named, though the file's own path is the real one: through a link or a short Windows name (`RUNNER~1`) it stopped with a ValueError. The build passes a resolved folder, so no setup was hit; the function's two tests failed on CI's Windows runner | Low | Fixed — by the folder's real path, with a test through a link |
| A-96 | Eight engine tests had fallen behind the runtime and failed wherever they ran, since nothing ran them: their fixtures lacked the draw crumbs' functions (`test_gpu_quads`, `test_gpu_quads_scope`), `vk_temporal_sharpens` (`test_scene_sharpness_hook`), `cfg_value` (`test_scene_sharpness_recorder_gpu`), SDL's `SDL_QuitSubSystem` (`test_audout`), and took `sampled_format_compatible` from `vk_exec_draw.c`, now `vk_sampled_format_compatible` in `vk.h` (`test_srgb_image_view`, `test_rgba8_compare`, `test_sampled_format_gpu`). Three others counted on upstream's PC: they called upstream's `windres` at F: (`test_build_speed`), compiled without Vulkan's headers (`test_amd_recorder_default`) or set `VK_LAYER_PATH` to F: even where the Vulkan SDK's layer is installed (`test_vertex_cache_gpu`) | Low | Fixed — each fixture cross-compiled for Windows here with its missing symbols listed; `test_srgb_image_view`, `test_rgba8_compare` and `test_scene_sharpness_hook` also built and run on Linux, every case as expected; the rest is checked by CI's Windows job |
| A-97 | CI's runners have no GPU: the six tests that draw with Vulkan cannot run there (two of them also need `glslangValidator`, looked for at F: only) | Low | Open — they skip when their fixture cannot create a Vulkan instance and say so (`aod_toolchain.skip_without_vulkan`), and fail for any other reason. Fixed in the seventh audit: they build on Linux too and CI's Linux job runs them on lavapipe (A-97 below) |

## Seventh audit (2026-12-02, after 0.3.8)

The maintainer asked on 2026-12-01 for everything to be checked again: reports, bugs, dead code, tests and CI. Each
finding below was checked in the code before it was changed. Tests run in the cloud on Linux: `cargo clippy
--all-targets -D warnings` and `cargo test` in `apps/launcher/src-tauri` and `crates/aod-nup`, `pnpm check`,
`tools/test_release_guards.py` (25 tests, 6 of them new), `tools/engine_tests.py` (80 files: 55 passed, 25 skipped,
0 failed, the six GPU tests among the passed, on Mesa's lavapipe 25.2.8 with the Khronos validation layer 1.3.275),
`ruff check --select F` over the repository's own Python (one finding left on purpose, A-101). The runtime's changed files were compiled on Linux
with `-Wall -Wextra`. Nothing here was run on Windows or with the game.

| ID | Finding | Severity | Status |
|---|---|---|---|
| A-97 | (from the sixth audit) CI's runners have no GPU, so the six tests that draw with Vulkan never ran there; they also built only with the Windows toolchain, and two looked for `glslangValidator` at F: only | Low | Fixed — `aod_toolchain` gives them the compiler, headers, loader and glslang of the system they run on (`GPU_CC`, `GPU_DEPS`, `VULKAN_LIBS`, `GLSLANG`, `gpu_fixtures`) and the thread, event and clock calls of the recorder for Windows and for Linux (`GPU_SHIM_HEAD`, `GPU_SHIM_THREADS`, which replace two copies of the Windows ones). CI's Linux job installs lavapipe, the validation layers, VMA and glslang and sets `AOD_REQUIRE_VULKAN=1`, so a GPU test that cannot build or finds no device fails there instead of skipping. On Windows they behave as before |
| A-98 | `LAZY_HEAP=1` (catalogue *Memory on demand*, *On*) stopped the game at its start with code 70 on Linux (`memory.c`: `rt_fatal("memory: LAZY_HEAP is currently Windows-only")`), from a choice the launcher and RecompLauncher offer on every system | Medium | Fixed — on Linux the heap is `MAP_NORESERVE` memory that the kernel backs at its first touch anyway, so every value behaves as 0 and auto already did, and a value other than auto is logged once |
| A-99 | `tools/engine.py fetch` gave up at the first failed download: CI runs 46555681313 and 46557379360 (2026-12-01) stopped at HTTP 618 "jwt:expired" from GitHub's release CDN for `ninja-win.zip`, and passed when started again | Low | Fixed — up to four attempts from a fresh request with a growing wait, a cut `.part` file resumed with a range, a file that is not the pinned one downloaded again from the start and never kept; 404 stops at once. `FetchTests` in `tools/test_release_guards.py` |
| A-100 | `runtime/ipc.c`'s `--probe-ipc` checks read the reply of a call that had failed (`Reply r;` left uninitialised, then `r.result` and `r.nmove` read by `CHECK`) | Low | Fixed — zeroed. Only the probe, never the game |
| A-101 | Unused imports in eleven engine Python files (`recomp/lifter.py` and ten tests), an unused variable in `pack_shader_cache_test`, an f-string without a field in `tools/build_shaders.py` (ruff `F`) | Low | Fixed — removed; `recomp/lifter.py`'s unused `o0` field stays, as a part of the instruction's decoded layout |
| A-102 | `test_gpu_quads`'s fixture wrote the second set of draw arguments (bytes 40..55) over the first set's (36..51) with `vkCmdUpdateBuffer` right after the first conversion's dispatch had read them, with no barrier between: a write after read, which the synchronization validation reports on lavapipe; nothing but the order the GPU happened to run the work in kept the test green | Low | Fixed — an execution barrier from the compute shader to the transfer before the second update. Only the test |
| A-103 | `runtime/nvn2_lower.cpp` rewrites every 16-aligned word of c1 below the program's length as a BRX jump-table entry when a stage has a BRX, so a constant that happens to look like one would change (the code says so: "ponytail") | Low | Fixed (2026-12-03) — each BRX's table is taken from the `LDC.32 c[0x1][k * 4 + base]` that loads its target and the `IMNMX` bound of k (SHF.L by 2 or IMAD.SHL by 4 between them), as Ryujinx's `Decoder.FindBrxTargetRange` does on Maxwell code, and only those words are rewritten; a table word that is no instruction offset, a target from further away or from a uniform register keeps the old rule. The row's earlier note was wrong about the light shaders: their zeros after the table were rewritten too (to 0x50), as cs e697777647454fab's. Census on the maintainer's PC: the game's 101,235 stages lower as before (95,660 / 5,575, the same failures); 34,810 have a BRX, 13,379 of them now keep c1 words the old rule changed, and all 13,379 translate byte-identically with the old and the new c1, so no shader of this game read those words. `tests/hwaoi/test_brx_jump_table.py` (hand-assembled stages; 3 of 10 checks fail on the old file) |
| A-104 | 48 of the engine's 79 test files needed the Windows toolchain (`aod_toolchain.CLANG`, `os.name == "nt"`), though many build only C and could run on Linux the way the GPU tests now do | Low | Partly fixed — 23 of them take the host's compiler and headers now (`GPU_CC`, `GPU_DEPS`, which are the Windows toolchain on Windows) and pass on Linux: `tools/engine_tests.py` there went from 32 to 55 of 80 files. On 2026-12-03 eight more (control_memory, copy_within_one_image, depth_stencil_copy, hwaoi_rate, image_binding_diag, ipc_domain, irbank_request, kernel_lock_wait_index: their fixtures' Windows calls got POSIX twins, `aod_toolchain.PLATFORM_C`, `platform_include`, `LIBM`) and the three translator tests (CI builds the translator now, `AOD_REQUIRE_XLATE`): 68 of 86 there. Left: profile_ip_only and save_capacity, which test win32.c's own sampler and space reader (Windows only by what they test); mirror_commit_budget, pool_backpressure, pool_diag and reclaim_queue (the VRAM pool, under rework for #74); and the ones that need files or libraries CI does not have (SDL3, libopus, a zlib DLL, zstd, an F: compiler) |
| A-105 | After a lost device the completion thread ran the callbacks of submissions the GPU never finished (`runtime/vk_sync.c` `completion_main` ignored `vkGetSemaphoreCounterValue`'s result and only clamped its value to the newest submission, and the spec lets `vkWaitSemaphores` answer `VK_SUCCESS` once the device is lost). The logs of GitHub #16 (RX 9070 XT, 0.3.8) and #64 (RTX 5060 Ti, three of five crashes) show nine "GPU QUADS indirect conversion not written" lines right before each lost device and never in play: those draws' conversions never ran. The same callbacks also write GPU results into guest memory (reports, events, readbacks) | Low | Fixed — only `vk_sync_submit_record` signals the timeline, with `issued + 1`, so a failed read or a value past the newest value handed out stops the game there with the device report and the value read, before any callback. `tests/hwaoi/test_completion_device_lost.py` runs the function itself against stubs (5 tests; 3 fail on the old loop). What the drivers answered in those logs is not known; the next log will say. The hangs themselves (#16: fs a67d1ff3b1c48393; #64: cs e697777647454fab) are not touched by this |
| A-106 | Without `sbuf_align` in a job (AMD's drivers and RADV report a storage alignment of 4) the runtime binds every storage buffer at its exact guest address (`vk_exec_draw.c` `ssbo_info`, lead 0), but `tools/xlate/Program.cs` answered Ryujinx's default alignment of 16 and Ryujinx's multi-target path (`GlobalToStorage.cs` `TryGenerateMultiTargetStorageOp`) rounds the base down by it for every draw: a buffer whose base is not 16-aligned would be read 4 to 12 bytes too far. Found while following Kirby Air Riders Recomp 0.2.4's storage alignment fix on NVIDIA (GitHub #64's lead); NVIDIA's inline, multi-target and guarded paths already add the lead | Low | Fixed — the accessor answers 1 without `sbuf_align` (patch 0003's context follows). `test_legacy_paths_round_only_for_an_aligning_host` loads through two candidate bases (`two_base_bytes`), passes on the new translator and fails on the old one. A census on the maintainer's PC: 93,684 of the game's 93,685 graphics stages translate byte-identically with the old and the new translator without `sbuf_align` (one, `ba831c9e5086d56a_vs`, fails with both: "Invalid shader stage 14"), the 1,970 compute stages take the guarded path, and the NVIDIA SPIR-V is identical: no shader of this game takes the path, so #16, #55 and #64's shaders are not touched |
| A-107 | `imgui_impl_vulkan.cpp` `CreateOrResizeBuffer` freed the old buffer's memory first and kept its handle when `vkCreateBuffer`, `vkAllocateMemory` or `vkBindBufferMemory` failed, and `RenderDrawData` then mapped it; `menu.cpp` set no `CheckVkResultFn`, so nothing saw the failure. GitHub #71 (RX 6750 XT, video memory at its budget) ends with an access violation in AMD's driver right after that `vkMapMemory` as the menu opens | Medium | Fixed — the function clears the handles and the size and returns false on any failure, `RenderDrawData` draws nothing that frame (also when a map fails), and the menu logs the first eight failed calls. Checked on the maintainer's PC: `menu_preview_test.py` 68 passed, the menu opened and closed seven times in a real game with no failure logged; the failure branch itself was not forced and no Radeon was run |

## Eighth audit (2026-12-03, after 0.3.9)

The maintainer asked for a deep audit with small fixes, each round judged by a second model that sees only public
sources, the diff and sanitized results: Codex in a sandbox for rounds 1 to 3, then (the maintainer's choice) Claude in a
separate process with no memory of the builder's session, held to that folder by permission rules. Each finding below
was checked in the code before it was changed, and each fix has a test that fails on 0.3.9's code (or on the earlier
round's) and passes after, unless its row says it has none. Run on Windows with the project's toolchain.

| ID | Finding | Severity | Status |
|---|---|---|---|
| A-108 | `imgui_impl_vulkan.cpp` `ImGui_ImplVulkan_CreateFontsTexture` checked no result and always answered true: a failed `vkCreateImage`, `vkAllocateMemory` (device-local, the font atlas), bind, view, descriptor set, upload buffer, map, submit or wait went on with the handles the failed call left (the map's `memcpy` into a null pointer, then a bind and a draw with an undefined image). `ImGui_ImplVulkan_AddTexture` wrote into the set a failed allocation left `VK_NULL_HANDLE`, and `ImGui_ImplVulkan_CreateDeviceObjects` / `Init` checked nothing either. A-107 (0.3.9) covered only the per-frame vertex and index buffers. The menu uploads its letters the first time it draws (its first open, or the first frame with the frame rate overlay) and again when the swapchain's height changes, which is when GitHub #71's video memory was full. The log posted on #71 on 2026-12-03 as from the newest build is the same 0.3.8 log as before (all 603 lines, no `window` field in its `resolution:` line), so it does not show A-107 failing | Medium | Fixed — every result checked; a failure destroys what was made, clears the handles and answers false; `Init` undoes itself so a later one can try again; `RenderDrawData` skips a command without a texture and draws nothing when its flush fails; a wait that fails with the device alive destroys nothing (the upload's buffer is kept until a later wait succeeds, a rebuild of the letters is not tried); `menu.cpp` closes a menu whose set-up failed, opens it again by itself after 2 s (a player's opening always, an automatic one for the first eight failures in a row; the menu key pressed once keeps that opening and pressed again cancels it, A-121; round 6 removed the opening by itself, A-124; all under the open lock with the player's toggle), checks the wait before a format change and hands a lost device to `vk_device_fault_report`. `tests/hwaoi/test_imgui_vulkan_faults.py` with `imgui_vulkan_fault_fixture.cpp` (a fake device that fails each call in turn, with the result chosen, keeps what submitted work and the two frames in flight use, and reports any use or destruction of a dead, never-made or busy object, and any object left): 7 tests, 37 failing cases on 0.3.9's back end, none after. Not run on a Radeon |
| A-109 | `tools/engine.py stage` packed whatever translator was in `engine/source/work/build/hwaoi196608/xlate-*` and `status` called it ok, whatever sources it was built from. On the maintainer's PC (2026-12-03) it was a build of 2026-11-21: patch 0003 and `tools/xlate` as they were before 0.3.9 (6d33ac1), so local developer builds and their shader tests ran an older translator than the release (CI builds its own, so players were not affected). `test_irbank_translator.py` failed on that PC for this reason | Low | Fixed — `translator_stale()` compares the digests `build_xlate_hwaoi.py` records in `build-report.json` (its own source, the smoke and probe sources, each extra patch, and `build_xlate.py`'s identity of `tools/xlate` and `tools/vendor/ryujinx`) with the sources; `stage` stops before it removes anything and names what changed, `status` says `stale: ...`. A translator without a complete build report (missing, cut short, not `pass`) is stale as well: the builder copies the program before it writes the report. `test_release_guards.py` gains a test that fails on 0.3.9's `engine.py` |
| A-110 | `gfx_present.c`: a swapchain whose successor could not be made stayed the current one, though Vulkan retires it anyway, and the next present acquired from it; the swapchain's per-image semaphores and views were used though their creation could fail (an undefined semaphore in the submit, a view left null and the menu left out of that image for good); a failed present submit left its slot's fence reset and never signalled again (every frame on that slot then waited 5 s and was skipped, for the rest of the session) and its acquire semaphore signalled and never waited; a capture was kept after a failed wait; the sRGB copy's image allocation ended the game (`rt_fatal`); the start's pool, command buffers, fences and semaphores were not checked. Found by the round 1 judge of this audit, by reading; not seen in a player's log | Medium | Fixed — the retired swapchain and its images go and the next present makes a new one; an image without its semaphore or view makes the swapchain again; a failed submit is followed by an empty batch that waits the semaphore and signals the fence (new ones when that fails too) and a new swapchain; a capture is kept only after its wait; the sRGB copy that cannot be allocated leaves that frame's source as it is; the start stops with a message. Round 2 of the review added: the wait before a new swapchain is checked (a failed one keeps the old swapchain), the start's objects stop the game with a message, the fence reset and the command buffer's begin and end are checked, a failed queue present makes the swapchain again, an acquired index beyond the arrays is skipped, and every given-up frame goes through one path (`abandon_frame`: empty batch, the sRGB copy's layout and the thumbnail put back, a replaced semaphore kept until teardown); a capture is readable only after its own fence. A teardown after a failed device wait: A-114. `TOTK_PRESENT_FAIL=<swapchain|begin|end|submit|present>@<frame>` makes one of them fail in a real run: each recovered (1200 frames in about 30 s, no timeout, no validation error); without the fixes a failed submit stopped the picture (360 frames in 301 s) and a failed swapchain gave VUID-vkAcquireNextImageKHR-swapchain-01285. Not run on a Radeon or with a real shortage |
| A-111 | `menu.cpp` `menu_scale` took at least 720 lines' worth at the screen's DPI for legibility, even beyond the window's own height: a 1280x720 window at 200 % (DPI 192) got the scale of 1440 lines and the side bar's tabs ran under the version line (seen in a smoke run's menu shot on the maintainer's laptop screen) | Low | Fixed — the scale is capped at the window's height laid out as 720 lines; the menu logs when its tabs run under the version line and `menu_preview_test.py` fails on that line and gains 1280x720 sets at DPI 192: 4 of them fail with 0.3.9's scale, all 72 pass now |
| A-112 | `prepare.rs` `set_aside_early_files` moved the saves and logs found in an unbuilt game folder into `game.kept`, then saved the pending settings and removed the early `hwaoi.ini`; when one of those later steps failed, the error went up before the guard that puts them back was made, and they stayed in `game.kept`, away from the place the game and RecompLauncher's backups read | Low | Fixed — a guard inside the function puts them back on any later failure. `a_failure_after_the_move_puts_saves_and_logs_back` (Windows: the early file held open without delete sharing) fails without it and passes |
| A-113 | `vk_device.c` `vk_device_fault_report`: when an allocation for the fault details failed after the counts were read, the loops over the address and vendor infos read the null arrays (a crash while reporting a lost device, now also reached from the menu) | Low | Fixed — the counts alone are logged then. No test runs this branch (round 5 of the judged audit; the tests that link its neighbours stub the function out) |
| A-114 | `gfx_present.c` `gfx_window_release_vk` and `vk_device.c` `destroy_all` destroyed the window's, the menu's and every other Vulkan object after the shutdown's `vkDeviceWaitIdle` whatever it answered: after a wait that ran out of memory the GPU may still use them (the fault fixture: 6 objects destroyed in use). Now such a wait leaves every object, the device and the instance to the process's end (`vk_device_keep_objects`); a lost device's objects still go. The game itself never takes this path: it ends with `plat_exit` (TerminateProcess, `_exit` on Linux) without `vk_shutdown`, as a `TOTK_PRESENT_FAIL=shutdown@1` run showed (the hook never fired); the probes do. Fixture test. | Low | Fixed — 0.4.0 |
| A-115 | `gfx_present.c`, round 3 of the judged audit: a failed `vkResetFences` after an acquire ended the game (`rt_fatal`); the surface format and present mode queries were read whatever they answered; after a frame given up, a swapchain that could not be made again was acquired from again; the semaphores of given-up frames were kept to the end, and the 17th such frame ended the game; arrays of 16 left a 17th swapchain image out and made the swapchain again at each acquire of it; the capture's copy had no host-read dependency and a thumbnail was handed out after a failed invalidation. Now: a new fence (or the frame given up without one), checked queries, no acquire while given-up images are held, spent semaphores destroyed at each new swapchain made after the device was idle, arrays of the swapchain's own count, a TRANSFER_WRITE to HOST_READ barrier and no thumbnail on a failed invalidation. `TOTK_PRESENT_FAIL` kinds reset, resetall, double and shutdown, with a count (`x<n>`). | Medium | Fixed — 0.4.0 |
| A-116 | The menu could take the player's input while nothing of it was drawn: the ImGui back end drew nothing when its frame buffers failed and the HDR target's absence skipped the menu, but `menu.cpp` never knew. Now `ImGui_ImplVulkan_RenderDrawDataFailed` and `menu_overlay_not_drawn` count such frames, and three in a row close the menu for a later try (the game gets its input back), as a failed set-up does (GitHub #71). Fixture tests, `menu_preview` scenario `menu-draw-retry` (`TOTK_MENU_DRAW_FAIL=3`). | Medium | Fixed — 0.4.0 |
| A-117 | `prepare.rs` wrote the ready marker and the `done` event before the saves put aside went back, so a save that could not go back stayed in `game.kept` behind an exit 0; and a set-aside step that failed after saving the pending settings left that folder's early settings in them for the next setup of any game folder. Now the saves go back before the marker (a failure is exit 4 with their place), and the pending settings get back their bytes from before the step. Windows tests (the pending one fails without the fix). | Medium | Fixed — 0.4.0 |
| A-118 | `tools/engine.py translator_stale` (A-109) skipped every field its report lacked, never compared the deployed files, and stopped `stage` with a trace on a report that was not an object: a report with the patch list alone passed whatever the builder was, and a changed, removed or added DLL passed. Now every field must be there, a missing source is stale, and the folder must hold exactly the files the report hashed. Test with a complete made-up build. | Low | Fixed — 0.4.0 |
| A-119 | GitHub #35 (DLSS trails): `temporal_mv.comp` marks a pixel whose last-frame surface was another one (a character that just left it) and sends its motion four picture sizes outside the picture so the upscaler drops that history (`TEMPORAL_DROP`). FSR takes it so; DLSS does not: it darkens those pixels (the edge-pixel cause first written here was disproved in round 5, below). In the cave of the first mission (2560x1440, DLSS Quality, SDR), with the camera turning around Zelda, the background she uncovered showed 3 to 4 dark copies of her outline in every run with it (3 runs) and none without it (2 runs); FSR 3.1 with it was clean. Now `vk_temporal.c` leaves it off with DLSS (`TOTK_TEMPORAL_DROP=1` still forces it): the fixed build's runs in the same scene showed no copy. The reporter's own scene (the first scene of a new game) was not reached here. Frame times there without the test's screenshots: 16.7 ms mean, 18 to 22 ms at most. Round 4 of the judged audit: 0.3.6's dark scene (a running character in the dark) run again in the same cave, Zelda running forward and then sideways with the camera following, DLSS Quality and DLAA, the new default against 0.3.9's drop (`TOTK_TEMPORAL_DROP=1`): running forward she stayed solid in all six runs (0.3.6's own motion for characters holds); moving sideways, copies of her outline with the drop in 2 of 3 runs (DLSS and DLAA; the third run's shots did not catch her moving sideways), none without it in 3 of 3. `tests/hwaoi/test_temporal_mv_gpu.py` runs the shipped shader with `vk_temporal.c`'s choice on the local GPU: with DLSS no motion for the upscaler leaves the picture and the history mask still marks the uncovered pixels; 0.3.9's choice fails it. Frame generation takes the plain motion either way. Round 5: `TOTK_TEMPORAL_EDGE_MARK=1` (a test knob) paints the outermost 4 pixels of DLSS's colour input magenta: in the cave with the camera turning around Zelda, the copies the drop leaves stayed dark in 2 of 2 runs with it (none without it, 1 run), while the area the turn brings in at the left or right edge took magenta in every run, as at any edge. So the copies do not come from the picture's edge; the fix rests on the A/B over rounds 3 to 5 (copies in 7 of 8 runs with the drop, the eighth's shots catching no move; none in 8 runs without it; DLSS and DLAA), not on a known mechanism inside DLSS. Round 6: the reporter's own scene reached (a new game's first scene, the camera circling Zelda, 2560x1440, DLSS Quality, SDR): thin copies of her outline with the drop in 2 of 2 runs, none without it in 2 of 2 | Medium | Fixed — 0.4.0 |
| A-120 | `gfx_present.c` `gfx_window_release_vk` destroyed `abandon_frame`'s spent semaphores before the swapchain of their acquires: after a frame given up just before the release, one whose acquire was never waited for went while its swapchain was still there (the rule `reclaim_spent` keeps everywhere else). Found by the round's new test of the present path, `tests/hwaoi/test_present_faults.py`: the real `gfx_present.c` linked against a fake device that keeps Vulkan's rules for binary semaphores, fences, command buffers and a swapchain's images, each call failed once, in streaks and for good (6 tests; 0.3.9's file fails 6 of its checks: a fence nothing signals waited for 5 s a frame, a fence submitted unreset, an acquire with every image held, recording without a begin, a submit without an end, fences destroyed in use at the release). The game itself ends with `plat_exit` and never runs the release | Low | Fixed — 0.4.0 |
| A-121 | The in-game menu: the menu key pressed while a menu that closed for a later try waited to open again cancelled that opening (nothing on screen, and a second press was needed); and with only the frame rate overlay on, three undrawn frames logged "closed, tried again in 2 s" for a menu that was not open and counted toward the menu's closes. Now a press keeps the opening due, and the overlay has its own count and line. `menu_preview_test.py` scenarios `menu-retry-press` and `overlay-draw-retry` fail on the earlier `menu.cpp` and pass now. Round 5: a second press before the opening cancels it (a player who went back to the game could not stop it); `menu-retry-press-twice` fails on round 4's `menu.cpp`. Round 6 removed the opening by itself and the press count with it (A-124) | Low | Fixed — 0.4.0 |
| A-122 | `prepare.rs`: saves a setup could not put back (A-117) waited beside the folder until the next setup reached its end. Now a folder the engine has built into takes them back at the start of the next setup, before the engine runs (`put_back_into_built_folder`, Rust test), and the message says that they are safe where they are | Low | Fixed — 0.4.0 |
| A-123 | `gfx_present.c`, round 5 of the judged audit: a frame given up whose recovery was refused too (no new semaphore for its slot, or a reset fence whose empty batch failed with no new fence) still ended the game (`rt_fatal`), though 0.4.0's notes said refused frames no longer do; a refusal that lasted waited for the device and made a new swapchain at every frame and logged two lines a frame; and a frame the menu had laid out that was then given up was not told to the menu (it could stay open over frames that never showed). Now the slot keeps its fence (reset, nothing to wait for) or its semaphore and its next frame finishes with it first (a batch that waits it, then a wait for the queue); after eight frames given up in a row a new swapchain is tried every 30th present; each failure line is logged its first eight times and then every 600th; and a given-up frame the menu laid out counts as one it could not draw. `test_present_faults.py` (8 tests, the menu open and closed, several failures at once): round 4's `gfx_present.c` ends with exit 70 in the four cases of a refused recovery, makes 118 swapchains in 120 frames of a refusal that lasts, logs 118 lines, and leaves the menu untold | Low | Fixed — 0.4.0 |
| A-124 | The in-game menu that could not be shown (video memory full, #71) closed and then opened again by itself about two seconds later, over live play, taking every control, and nothing told the player in between; a press meanwhile kept or cancelled that opening by a count nobody could see; and it came back on the tab that had failed (round 6 of the judged audit, the UI lens). Now it closes and stays closed, the game keeps its input, the window's title says the menu could not open and that the menu key tries again (`gfx_window_note`, both window back ends: no video memory needed), the next press tries at once (no 2 s wait) and opens on the first tab; the title is the game's name again once the menu opens. `menu_preview_test.py` scenarios `menu-setup-retry`, `menu-draw-retry`, `menu-press-retries-at-once` fail on round 5's `menu.cpp` and pass now (the preview's stub logs the title note). The title is not seen in borderless fullscreen, where the taskbar shows it | Low | Fixed — 0.4.0 |
| A-125 | The launcher: the setup's "saves could not go back" error (A-117) reached the Setup page in English inside an Italian or Chinese launcher, named "the setup" where the button says "Continue the build", and marked the stage it came at as failed though the game was built; the System page showed an empty "Anonymous diagnostics" card saying the service was missing and that it could be turned off "in System"; the status bar ran the pad's name into its battery ("Controller· 80%"); the setup's "only read" line had a lightning icon. Now the event carries a code and the folder (`prepare.rs` `Event.code`, `path`), the page words it in the player's language with every stage done, the card shows only with the service, the bar keeps its space, and the line has the file icon | Low | Fixed — 0.4.0 |
| A-126 | The in-game menu set itself up (pipeline, font atlas, its frames' buffers) at its first opening, which under #71's full video memory is exactly when nothing new can be made; and the title note of A-124 is not seen in borderless fullscreen, said "the menu key" to pad players, stated the memory as full where the code only guesses, said "could not open" for a menu that had been on screen, and a frame of the frame rate overlay used up "open on the first tab" (round 7 of the judged audit). Now the menu sets itself up once the game shows its pictures (from its 120th frame, `menu.cpp warm_up`, 89 ms in the preview) and every frame's vertex and index buffers are reserved then (`ImGui_ImplVulkan_ReserveFrameBuffers`, 1 MiB and 512 KiB, host-visible); the note puts the keys first ("Esc, F1 or - and +"), says the memory "may be full" and what frees some, has a second text for a menu that closed after it was seen (`UI_MENU_CLOSED_UNDRAWN`, en/ru/it/zh), and the taskbar button flashes (`FlashWindowEx` / `SDL_FlashWindow`); the first tab is kept for the next real opening. `menu_preview_test.py`: `menu-ready-early` and `menu-first-tab-after-failure` (new commands `fail-draws`, `expect-tab`) fail on round 6's `menu.cpp` (no early set-up; "expect-tab: expected 0, got 3") and pass now. A new window size still makes a new font atlas at the next opening | Low | Fixed — 0.4.0 |
| A-127 | `gfx_present.c encoded_source` (an sRGB game picture is copied per frame slot): with one slot's copy image made and the other refused under full video memory, frames went out alternately corrected and not, the colours changing at every frame for as long as memory stayed full. Now a refusal holds every frame on the uncorrected source for 120 presents and no slot copies until every slot has its image again. `test_present_faults.py test_a_refused_srgb_copy_keeps_the_colours_steady` (the fixture's `SRGB=1`, `vmaCreateImage` failed twice in three calls: "C" then dots then "C" only; the code without the change: "C.C.") | Low | Fixed — 0.4.0 |
| A-128 | The launcher: a setup whose build finished but whose saves could not go back showed a red bar and an empty caption over all-done stages; Home's quick settings repeated the game resolution's six-line video memory advice above the fold. Now that state is amber with its own caption ("Built: the saves wait to go back", it and zh) and an amber box, and Home shows each quick setting with its help's first sentence and no tip (`SettingRow brief`; the full text stays on the setting's page) | Low | Fixed — 0.4.0 |
| A-129 | The in-game menu, round 8 of the judged audit: A-126's early set-up ran only with the frame rate overlay off; a new window size waited for the menu's next opening to make its font atlas again, and with HDR on the menu's own picture was still made at its first opening; in borderless fullscreen a menu that could not open showed the player nothing; the Russian title note was cut at the 192-byte note buffer in the middle of what to press, and every language named "- and +", the Nintendo names, before saying what happened. Now `menu.cpp warm_up` runs whatever the overlay shows and makes the font atlas again once a new size has stayed for 60 frames with the menu closed; `gfx_present.c` makes the HDR target ahead (`vk_hdr_ui_prepare`, once per swapchain size from the 120th frame; `TOTK_MENU_EARLY=0` leaves both to the opening); a menu that could not be shown draws a one-line notice at the top of the picture for 3 s with what the early set-up made (`notice_draw`, no new memory); the notes say what happened first, then "Esc, F1 or the controller's two middle buttons together" (Minus and Plus on every pad family, `input.c input_menu_gate`), in en/ru/it/zh, and the note and title buffers are 512 and 640 bytes. `menu_preview_test.py`: `menu-ready-early-overlay`, `menu-fonts-after-resize` and `menu-notice-in-picture` fail on round 7's `menu.cpp` and pass now; `tests/hwaoi/test_window_note.py` fails on round 7's buffers (Russian note 262 bytes in 192) and passes now. Not tried on a card whose memory is really full | Low | Fixed — 0.4.0 |
| A-130 | The launcher's setup page, with the game built and the saves waiting to go back (A-128): the heading still said "Building", the time line showed a time left, the bar kept the last percentage and its moving sheen. Now the heading is "Built" (it, zh), the time line is hidden, the bar is full and still (`ProgressBar .warn::after`), and the demo data has the state (`?prepare=saves`). The in-game menu's option list, when it goes on below, fades its last visible row into the panel instead of cutting it mid-glyph at the description panel (`option_rows.cpp opt_end`; seen at 1280x720 at 200 %) | Low | Fixed — 0.4.0 |
| A-131 | The in-game menu, round 9 of the judged audit (GitHub #71): `imgui_impl_vulkan.cpp CreateFontsTexture` destroyed the font texture in use before making the new one, so a rebuild at a new window size that failed under full video memory left the menu with no letters, and `ImGui_ImplVulkan_NewFrame` then tried a new texture at every frame (a queue wait each time); A-129's rebuild after a resize ran during play (91 ms on the present thread); the notice was drawn only with an atlas of the current size (none after a resize), a notice frame that failed counted as the frame rate overlay's failures, its 28 words stayed 3 s, named every device's keys, came in the game's language rather than the menu's and could cover the full overlay; the window title's note stayed for the rest of the run. Now the backend makes the new texture beside the one in use and swaps them only after the upload's wait (a pending upload's texture waits apart, `PendingTexture`), and `menu.cpp fonts_up` builds a new `ImFontAtlas` beside the one in use and keeps the old one (drawn at the new size through `FontGlobalScale`) when the upload fails, trying again 30 s later; no rebuild during play, only at an opening; the notice draws with any atlas, ends at once if its own frame fails (logged, not the overlay's), is two short lines for 8 s in the menu's language with the keys of the device in use (Esc or F1, or the pad's Minus + Plus names from `binds_pad_hint`), left of the frame rate overlay; the title's note goes 30 s after the last failure and flashes at each. Tests: `test_imgui_vulkan_faults.py test_a_failed_rebuild_keeps_the_texture_in_use` (fixture scenario `rebuild-keep`; round 8's backend fails 6 of its cases: no draw after the rebuild, a texture tried again at every frame); `menu_preview_test.py` `menu-no-font-rebuild-in-play`, `menu-notice-after-resize`, `menu-notice-fails-too` fail on round 8's menu for their behaviour, `menu-opens-with-kept-letters` and `menu-title-note-expires` need this round's hooks (`TOTK_MENU_FONT_FAIL`, `TOTK_MENU_NOTE_MS`); notice shots at 1280x720 200 % in en/ru/it and beside the full overlay | Low | Fixed — 0.4.0 |
| A-132 | The launcher's saves-wait state (A-128, A-130): its main button said "Continue the build" though the player only wants the saves back, the saves' folder could be neither opened nor copied (the page's text is not selectable), and the warning icon shrank to a few pixels beside a message of several lines. Now the button says "Put the saves back" (it, zh), the box has "Open the folder" (`open_folder` kind `kept`, `prepare::kept_dir`, never created), the message can be selected, and the icon keeps its size (`flex-shrink: 0`) | Low | Fixed — 0.4.0 |
| A-133 | Round 10 of the judged audit (the last; its fixes are not judged again): A-131's "no rebuild during play" held only with the frame rate overlay off: the overlay's frames still made a new atlas after a new window size and, with video memory full, tried again every 30 s with an unlimited log. Now a new atlas is made only for the menu (an opening, or no atlas at all) and its failure log stops at eight lines (`menu.cpp want_fonts`; menu_preview `overlay-no-font-rebuild-in-play` fails on round 9's menu and passes now; real game: overlay on, new window size at present 400, no atlas until the opening at 700). The notice says the setting is changed in the launcher; the option list's fade covers a whole help line; the launcher's stepper ticks Build and shows Done in amber while the saves wait; `test_imgui_vulkan_faults.py` pins the calls each fixture phase makes (a back end that stops making a checked call fails the test instead of losing its case). Rejected: resetting the count of frames given up at each new swapchain ("failing for good" then made 118 swapchains in 120 frames, the round 5 regression); the fixture's refusal bursts count calls, not time | Low | Fixed in the worktree (not released, not judged) |
| A-134 | The judge's ask 4 (round 10): the light shaders' BRX table compared in its three forms, the Ampere original, the Maxwell code `nvn2_lower` makes, and the SPIR-V of the translator with patch 0005 (KIL demotes, `demote` on). fs a67d1ff3b1c48393 (#55): BRX n606 reads c1 words 0..5 (n695, n672, n695, n630, n607, n695); each lowered word lands on the first lowered instruction of the same native one (entry 3: 0x2b48, less the base 0x40 = 0x2b08 = 11016, m1031 = n630), and the SPIR-V computes the target as `c1[min(type - 1, 5)] - 64` and compares it with 10616, 11016 and 11736, the fourth target (12136, entries 0, 2 and 5) taking the rest: target 11016 runs the block of n630..n671 (its three half packs, the two `- 1.0` adds, the `* 1.0` FFMA, the RSQ) and joins the others where n725's code begins. n630..n671 uses no predicate and writes the same registers in both codes (each lowered result lands in the native one; R250..R252 are the lowering's scratch, which it refuses in native code); each of those BRA lands on its target's first lowered instruction; the light loop's exit is `ISETP.GE.U32 P0, R66 + 1, R23` with a predicated NOINC call to the end, lowered to `@P0 BRA` past the back edge, and `OpUGreaterThanEqual` with a break in the SPIR-V; the start's `@!P0 KIL` and `@!P0 EXIT` (n84, n85; P0: a light count other than 0) are a demote and then the exit's output writes and `OpReturn` for that case. The branches checked: every BRA from n600 to n758. fs 14983078dc896281 (#10, Radeon 8060S), the same check: c1 0..5 (n688, n664, n688, n621, n597, n688), targets 10456, 10856 (entry 3, n621..n663) and 11576 plus the rest, the same structure, no difference. A-103's fix covers the table's words: only they are rewritten now (the zeros after them stay 0 in both shaders) and every entry goes to the same block in the three forms. Still open: the instructions' modifiers (half selects, FTZ, swizzles) were read against Mesa NAK on 2026-12-03 and are not shown equal by this comparison, and the hang itself needs a Radeon: an RX 9070 player's run with DRAW_CRUMBS=1. Tools: work/skill-audits/brx (`brx_compare.cpp` on the census stages, the translator job with `demote`) | Low | Checked, no error found (2026-12-04) |

Diagnostics added for reports still open (no fix claimed): `mem: hot` lines with `TOTK_TRACE=perf` (`vk_memory.c`: the
64 KiB pages of the imported pools of 64 MiB or more that bindings cover, per window and since the first note; GitHub
#74: in the training field on a 16 GB card, 80.6 MiB of the 4655 MiB pool), and `TOTK_DRAW_CRUMBS_WATCH=<stage>` with
`TOTK_DRAW_CRUMBS=1` (`vk_crumbs.c`: when draws or dispatches of one NVN 2 stage are recorded and when the GPU has
finished them; GitHub #64 and #45, cs e697777647454fab: in the training field on a 16 GB card with driver 621.47, 12,606
dispatches of it, every one watched seen ending).
