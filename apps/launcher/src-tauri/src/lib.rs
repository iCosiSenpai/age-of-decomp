//! Age of Decomp launcher backend: Tauri commands for the Svelte UI, plus the headless entry points used by
//! `AgeOfDecomp --play` and `AgeOfDecomp cli …` / `aod-cli` (RecompLauncher's `start` and `prepare`).

pub mod cli;
pub mod config;
mod diagnostics;
pub mod dlss;
mod fsr;
pub mod game;
pub mod gamepad;
mod nintendo;
pub mod ini;
pub mod paths;
pub mod prepare;
pub mod saves;
pub mod settings;
pub mod system;
pub mod update;

use config::{Config, GameState, UiPrefs};
use paths::Paths;
use serde::Serialize;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{Emitter, Manager};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

struct App {
    paths: Paths,
    cfg: Mutex<Config>,
    prepare: Arc<prepare::Control>,
    preparing: Mutex<bool>,
    pads: Mutex<Option<gamepad::Gamepads>>,
    play: Mutex<Play>,
    /// Stop was pressed: the game, or the start it is waiting for, ends.
    stop: AtomicBool,
    /// The player closed the window while the game ran (`close_requested`).
    leaving: AtomicBool,
    updating: Mutex<bool>,
}

/// What the window shows of the game. All of it goes out as the `game` event each time something changes, and with
/// `get_state`.
#[derive(Clone, Default, Serialize)]
struct Play {
    /// From the press on Play until the game has ended and the controllers are back.
    running: bool,
    /// AMD's FSR files are on their way before the start (fsr.rs): 0..1.
    fetching: Option<f64>,
    /// Something the player should know of this start; the game runs.
    note: Option<String>,
    /// The game's window is there.
    opened: bool,
    /// The settings the game was started with, from then on: it reads them only then, so a value changed since waits for
    /// the next start.
    settings: Option<BTreeMap<String, String>>,
    /// How the last game ended, when the player has to know.
    end: Option<game::End>,
}

#[derive(Serialize)]
struct LauncherState {
    version: &'static str,
    engine_dir: Option<String>,
    data_dir: String,
    game: GameState,
    ui: UiPrefs,
    system_locale: Locale,
    recomplauncher: bool,
    diagnostics_available: bool,
    diagnostics: Option<bool>,
    /// A screen of this PC shows HDR now (system::hdr_screen); `None` when the system does not say. Read with the
    /// rest each time the window comes back, so turning HDR on in the system's settings shows at once.
    hdr_screen: Option<bool>,
    /// The controllers are read here, through SDL 3 (gamepad.rs), and reach the window as `pad-nav` events: the
    /// window's own WebView gamepad reading then stays off, or one press would count twice. False until SDL has
    /// started on its thread, and when SDL_Init fails; each change comes as a `pads-reading` event too.
    controllers: bool,
    /// Why the update this start comes from was not installed (update.rs).
    update_failed: Option<String>,
    play: Play,
}

#[derive(Serialize)]
struct Locale {
    language: String,
    country: String,
}

fn state_of(app: &App) -> LauncherState {
    let cfg = app.cfg.lock().unwrap().clone();
    let (language, country) = system::locale();
    LauncherState {
        version: VERSION,
        engine_dir: app.paths.engine.as_ref().map(|p| p.to_string_lossy().into_owned()),
        data_dir: app.paths.data.to_string_lossy().into_owned(),
        game: config::game_state(&cfg, &app.paths),
        ui: cfg.ui.clone(),
        system_locale: Locale { language, country },
        recomplauncher: std::env::var_os("RECOMPLAUNCHER").is_some(),
        diagnostics_available: diagnostics::available(),
        diagnostics: diagnostics::choice(&app.paths),
        hdr_screen: system::hdr_screen(),
        controllers: app.pads.lock().unwrap().as_ref().is_some_and(|p| p.reading()),
        update_failed: update::failed(),
        play: app.play.lock().unwrap().clone(),
    }
}

type Res<T> = Result<T, String>;

#[tauri::command]
fn get_state(app: tauri::State<'_, App>) -> LauncherState {
    state_of(&app)
}

#[tauri::command]
fn set_ui(app: tauri::State<'_, App>, patch: serde_json::Value) -> Res<LauncherState> {
    {
        let mut cfg = app.cfg.lock().unwrap();
        let mut ui = serde_json::to_value(&cfg.ui).map_err(|e| e.to_string())?;
        if let (Some(dst), Some(src)) = (ui.as_object_mut(), patch.as_object()) {
            for (k, v) in src {
                dst.insert(k.clone(), v.clone());
            }
        }
        let mut next = cfg.clone();
        next.ui = serde_json::from_value(ui).map_err(|e| e.to_string())?;
        next.save(&app.paths)?;
        *cfg = next;
    }
    Ok(state_of(&app))
}

#[tauri::command]
fn set_diagnostics(app: tauri::State<'_, App>, enabled: bool) -> Res<LauncherState> {
    diagnostics::set_choice(&app.paths, enabled)?;
    Ok(state_of(&app))
}

#[tauri::command]
async fn check_updates() -> Res<update::UpdateInfo> {
    tauri::async_runtime::spawn_blocking(update::check).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn install_update(handle: tauri::AppHandle) -> Res<()> {
    {
        let app = handle.state::<App>();
        let mut updating = app.updating.lock().unwrap();
        if *updating || *app.preparing.lock().unwrap() || app.play.lock().unwrap().running {
            return Err("Close the game and wait for setup to finish before updating.".into());
        }
        *updating = true;
    }
    let events = handle.clone();
    let result = tauri::async_runtime::spawn_blocking(move || update::stage(|fraction| {
        let _ = events.emit("update-progress", fraction);
    })).await.map_err(|e| e.to_string()).and_then(|r| r);
    if result.is_ok() {
        stop_pads(&handle.state::<App>().pads);
        handle.exit(0);
    }
    *handle.state::<App>().updating.lock().unwrap() = false;
    result
}

/// Ends the pad thread for good, and the Bluetooth helper with it: that program runs from the engine's folder, and
/// Windows does not let the updater replace a folder with a running program in it. It ended a moment after the launcher,
/// when the updater had already been refused.
fn stop_pads(pads: &Mutex<Option<gamepad::Gamepads>>) {
    drop(pads.lock().unwrap().take());   // the last sender: the thread closes the pads and the helper
    nintendo::wait_ended(std::time::Duration::from_secs(5));
}

#[tauri::command]
async fn system_info() -> system::SystemInfo {
    tauri::async_runtime::spawn_blocking(system::system_info).await.unwrap_or_else(|_| system::system_info())
}

/// NVIDIA DLSS and frame generation in the standalone compiler (dlss.rs): are the player's files there, is there an
/// RTX card.
#[tauri::command]
async fn dlss_status(app: tauri::State<'_, App>) -> Res<dlss::Status> {
    let paths = app.paths.clone();
    tauri::async_runtime::spawn_blocking(move || dlss::status(&paths, &system::gpus()))
        .await.map_err(|e| e.to_string())
}

/// Which of NVIDIA's two files a command is about: `dlss` (also when the UI names none) or `fg`, frame generation.
fn dlss_kind(kind: Option<&str>) -> Res<dlss::Kind> {
    dlss::Kind::parse(kind.unwrap_or("dlss")).ok_or_else(|| "That NVIDIA file is not known.".to_string())
}

/// Downloads one of NVIDIA's files from NVIDIA's GitHub; the UI calls it only after the player accepted NVIDIA's
/// licence. Event `dlss-progress` (`fg-progress` for the frame generation file): 0..1, at most once per percent.
#[tauri::command]
async fn dlss_download(app: tauri::State<'_, App>, handle: tauri::AppHandle, kind: Option<String>) -> Res<dlss::Status> {
    let paths = app.paths.clone();
    let kind = dlss_kind(kind.as_deref())?;
    let event = if kind == dlss::Kind::FrameGen { "fg-progress" } else { "dlss-progress" };
    tauri::async_runtime::spawn_blocking(move || {
        let mut shown = -1i64;
        dlss::download(&paths, kind, |p| {
            let percent = (p * 100.0) as i64;
            if percent != shown {
                shown = percent;
                let _ = handle.emit(event, p);
            }
        })?;
        Ok(dlss::status(&paths, &system::gpus()))
    }).await.map_err(|e| e.to_string())?
}

/// Opens NVIDIA's DLSS licence page (a fixed address) in the browser, the way open_folder opens folders.
#[tauri::command]
fn dlss_license() -> Res<()> {
    open_with_system(dlss::LICENSE_URL.as_ref())
}

/// The project's own pages, opened from the launcher's bottom bar: fixed addresses, the page names one of them and can
/// ask for no other. GitHub, Senpai's Clubroom on Discord (README) and the Sponsor button's page (.github/FUNDING.yml).
const LINKS: [(&str, &str); 3] = [
    ("github", "https://github.com/iCosiSenpai/age-of-decomp"),
    ("discord", "https://discord.gg/4jWhecrNgd"),
    ("sponsor", "https://www.buymeacoffee.com/icosisenpai"),
];

fn link_address(which: &str) -> Option<&'static str> {
    LINKS.iter().find(|(name, _)| *name == which).map(|(_, url)| *url)
}

/// Opens one of LINKS in the browser, the way dlss_license opens NVIDIA's licence.
#[tauri::command]
fn open_link(which: String) -> Res<()> {
    let url = link_address(&which).ok_or_else(|| format!("unknown link {which}"))?;
    open_with_system(url.as_ref())
}

/// Starts the system's opener (Explorer, xdg-open) on a folder or a web address. A thread waits for it, so on Linux
/// an opener that has finished is not left behind as a zombie until the launcher closes.
fn open_with_system(target: &std::ffi::OsStr) -> Res<()> {
    let opener = if cfg!(windows) { "explorer" } else { "xdg-open" };
    let mut child =
        paths::pc_env(&mut std::process::Command::new(opener)).arg(target).spawn().map_err(|e| e.to_string())?;
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

/// A copy the player picked: kept only when it is NVIDIA's (pinned, or signed by NVIDIA Corporation).
#[tauri::command]
async fn dlss_pick(app: tauri::State<'_, App>, path: String, kind: Option<String>) -> Res<dlss::Status> {
    let paths = app.paths.clone();
    let kind = dlss_kind(kind.as_deref())?;
    tauri::async_runtime::spawn_blocking(move || {
        dlss::pick(&paths, kind, Path::new(&path))?;
        Ok(dlss::status(&paths, &system::gpus()))
    }).await.map_err(|e| e.to_string())?
}

/// Free space where the game will be built. Off the main thread: the disk list and a folder on a network drive that
/// does not answer can take seconds, and a sync command would hold the window that long.
#[tauri::command]
async fn disk_info(path: String) -> Res<system::DiskInfo> {
    tauri::async_runtime::spawn_blocking(move || system::disk_info(&PathBuf::from(path))).await.map_err(|e| e.to_string())
}

#[tauri::command]
async fn find_nups(app: tauri::State<'_, App>) -> Res<Vec<String>> {
    let mut extra = vec![app.paths.exe_dir.clone()];
    if let Some(n) = app.cfg.lock().unwrap().nup.as_ref().and_then(|n| PathBuf::from(n).parent().map(PathBuf::from)) {
        extra.insert(0, n);
    }
    tauri::async_runtime::spawn_blocking(move || system::find_nups(&extra)).await.map_err(|e| e.to_string())
}

#[tauri::command]
async fn inspect_nup(path: String, update: Option<String>) -> Res<aod_nup::profile::Report> {
    tauri::async_runtime::spawn_blocking(move || {
        let nup = aod_nup::Nup::open(&path).map_err(|e| e.to_string())?;
        let upd = update.map(aod_nup::Nup::open).transpose().map_err(|e| e.to_string())?;
        aod_nup::profile::check(&nup, upd.as_ref(), &aod_nup::profile::GameProfile::hwaoi()).map_err(|e| e.to_string())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
fn set_game(app: tauri::State<'_, App>, nup: String, update: Option<String>, dlc: Option<String>, output: String) -> Res<LauncherState> {
    {
        // Saved first: a choice that could not be written does not become the live one either.
        let mut cfg = app.cfg.lock().unwrap();
        let mut next = cfg.clone();
        next.nup = Some(nup);
        next.update_nup = update;
        next.dlc_nup = dlc;
        next.set_output(output);
        next.save(&app.paths)?;
        // A settings file that cannot be read stays where it is, and does not keep the player from the new folder.
        let _ = settings::follow(&cfg.output(&app.paths), &next.output(&app.paths), &app.paths);
        *cfg = next;
    }
    Ok(state_of(&app))
}

#[tauri::command]
fn start_prepare(handle: tauri::AppHandle, app: tauri::State<'_, App>) -> Res<()> {
    let updating = app.updating.lock().unwrap();
    if *updating { return Err("An update is being installed".into()); }
    if app.play.lock().unwrap().running { return Err("Close the game before rebuilding".into()); }
    let cfg = app.cfg.lock().unwrap().clone();
    let job = prepare::Job::from_config(&cfg, &app.paths)?;
    {
        let mut busy = app.preparing.lock().unwrap();
        if *busy {
            return Err("A build is already running".into());
        }
        *busy = true;
    }
    let paths = app.paths.clone();
    let control = app.prepare.clone();
    // A Cancel pressed from here on stops this build: the flag is cleared here, never later in the worker.
    control.cancel.store(false, std::sync::atomic::Ordering::SeqCst);
    std::thread::spawn(move || {
        let h = handle.clone();
        let mut terminal = None;
        let result = prepare::run(&paths, &job, control, |e| {
            if matches!(e.kind, "done" | "error" | "cancelled") { terminal = Some(e); }
            else { let _ = h.emit("prepare", e); }
        });
        if let Some(app) = handle.try_state::<App>() {
            *app.preparing.lock().unwrap() = false;
        }
        if let Some(event) = terminal {
            let _ = h.emit("prepare", event);
        } else if let Err(error) = result {
            let _ = h.emit("prepare", serde_json::json!({ "kind": "error", "text": error }));
        }
    });
    Ok(())
}

#[tauri::command]
fn cancel_prepare(app: tauri::State<'_, App>) {
    prepare::cancel(&app.prepare);
}

#[tauri::command]
fn get_settings(app: tauri::State<'_, App>) -> BTreeMap<String, String> {
    let cfg = app.cfg.lock().unwrap().clone();
    settings::read(&cfg, &app.paths)
}

#[tauri::command]
fn set_setting(app: tauri::State<'_, App>, key: String, value: String) -> Res<BTreeMap<String, String>> {
    let cfg = app.cfg.lock().unwrap().clone();
    settings::write(&cfg, &app.paths, &key, &value)?;
    Ok(settings::read(&cfg, &app.paths))
}

#[tauri::command]
fn reset_settings(app: tauri::State<'_, App>, keys: Vec<String>) -> Res<BTreeMap<String, String>> {
    let cfg = app.cfg.lock().unwrap().clone();
    settings::reset(&cfg, &app.paths, &keys)?;
    Ok(settings::read(&cfg, &app.paths))
}

#[tauri::command]
fn list_pads(app: tauri::State<'_, App>) -> Vec<gamepad::PadInfo> {
    app.pads.lock().unwrap().as_ref().map(|p| p.list()).unwrap_or_default()
}

#[tauri::command]
fn pad_state(app: tauri::State<'_, App>, id: u32) -> Option<gamepad::PadState> {
    app.pads.lock().unwrap().as_ref().and_then(|p| p.state(id))
}

#[tauri::command]
fn pad_rumble(app: tauri::State<'_, App>, id: u32, low: f32, high: f32, ms: u32) -> bool {
    app.pads.lock().unwrap().as_ref().is_some_and(|p| p.rumble(id, low, high, ms.min(2000)))
}

/// Changes what the window shows of the game, and tells it.
fn tell(handle: &tauri::AppHandle, change: impl FnOnce(&mut Play)) {
    let app = handle.state::<App>();
    let mut play = app.play.lock().unwrap();
    change(&mut play);
    let _ = handle.emit("game", &*play);
}

/// Starts the game and stays with it. How that goes, and how it ends, comes as `game` events: the start itself can take
/// a while.
#[tauri::command]
fn play(handle: tauri::AppHandle, app: tauri::State<'_, App>) -> Res<()> {
    let updating = app.updating.lock().unwrap();
    if *updating { return Err("An update is being installed".into()); }
    if *app.preparing.lock().unwrap() { return Err("Wait for the build to finish before playing".into()); }
    if app.play.lock().unwrap().running { return Err("The game is already running".into()); }
    app.stop.store(false, Ordering::SeqCst);
    app.leaving.store(false, Ordering::SeqCst);
    tell(&handle, |play| *play = Play { running: true, ..Play::default() });
    std::thread::spawn(move || {
        let end = play_to_the_end(&handle);
        let app = handle.state::<App>();
        let closes = app.cfg.lock().unwrap().ui.close_on_play || app.leaving.load(Ordering::SeqCst);
        let after = after_the_game(end.is_some(), app.stop.load(Ordering::SeqCst), closes);
        tell(&handle, |play| *play = Play { end, ..Play::default() });
        match after {
            After::Close => handle.exit(0),
            After::Show => show_window(&handle),
            After::Stay => {}
        }
    });
    Ok(())
}

#[derive(Debug, PartialEq)]
enum After { Close, Show, Stay }

/// What the launcher does when the game has ended: never anything before that. It stays with the game, out of sight when
/// it is to close: it brings the game's window to the front, starts the game again for the in-game Restart, and says why
/// a game ended that the player did not close. Nor does it close on a player who pressed Stop here, which also ends a
/// start before there is a game (AMD's files are on their way).
fn after_the_game(something_to_say: bool, stopped: bool, closes: bool) -> After {
    match (something_to_say || stopped, closes) {
        (true, _) => After::Show,
        (false, true) => After::Close,
        (false, false) => After::Stay,
    }
}

fn show_window(handle: &tauri::AppHandle) {
    if let Some(window) = handle.get_webview_window("main") {
        let _ = window.show().and_then(|_| window.unminimize()).and_then(|_| window.set_focus());
    }
}

/// The game from its start to its end, started again as often as its menu's Restart asks for it. What the player has to
/// know of the end, if anything.
fn play_to_the_end(handle: &tauri::AppHandle) -> Option<game::End> {
    let app = handle.state::<App>();
    let bigpicture = std::env::var("RECOMPLAUNCHER_MODE").is_ok_and(|m| m == "bigpicture");
    let stopped = || app.stop.load(Ordering::SeqCst);
    let refused = |e: game::LaunchError| {
        write_last_error(&app.paths, &e.to_string());
        Some(game::End::refused(&e))
    };
    loop {
        let cfg = app.cfg.lock().unwrap().clone();
        let mut shown = -1i64;
        let note = match game::ready(&cfg, &app.paths, None, &app.stop, |fraction| {
            let percent = (fraction * 100.0) as i64;
            if percent != shown {
                shown = percent;
                tell(handle, |play| play.fetching = Some(fraction));
            }
        }) {
            Ok(note) => note,
            Err(e) => return refused(e),
        };
        if stopped() { return None; }
        // The controllers go to the game, and come back before Play is free again.
        let pads = app.pads.lock().unwrap().clone();
        let handoff = pads.as_ref().and_then(|p| p.suspend(true));
        let result = game::launch(&cfg, &app.paths, bigpicture, handoff.as_ref(), None, None).map(|mut launched| {
            tell(handle, |play| *play = Play { running: true, note, settings: Some(launched.settings.clone()), ..Play::default() });
            let code = launched.wait(&app.stop, || {
                tell(handle, |play| play.opened = true);
                if (cfg.ui.close_on_play || app.leaving.load(Ordering::SeqCst))
                    && let Some(window) = handle.get_webview_window("main")
                {
                    let _ = window.hide();
                }
            });
            (launched, code)
        });
        if let Some(p) = &pads { let _ = p.suspend(false); }
        let (launched, code) = match result {
            Ok(ended) => ended,
            Err(e) => return refused(e),
        };
        if launched.wants_restart(code) && !stopped() {
            tell(handle, |play| *play = Play { running: true, ..Play::default() });
            // Windows lets this process put the new game's window in front only while its own is there.
            show_window(handle);
            continue;
        }
        if let Some(code) = code.filter(|_| !stopped()) {
            diagnostics::game_finished(&app.paths, code, game::session_fps(&launched.log), &launched.log);
        }
        return launched.end(code, stopped());
    }
}

/// Ends a game that never opens its window, or the start that still waits for AMD's files.
#[tauri::command]
fn stop_game(app: tauri::State<'_, App>) {
    app.stop.store(true, Ordering::SeqCst);
}

/// The window's close button while the game runs: the launcher goes out of sight and ends with the game (`after_the_game`).
/// Without a game window to go to it stays on the taskbar, where a game that never opens one can still be stopped.
fn close_requested(window: &tauri::Window, app: &App) -> bool {
    let Play { running, opened, .. } = app.play.lock().unwrap().clone();
    if running {
        app.leaving.store(true, Ordering::SeqCst);
        let _ = if opened { window.hide() } else { window.minimize() };
    }
    !running
}

#[tauri::command]
fn open_folder(app: tauri::State<'_, App>, kind: String) -> Res<()> {
    let cfg = app.cfg.lock().unwrap().clone();
    let out = cfg.output(&app.paths);
    // Only Age of Decomp's own folders; the webview never opens arbitrary paths.
    let dir = match kind.as_str() {
        "game" => out,
        "saves" => paths::saves_dir(&out),
        "logs" => paths::game_logs_dir(&out),
        // where runtime/romfs.c looks for mods unless hwaoi.ini's mods_dir names another folder (GitHub #67, #109)
        "mods" => paths::game_mods_dir(&out),
        "data" => app.paths.data.clone(),
        "engine" => app.paths.engine.clone().ok_or("no engine")?,
        // the saves and logs a setup set aside beside the game folder (prepare.rs kept_dir); never made here
        "kept" => {
            let kept = prepare::kept_dir(&out);
            if !kept.is_dir() {
                return Err("Nothing waits beside the game folder any more".into());
            }
            kept
        }
        _ => return Err("unknown folder".into()),
    };
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    open_with_system(dir.as_os_str())
}

#[tauri::command]
fn licenses(app: tauri::State<'_, App>) -> String {
    let mut out = String::from(include_str!("../../../../THIRD_PARTY_NOTICES.md"));
    if let Some(e) = &app.paths.engine
        && let Ok(t) = std::fs::read_to_string(e.join("source").join("THIRD_PARTY_NOTICES.md"))
    {
        out.push_str("\n\n──────── Engine: where it comes from and what it builds on ────────\n\n");
        out.push_str(&t);
    }
    out
}

pub fn run() {
    let paths = Paths::detect();
    let cfg = Config::load(&paths);
    // Start before the WebView is created so an early compiler crash is visible on restart.
    diagnostics::start(&paths);
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(App {
            paths: paths.clone(),
            cfg: Mutex::new(cfg),
            prepare: Arc::new(prepare::Control::default()),
            preparing: Mutex::new(false),
            pads: Mutex::new(None),
            play: Mutex::default(),
            stop: AtomicBool::new(false),
            leaving: AtomicBool::new(false),
            updating: Mutex::new(false),
        })
        .setup(move |tauri_app| {
            let handle = tauri_app.handle().clone();
            let (h1, h2, h3, h4) = (handle.clone(), handle.clone(), handle.clone(), handle.clone());
            let pads = gamepad::Gamepads::start(
                gamepad::sdl_candidates(paths.engine.as_deref(), &paths.exe_dir),
                paths.engine.clone(),
                move |list| {
                    let _ = h1.emit("pads", list);
                },
                move |button, down| {
                    // Only the focused launcher reacts to controller buttons.
                    let focused = h2.get_webview_window("main").and_then(|w| w.is_focused().ok()).unwrap_or(false);
                    if focused || !down {
                        let _ = h2.emit("pad-nav", serde_json::json!({ "button": button, "down": down }));
                    }
                },
                move |id| {
                    // The pad the player has just started using: the launcher's button hints follow it.
                    let focused = h3.get_webview_window("main").and_then(|w| w.is_focused().ok()).unwrap_or(false);
                    if focused {
                        let _ = h3.emit("pad-active", id);
                    }
                },
                move |reading| {
                    let _ = h4.emit("pads-reading", reading);
                },
            );
            *tauri_app.state::<App>().pads.lock().unwrap() = pads;
            Ok(())
        })
        .on_window_event(|window, event| {
            if window.label() == "main" && matches!(event, tauri::WindowEvent::Focused(false)) {
                for button in ["up", "down", "left", "right", "a", "b", "lb", "rb", "start"] {
                    let _ = window.emit("pad-nav", serde_json::json!({"button": button, "down": false}));
                }
            }
            if window.label() == "main" && let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let app = window.state::<App>();
                if *app.preparing.lock().unwrap() {
                    prepare::cancel(&app.prepare);
                }
                if !close_requested(window, &app) { api.prevent_close(); }
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_state, set_ui, set_diagnostics, system_info, disk_info, find_nups, inspect_nup, set_game, start_prepare, cancel_prepare,
            get_settings, set_setting, reset_settings, list_pads, pad_state, pad_rumble, play, stop_game, open_folder,
            licenses, check_updates, install_update, dlss_status, dlss_download, dlss_pick, dlss_license, open_link
        ])
        .build(tauri::generate_context!())
        .expect("error while building Age of Decomp")
        .run(|handle, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                diagnostics::finish(&handle.state::<App>().paths);
            }
        });
}

// ── headless entry points (RecompLauncher) ──────────────────────────────────────────────────────────────────────────

/// `AgeOfDecomp --play [--game-dir DIR] [--game=NUP] [--dlss=FILE]`: starts the built game without a window and returns
/// its exit code. `--game`: where the player's copy is now (RecompLauncher's `{input:nup}`), when it has moved since the
/// build. `--dlss`: the player's nvngx_dlss.dll (RecompLauncher's `{input:dlss}`) for NVIDIA DLSS.
/// The program's arguments as text. One that is not UTF-8 (a Linux file name in another encoding) is refused with its
/// readable part, instead of the panic `std::env::args` ends in; the caller exits with 2, the bad-arguments code.
pub fn args() -> Result<Vec<String>, String> {
    std::env::args_os().skip(1).map(|a| a.into_string().map_err(|bad| {
        format!("An argument is not valid UTF-8 text: {} (rename the file, or move it to a folder whose name is \
                 plain text)", bad.to_string_lossy())
    })).collect()
}

/// The starts both programs run without the launcher's window: `cli …` (RecompLauncher's setup step and the other
/// commands) and `--play` (RecompLauncher's `start`). Some(exit code), or None when the window is asked for. aod-cli
/// takes them too, so the Linux AppImage's AppRun sends both to it: a PC without WebKitGTK still sets up and plays.
pub fn headless(args: &[String]) -> Option<i32> {
    if args.first().is_some_and(|a| a == "cli") {
        return Some(cli::run(args.to_vec()));
    }
    if !args.iter().any(|a| a == "--play") {
        return None;
    }
    // `--name=<value>` or `--name <value>`; an empty value (RecompLauncher's {input:…} without a file) is none.
    let value = |name: &str| {
        args.iter().find_map(|a| a.strip_prefix(&format!("{name}=")).map(str::to_string))
            .or_else(|| args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).cloned())
            .filter(|v| !v.is_empty()).map(PathBuf::from)
    };
    // The game folder, the player's copy (RecompLauncher's {input:nup}) and their NVIDIA DLSS file (its
    // {input:dlss}, only on RTX PCs).
    Some(play_headless(value("--game-dir"), value("--game"), value("--dlss")))
}

pub fn play_headless(game_dir: Option<PathBuf>, copy: Option<PathBuf>, dlss: Option<PathBuf>) -> i32 {
    let paths = Paths::detect();
    let mut cfg = Config::load(&paths);
    if let Some(d) = game_dir {
        cfg.output = Some(d.to_string_lossy().into_owned());
    }
    let bigpicture = std::env::var("RECOMPLAUNCHER_MODE").is_ok_and(|m| m == "bigpicture");
    let stop = AtomicBool::new(false);   // there is no button here
    // Restart from the in-game menu: one process for RecompLauncher, the game started again inside it.
    loop {
        let mut told = false;
        let fetching = |_| if !std::mem::replace(&mut told, true) {
            eprintln!("Age of Decomp: downloading AMD's FSR files before the game starts");
        };
        let started = game::ready(&cfg, &paths, copy.as_deref(), &stop, fetching).and_then(|note| {
            if let Some(note) = note { eprintln!("Age of Decomp: {note}"); }
            game::launch(&cfg, &paths, bigpicture, None, copy.as_deref(), dlss.as_deref())
        });
        let mut l = match started {
            Ok(l) => l,
            Err(e) => {
                play_failed(&paths, &cfg, &e.to_string());
                // Distinct code for "the game is not set up" (shown by RecompLauncher through exit_codes).
                return e.exit_code();
            }
        };
        diagnostics::flush(&paths);
        let code = l.wait(&stop, || {});
        if l.wants_restart(code) { continue; }
        let code = code.unwrap_or(1);
        if code != 0 { print_log_end(&l.log, code); }
        diagnostics::game_finished(&paths, code, game::session_fps(&l.log), &l.log);
        return code;
    }
}

/// Play could not start the game: the reason on stderr (RecompLauncher keeps what a game prints), in the launcher's
/// last-error.log, and as a log in the game folder's `logs`, where RecompLauncher finds the log it sends with a report.
fn play_failed(paths: &Paths, cfg: &Config, e: &str) {
    eprintln!("{e}");
    write_last_error(paths, e);
    let logs = paths::game_logs_dir(&cfg.output(paths));
    if std::fs::create_dir_all(&logs).is_ok() {
        paths::prune_logs(&logs, "launch", paths::LOGS_KEPT - 1);
        let _ = std::fs::write(logs.join(format!("launch-{}.log", paths::stamp())),
                               format!("Age of Decomp {VERSION}: Play stopped before the game started.\n{e}\n"));
    }
}

/// The game ended with an error: the end of its log on stderr, so the reason (a "fatal:" line, a crash report) is in
/// what RecompLauncher keeps of the game's output too. The whole log stays in the game folder's `logs`.
fn print_log_end(log: &Path, code: i32) {
    let Some(text) = game::log_end(log, 16 * 1024) else { return };
    let lines: Vec<&str> = text.lines().collect();
    eprintln!("Age of Decomp {VERSION}: the game ended with code {code}. The end of {}:", log.display());
    for line in &lines[lines.len().saturating_sub(60)..] {
        eprintln!("{line}");
    }
}

fn write_last_error(paths: &Paths, e: &str) {
    let _ = std::fs::create_dir_all(paths.logs());
    let _ = std::fs::write(paths.logs().join("last-error.log"), e);
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The bottom bar's links: web pages only, each name once, and nothing else opens.
    #[test]
    fn the_bottom_bar_opens_only_its_three_pages() {
        for (name, url) in LINKS {
            assert!(url.starts_with("https://"), "{name}: {url}");
            assert_eq!(link_address(name), Some(url));
        }
        assert_eq!(LINKS.iter().filter(|(n, _)| *n == "github").count(), 1);
        for other in ["", "GitHub", "file", "https://example.com", "C:\\Windows"] {
            assert_eq!(link_address(other), None, "{other}");
        }
    }

    /// "Close the launcher when the game starts", and the window closed during play: the launcher left at once, the game
    /// opened behind the other windows without controllers, and nothing said how it ended.
    #[test]
    fn the_launcher_closes_only_after_a_game_the_player_closed() {
        for closes in [true, false] {
            assert_eq!(after_the_game(true, false, closes), After::Show);
            assert_eq!(after_the_game(false, true, closes), After::Show, "Stop, before there was a game to say something of");
        }
        assert_eq!(after_the_game(false, false, true), After::Close);
        assert_eq!(after_the_game(false, false, false), After::Stay);
    }

    /// With AOD_TEST_ENGINE=<a staged engine bundle>: its Bluetooth helper has ended when `stop_pads` returns, so the
    /// updater can replace the folder it ran from.
    #[cfg(windows)]
    #[test]
    #[ignore]
    fn the_bluetooth_helper_has_ended_when_the_pads_are_stopped() {
        let engine = PathBuf::from(std::env::var("AOD_TEST_ENGINE").expect("AOD_TEST_ENGINE"));
        let helper = engine.join("nintendo").join("AgeOfDecomp.Nintendo.exe").canonicalize().unwrap();
        let me = sysinfo::Pid::from_u32(std::process::id());
        let runs = || {
            let mut system = sysinfo::System::new().unwrap();
            system.refresh_processes(sysinfo::ProcessesToUpdate::All, true);
            system.processes().values().any(|p| {
                p.parent() == Some(me) && p.exe().is_some_and(|e| e.canonicalize().is_ok_and(|e| e == helper))
            })
        };
        let pads = Mutex::new(gamepad::Gamepads::start(
            gamepad::sdl_candidates(Some(&engine), &engine), Some(engine.clone()), |_| {}, |_, _| {}, |_| {}, |_| {}));
        let until = std::time::Instant::now() + std::time::Duration::from_secs(20);
        while !runs() {
            assert!(std::time::Instant::now() < until, "the helper never started");
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
        stop_pads(&pads);
        assert!(!runs());
    }
}
