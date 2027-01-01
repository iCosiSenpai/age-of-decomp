//! Starting the built game, as the engine's own `tools/hwaoi.py launch` does (same environment and `--play-experimental`
//! argument), with two differences: rumble is on (upstream forces HWAOI_RUMBLE=0) and the log goes to `<game>/logs/`,
//! where RecompLauncher looks for it. RecompLauncher's `RECOMPLAUNCHER_MODE=bigpicture` starts it fullscreen.

use crate::config::{self, Config};
use crate::paths::{self, Paths};
use serde::Serialize;
use std::collections::BTreeMap;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

#[derive(Debug)]
pub enum LaunchError {
    NotBuilt(String),
    GameFile(String),
    Other(String),
}

impl std::fmt::Display for LaunchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NotBuilt(s) | Self::GameFile(s) | Self::Other(s) => f.write_str(s),
        }
    }
}

impl LaunchError {
    pub fn exit_code(&self) -> i32 {
        match self {
            Self::NotBuilt(_) => 64,
            Self::GameFile(_) => 65,
            Self::Other(_) => 1,
        }
    }
}

fn same_identity(recorded: &serde_json::Value, id: &aod_nup::Identity) -> bool {
    recorded.get("header").and_then(|v| v.as_str()) == Some(id.header.as_str())
        && recorded.get("toc").and_then(|v| v.as_str()) == Some(id.toc.as_str())
        && recorded.get("size").and_then(|v| v.as_u64()) == Some(id.size)
}

/// Checks that the build is complete and that the player's NUP is still the one it was built from (the game reads
/// its raw resources from it). Identity = SHA-256 of the NUP header and TOC + file size, as the engine records it.
/// `copy`: where the player's NUP is now (RecompLauncher's `{input:nup}`), instead of where it was at the build; the same
/// identity is required, and the game then reads it there (HWAOI_NUP_PATH).
pub fn check(cfg: &Config, paths: &Paths, copy: Option<&Path>) -> Result<(), LaunchError> {
    let output = cfg.output(paths);
    let state = config::engine_state(&output)
        .ok_or_else(|| LaunchError::NotBuilt("The game is not built yet: open Setup".into()))?;
    if state.get("status").and_then(|s| s.as_str()) != Some("complete") || !paths::game_exe(&output).is_file() {
        return Err(LaunchError::NotBuilt("The game build is incomplete: open Setup and continue the build".into()));
    }
    if config::rebuild_required(&state) {
        return Err(LaunchError::NotBuilt("The engine was updated. Open Setup and rebuild the game before playing.".into()));
    }
    let recorded_nup = state.get("nup").and_then(|s| s.as_str())
        .ok_or_else(|| LaunchError::NotBuilt("The build does not say which game file it was made from: open Setup and build again".into()))?;
    let nup = copy.map(|c| c.to_string_lossy().into_owned()).unwrap_or_else(|| recorded_nup.to_string());
    let recorded = state.get("nup_identity").cloned().unwrap_or_default();
    let opened = aod_nup::Nup::open(&nup).map_err(|e| LaunchError::GameFile(if copy.is_some() {
        format!("Your game file cannot be read ({e}): {nup}.")
    } else {
        format!("Your game file cannot be read ({e}): {nup}. Put it back where it was, or set up again.")
    }))?;
    if !same_identity(&recorded, &opened.identity()) {
        return Err(LaunchError::GameFile(if copy.is_some() {
            "This .nup is not the one the game was built from. Pick that one, or set up again with this one.".into()
        } else {
            "Your game file changed since the build. Set up again with it.".into()
        }));
    }
    if let Some(update) = state.get("update_nup").and_then(|v| v.as_str()) {
        let opened = aod_nup::Nup::open(update).map_err(|e| LaunchError::GameFile(
            format!("Your update game file cannot be read ({e}): {update}. Put it back where it was, or set up again.")))?;
        if !same_identity(&recorded["update"], &opened.identity()) {
            return Err(LaunchError::GameFile("Your update game file changed since the build. Set up again with it.".into()));
        }
    }
    Ok(())
}

/// The game runs from this folder already (another launcher started it): neither system opens a running program for
/// writing. The engine asks the same before it builds (compiler/backend.py).
fn in_use(exe: &Path) -> bool {
    let refused = if cfg!(windows) { 32 } else { 26 };   // a sharing violation; ETXTBSY
    std::fs::OpenOptions::new().write(true).open(exe).is_err_and(|e| e.raw_os_error() == Some(refused))
}

/// All a start needs before the controllers go to the game: the build and the player's copy are right, no game runs from
/// this folder, and AMD's FSR files are beside it (fsr.rs: the release's own copies). `Ok(Some(why))`: FSR is chosen and
/// those could not be put there, and the game starts without FSR.
pub fn ready(cfg: &Config, paths: &Paths, copy: Option<&Path>, stop: &AtomicBool, progress: impl FnMut(f64))
             -> Result<Option<String>, LaunchError> {
    check(cfg, paths, copy)?;
    let output = cfg.output(paths);
    not_running(&output)?;
    Ok(crate::fsr::fetch(&crate::settings::read(cfg, paths), paths.engine.as_deref(), &paths::game_bin_dir(&output), stop, progress)
        .err())
}

/// No game runs from this folder, also none that another launcher started.
pub fn not_running(output: &Path) -> Result<(), LaunchError> {
    // A game that has just ended, or a scan of the file, can hold it for a moment.
    let until = Instant::now() + Duration::from_secs(2);
    while in_use(&paths::game_exe(output)) {
        if Instant::now() > until {
            return Err(LaunchError::Other(if cfg!(windows) {
                "The game is already running. If it shows no window, end hwaoi.exe in the Task Manager.".into()
            } else {
                "The game is already running. If it shows no window, end the process hwaoi.".into()
            }));
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    Ok(())
}

pub struct Launched {
    child: Child,
    pub log: std::path::PathBuf,
    started: Instant,
    /// The settings this game was started with: it reads them only then.
    pub settings: BTreeMap<String, String>,
    window: Arc<GameWindow>,
    /// Which version and engine made this game.
    pub built: config::Built,
}

/// What the thread that waits for the game's window (`watch_window`) and the one that waits for its end tell each other.
#[derive(Default)]
struct GameWindow {
    opened: AtomicBool,
    ended: AtomicBool,
}

/// The game's exit code for the in-game menu's Restart (a setting read only at start was changed): the caller starts
/// the game again. The game shows Restart only when `launch` was told the caller does (`AOD_RESTART_EXIT`).
pub const RESTART_EXIT: i32 = 75;

/// A finished game's exit code. On Linux a game a signal ended (a crash its handler did not catch, the system out of
/// memory) has none: it gets the shell's 128 + signal, so it is reported like any other code instead of as nothing.
pub fn exit_code(status: std::process::ExitStatus) -> i32 {
    if let Some(code) = status.code() {
        return code;
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;
        if let Some(signal) = status.signal() {
            return 128 + signal;
        }
    }
    1
}

impl Launched {
    /// Waits for the game to end and returns its exit code (`None`: the system does not say). `opened` is called once, when
    /// the game's window is there and has been brought to the front; `stop` ends the game, for one that never gets that
    /// far. The end goes into the game's log: a game that is ended from outside, or that Windows ends, writes nothing there
    /// itself (GitHub #149).
    pub fn wait(&mut self, stop: &AtomicBool, opened: impl FnOnce()) -> Option<i32> {
        let mut opened = Some(opened);
        let mut stopping = false;
        let code = loop {
            match self.child.try_wait() {
                Ok(Some(status)) => break Some(exit_code(status)),
                Ok(None) => {}
                Err(_) => break None,
            }
            if stop.load(Ordering::SeqCst) && !stopping {
                stopping = true;
                kill_tree(&mut self.child);
            }
            if self.window.opened.load(Ordering::SeqCst) && let Some(tell) = opened.take() {
                tell();
            }
            std::thread::sleep(Duration::from_millis(100));
        };
        self.window.ended.store(true, Ordering::SeqCst);
        let line = format!(
            "[launcher] Age of Decomp {}: the game ended with code {} after {} s{}{}{}\n",
            crate::VERSION,
            code.map_or_else(|| "unknown".into(), code_text),
            self.started.elapsed().as_secs(),
            if self.window.opened.load(Ordering::SeqCst) { "" } else { ", before its window opened" },
            if stopping { ", stopped by the player" } else { "" },
            // Said again here: the end of a log is what a player copies into a report (GitHub #201).
            if self.built.older() { format!("; the game was built by {} and not rebuilt since", self.built.by()) } else { String::new() },
        );
        let _ = std::fs::OpenOptions::new().append(true).open(&self.log)
            .and_then(|mut log| std::io::Write::write_all(&mut log, line.as_bytes()));
        code
    }

    /// Exited with [`RESTART_EXIT`] after running a few seconds: start it again. A game that ends that way at once is
    /// not started again, so nothing can loop.
    pub fn wants_restart(&self, code: Option<i32>) -> bool {
        code == Some(RESTART_EXIT) && self.started.elapsed() >= Duration::from_secs(3)
    }

    /// What the window says about this end; `None` when the player closed the game.
    pub fn end(&self, code: Option<i32>, stopped: bool) -> Option<End> {
        let tail = log_end(&self.log, 256 * 1024).unwrap_or_default();
        // A game built before the runtime had a code of its own for it ends with 70 when the graphics driver stops.
        let said = if code == Some(70) && crate::diagnostics::failure_kind(70, &tail) == "device_lost" { Some(72) } else { code };
        let text = end_text(said, self.window.opened.load(Ordering::SeqCst), stopped)?;
        let mut end = End { text: text.into(), code: None, fatal: None, next: Some("logs"), stopped };
        if !stopped {
            (end.code, end.fatal) = (code.map(code_text), fatal_line(&tail));
        }
        Some(end)
    }
}

/// Ends the game with everything it started. On Windows it runs itself again when an address it needs is taken
/// (runtime/memory.c), and the first process only waits for the second.
fn kill_tree(child: &mut Child) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = Command::new("taskkill").args(["/T", "/F", "/PID", &child.id().to_string()]).creation_flags(0x0800_0000)
            .stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
    let _ = child.kill();
}

/// How a game ended, or why it did not start, for the window (GameEnd.svelte).
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct End {
    /// The sentence, in English: the window has it in the player's language too.
    pub text: String,
    pub code: Option<String>,
    /// The last FATAL line of the game's log.
    pub fatal: Option<String>,
    /// Where to go on: `logs` when the game ran, `setup` for a start that needs it.
    pub next: Option<&'static str>,
    /// By the player, with Stop: no error.
    pub stopped: bool,
}

impl End {
    pub fn refused(e: &LaunchError) -> End {
        let next = matches!(e, LaunchError::NotBuilt(_) | LaunchError::GameFile(_)).then_some("setup");
        End { text: e.to_string(), code: None, fatal: None, next, stopped: false }
    }
}

/// An exit code as it is written where a player can look it up: Windows' own codes in hexadecimal, a Linux signal named.
fn code_text(code: i32) -> String {
    match code {
        129..=192 => format!("{code} (signal {})", code - 128),
        _ if code as u32 >= 0x4000_0000 => format!("0x{:08X}", code as u32),
        _ => code.to_string(),
    }
}

/// The sentence for a game that ended with `code`: `None` only when the player closed it. 70 to 73 are the runtime's own
/// (dispatch.h), the large ones Windows', 128 + n a Linux signal.
fn end_text(code: Option<i32>, opened: bool, stopped: bool) -> Option<&'static str> {
    if stopped {
        return Some("You stopped the game.");
    }
    let Some(code) = code else { return Some("How the game ended is not known.") };
    Some(match (code, code as u32) {
        (0, _) if opened => return None,
        (0, _) => "The game ended before its window opened.",
        (70, _) => "The game stopped on an error.",
        (72, _) => {
            "The graphics driver stopped the game. Your last save is kept: start the game again, and update the graphics driver \
             if it comes back."
        }
        (73, _) => "The game is already running with the same saves. Close that one first, then start the game again.",
        (RESTART_EXIT, _) => "The game asked to be started again right after its start. Press Play.",
        // the Task Manager says 1, PowerShell's Stop-Process and .NET's Process.Kill -1
        (1 | -1, _) if cfg!(windows) => "Another program ended the game, such as the Task Manager or an antivirus.",
        // Ctrl+C, the end of the session; SIGHUP, SIGINT, SIGQUIT, SIGTERM
        (_, 0xC000_013A | 0x4001_0004 | 0xC000_026B) | (129 | 130 | 131 | 143, _) => "The game was ended from outside.",
        (137, _) => "The system or another program ended the game. The system does that when memory runs out.",
        (_, 0xC000_0017 | 0xC000_012D) => "Windows ran out of memory. Close other programs and try again.",
        // a DLL that is not there, is not one, lacks a function or does not start
        (_, 0xC000_0135 | 0xC000_007B | 0xC000_0139 | 0xC000_0142) => {
            "Windows could not load a file the game needs. Build the game again in Setup."
        }
        (71 | 129..=192, _) | (_, 0x8000_0000..) => "The game crashed.",
        _ => "The game ended with an error.",
    })
}

/// The last FATAL line of a log, short enough to show.
fn fatal_line(text: &str) -> Option<String> {
    let line = text.lines().rev().find_map(|l| l.find("FATAL: ").map(|at| l[at..].trim_end()))?;
    Some(match line.char_indices().nth(300) {
        Some((cut, _)) => format!("{}…", &line[..cut]),
        None => line.to_string(),
    })
}

/// What the game is told of the graphics card its settings file asks for. A number (`gpu_index`, up to 0.4.3) is a place
/// in the list of whoever saved it, the game's menu or this launcher: the game gets this launcher's reading of it, and
/// takes it for a choice only when the two agree (runtime/vk_device.c cards_wanted). A game built by 0.4.3 or older finds
/// a card by a part of its name and does not know "name (2)", the second of two equal cards: it gets the name alone.
fn gpu_env(settings: &std::collections::BTreeMap<String, String>, older_game: bool,
           cards: impl FnOnce() -> Vec<crate::system::Gpu>) -> Option<(&'static str, String)> {
    if let Some(number) = settings.get(crate::settings::OLD_GPU) {
        let card = cards().into_iter().nth(number.parse().ok()?)?;
        return Some(("AOD_GPU_NUMBER_NAME", card.label));
    }
    let name = settings.get("gpu_name").filter(|_| older_game)?;
    let (stem, rest) = name.rsplit_once(" (")?;
    let digits = rest.strip_suffix(')')?;
    (!digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit())).then(|| ("HWAOI_GPU_NAME", stem.to_string()))
}

/// The events the game watches for: those of the list in recomplauncher.json, whose numbers and texts are RecompLauncher's
/// business. They come from here, so a longer list needs no new build of the game (runtime/achievements.c).
fn achievements() -> String {
    let list: Vec<serde_json::Value> = serde_json::from_str(include_str!("../../../../packaging/achievements.json"))
        .expect("packaging/achievements.json");
    list.iter().filter_map(|a| a["event"].as_str()).collect::<Vec<_>>().join(",")
}

fn begin_log(mut log: &std::fs::File, built: &config::Built) {
    let _ = std::io::Write::write_all(&mut log, format!("[launcher] {}\n", built.line()).as_bytes());
}

/// Starts the game. The caller waits for its end and starts it again when the in-game menu's Restart asks for it.
pub fn launch(cfg: &Config, paths: &Paths, bigpicture: bool, handoff: Option<&crate::nintendo::Handoff>,
              copy: Option<&Path>, dlss: Option<&Path>) -> Result<Launched, LaunchError> {
    let copy = copy.map(std::path::absolute).transpose().map_err(|e| LaunchError::Other(e.to_string()))?;
    let dlss = dlss.map(std::path::absolute).transpose().map_err(|e| LaunchError::Other(e.to_string()))?;
    check(cfg, paths, copy.as_deref())?;
    // The child runs from its bin directory. Resolve CLI-relative paths before changing
    // its working directory, including resource and save paths passed in the environment.
    let output = std::path::absolute(cfg.output(paths)).map_err(|e| LaunchError::Other(e.to_string()))?;
    let exe = paths::game_exe(&output);
    let bin = paths::game_bin_dir(&output);
    let translator = bin.join("xlate-managed-irbanks").join(if cfg!(windows) { "totk_xlate.exe" } else { "totk_xlate" });
    if !translator.is_file() {
        return Err(LaunchError::NotBuilt("The shader translator is missing: open Setup and continue the build".into()));
    }
    // Saves and logs put aside for a first build that was killed before it could put them back (prepare.rs).
    for line in crate::prepare::put_back_kept_files(&output) {
        eprintln!("Age of Decomp: {line}");
    }
    let logs = paths::game_logs_dir(&output);
    std::fs::create_dir_all(&logs).map_err(|e| LaunchError::Other(e.to_string()))?;
    let saves = paths::saves_dir(&output);
    std::fs::create_dir_all(&saves).map_err(|e| LaunchError::Other(e.to_string()))?;
    // A game folder without a save takes the one of a folder this PC used before: the standalone launcher's, or the
    // folder the game was built into until now (saves.rs). A copy that fails does not stop the game.
    match crate::saves::adopt_for(cfg, &output) {
        Ok(Some(from)) => eprintln!("Age of Decomp: this game folder had no save yet: copied the one from {}", from.display()),
        Ok(None) => {}
        Err(e) => eprintln!("Age of Decomp: the save of an earlier game folder could not be copied ({e}); the game starts without it"),
    }
    crate::settings::retire_values(&paths::game_ini(&output)).map_err(LaunchError::Other)?;
    paths::prune_logs(&logs, "game", paths::LOGS_KEPT - 1);
    let (log_path, log) = paths::new_log(&logs, "game").map_err(|e| LaunchError::Other(e.to_string()))?;
    let log2 = log.try_clone().map_err(|e| LaunchError::Other(e.to_string()))?;
    // The log's first line; the game writes on after it, through the same file.
    let built = config::Built::of(&output, paths.engine.as_deref());
    begin_log(&log, &built);

    let mut cmd = Command::new(&exe);
    paths::pc_env(&mut cmd).arg("--play-experimental").current_dir(&bin);
    // Values that would lock a row of the in-game menu are left to hwaoi.ini, except fullscreen in Big Picture mode.
    for setting in ["INPUT_SCRIPT", "INPUT_RECORD", "INPUT_FEED", "XLATE_ID", "PIPE_SYNC", "PIPE_SKIP", "PIPE_PREBUILD"] {
        for prefix in ["HWAOI_", "DKB_", "TOTK_"] {
            cmd.env_remove(format!("{prefix}{setting}"));
        }
    }
    let p = |x: &Path| x.to_string_lossy().into_owned();
    let mut env: Vec<(&str, String)> = vec![
        ("HWAOI_GPU", "vulkan".into()),
        ("HWAOI_INPUT", "auto".into()),
        ("HWAOI_RUMBLE", "1".into()),
        ("HWAOI_PROGRESS", "1".into()),
        ("HWAOI_EXEFS", p(&output.join("work").join("game").join("exefs"))),
        // The resource cache where the game folder is now: the build bakes the folder it was made in, so without this
        // a moved or renamed game folder (another library folder, a backup put back elsewhere) ends with code 70.
        ("HWAOI_ROMFS", p(&output.join("work").join("game").join("romfs"))),
        ("HWAOI_PROFILE_DIR", p(&saves)),
        ("HWAOI_GSV_LOCAL_FRAME_POLICY", "1".into()),
        ("HWAOI_NATIVE_INFLATE", "1".into()),
        ("HWAOI_POOL_BACKPRESSURE", "1".into()),
        ("HWAOI_POOL_DIAG", "0".into()),
        ("HWAOI_IR_BANKS", "1".into()),
        ("HWAOI_XLATE", p(&translator)),
        ("HWAOI_CORE_STALL_DIAG", "0".into()),
        ("DKB_SHADER_FAILURE_DUMP", p(&output.join("work").join("reports").join("shader-failures"))),
        ("HWAOI_PIPE_SYNC", "0".into()),
        // PIPE_PREBUILD and PIPE_SKIP are not set here: that would lock their rows in the game's menu. The runtime has the
        // defaults (on; strict, which a game built before 0.4.10 sets by itself), and hwaoi.ini decides.
    ];
    if cfg!(windows) {
        env.push(("HWAOI_ZLIB_DLL", p(&bin.join("zlib1.dll"))));
    } else {
        // The native inflate loads the system zlib by absolute path; without one the game decompresses as on Switch.
        match system_zlib() {
            Some(z) => env.push(("HWAOI_ZLIB_DLL", p(&z))),
            None => env.push(("HWAOI_NATIVE_INFLATE", "0".into())),
        }
        // XWayland, as upstream's Linux play script did: native Wayland on NVIDIA ended the game when the window
        // size changed. A value the player set wins.
        if std::env::var_os("SDL_VIDEODRIVER").is_none() && std::env::var_os("DISPLAY").is_some() {
            env.push(("SDL_VIDEODRIVER", "x11".into()));
        }
    }
    if bigpicture {
        env.push(("HWAOI_FULLSCREEN", "1".into()));
    }
    let settings = crate::settings::read(cfg, paths);
    env.extend(gpu_env(&settings, built.older(), crate::system::gpus));
    for (k, v) in env {
        cmd.env(k, v);
    }
    if let Some(engine) = &paths.engine {
        let helper = engine.join("nintendo/AgeOfDecomp.Nintendo.exe");
        if cfg!(windows) && helper.is_file() { cmd.env("AOD_NINTENDO_BRIDGE", helper); }
        // NVIDIA DLSS (temporal = dlss): NVIDIA Streamline's signed DLLs ship in the engine bundle.
        let streamline = engine.join("streamline");
        if cfg!(windows) && streamline.join("sl.interposer.dll").is_file() { cmd.env("HWAOI_DLSS_DIR", streamline); }
    }
    // The player's own nvngx_dlss.dll (never shipped by us): RecompLauncher's nvidia.dlss input, else <data>/ngx.
    let own = crate::dlss::file(paths, crate::dlss::Kind::Dlss);
    if let Some(ngx) = dlss.as_deref().filter(|d| d.is_file()).or_else(|| own.is_file().then_some(own.as_path())) {
        cmd.env("HWAOI_DLSS_NGX", ngx);
    }
    // NVIDIA's frame generation file (frame_gen), the player's own too: in <data>/ngx, whoever fetched the other one.
    let frame_gen = crate::dlss::file(paths, crate::dlss::Kind::FrameGen);
    if frame_gen.is_file() {
        cmd.env("HWAOI_FRAME_GEN_NGX", frame_gen);
    }
    // Started from RecompLauncher with achievements on (RL_SESSION), or to try them without it: the events of the list.
    if ["RL_SESSION", "RL_ACH_TEST"].iter().any(|v| std::env::var_os(v).is_some_and(|x| !x.is_empty())) {
        cmd.env("HWAOI_ACHIEVEMENTS", achievements());
    }
    cmd.env_remove("AOD_NINTENDO_HANDOFF");
    if let Some(handoff) = handoff { handoff.pass_to(&mut cmd); }
    cmd.env("AOD_RESTART_EXIT", RESTART_EXIT.to_string());
    // The copy where the player keeps it now (checked above to be the one of the build); else where it was.
    match &copy {
        Some(c) => { cmd.env("HWAOI_NUP_PATH", c); }
        None => { cmd.env_remove("HWAOI_NUP_PATH"); }
    }
    cmd.stdin(Stdio::null()).stdout(Stdio::from(log)).stderr(Stdio::from(log2));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW: no console; the game opens its own window
    }
    let child = cmd.spawn().map_err(|e| LaunchError::Other(format!("Could not start the game: {e}")))?;
    let window = Arc::new(GameWindow::default());
    #[cfg(windows)]
    watch_window(child.id(), &exe, window.clone());
    #[cfg(not(windows))]
    watch_window(&log_path, window.clone());
    Ok(Launched { child, log: log_path, started: Instant::now(), settings, window, built })
}

/// The game opens its window behind the others without taking focus, and reads no controller until that window is in
/// the foreground (runtime gfx_window_win.c, input.c `pad_focus_gate`): a player who pressed Play with a pad saw the
/// game ignore it until they clicked the window (player reports RL-10, RL-7). This process may set the foreground at
/// Play (the player just used our window, or RecompLauncher started us from its own), so it lets the game take it
/// (the runtime's own call in Big Picture) and brings the game's window up as soon as it shows. That is for as long as the
/// game runs: a first start on a slow PC takes minutes.
#[cfg(windows)]
fn watch_window(pid: u32, exe: &Path, game: Arc<GameWindow>) {
    use windows_sys::Win32::Foundation::{CloseHandle, HWND, LPARAM};
    use windows_sys::Win32::System::Threading::{OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, QueryFullProcessImageNameW};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        AllowSetForegroundWindow, BringWindowToTop, EnumWindows, GW_OWNER, GetForegroundWindow, GetWindow,
        GetWindowThreadProcessId, IsWindowVisible, SetForegroundWindow,
    };
    struct Find {
        exe: std::path::PathBuf,
        /// The game's process, and those already seen to be other programs.
        game: Vec<u32>,
        others: Vec<u32>,
        window: HWND,
    }
    /// The game that has run itself again (`kill_tree`) has its window in a process of its own.
    fn runs(pid: u32, exe: &Path) -> bool {
        let mut name = [0u16; 2048];
        let mut len = name.len() as u32;
        // SAFETY: a handle of our own, closed here; the buffer has the length the call is told.
        let known = unsafe {
            let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if process.is_null() { return false; }
            let known = QueryFullProcessImageNameW(process, 0, name.as_mut_ptr(), &mut len) != 0;
            CloseHandle(process);
            known
        };
        known && std::fs::canonicalize(String::from_utf16_lossy(&name[..len as usize])).is_ok_and(|p| p == exe)
    }
    // The game's main window: visible, top-level, of the game's process, with no owner (the software keyboard has one).
    unsafe extern "system" fn each(window: HWND, find: LPARAM) -> windows_sys::core::BOOL {
        let find = unsafe { &mut *(find as *mut Find) };
        if unsafe { IsWindowVisible(window) } == 0 || !unsafe { GetWindow(window, GW_OWNER) }.is_null() {
            return 1;
        }
        let mut pid = 0u32;
        unsafe { GetWindowThreadProcessId(window, &mut pid) };
        if !find.game.contains(&pid) && !find.others.contains(&pid) {
            if runs(pid, &find.exe) { find.game.push(pid) } else { find.others.push(pid) }
        }
        if find.game.contains(&pid) {
            find.window = window;
            return 0;
        }
        1
    }
    unsafe { AllowSetForegroundWindow(pid) };
    let exe = std::fs::canonicalize(exe).unwrap_or_else(|_| exe.to_path_buf());
    // The window shows after the first pipelines are built, which takes longer on a first, cold start. Windows itself
    // refuses the foreground once the player has turned to another program meanwhile: the taskbar button flashes then.
    std::thread::spawn(move || {
        let mut find = Find { exe, game: vec![pid], others: Vec::new(), window: std::ptr::null_mut() };
        while !game.ended.load(Ordering::SeqCst) {
            unsafe { EnumWindows(Some(each), &mut find as *mut Find as LPARAM) };
            if !find.window.is_null() {
                unsafe {
                    if GetForegroundWindow() != find.window {
                        BringWindowToTop(find.window);
                        SetForegroundWindow(find.window);
                    }
                }
                game.opened.store(true, Ordering::SeqCst);
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    });
}

/// What the runtime writes once the game's window is there (gfx_present.c gfx_window_start, gfx_window_focus_changed).
#[cfg(any(test, not(windows)))]
const WINDOW_LINE: &[u8] = b"[host] gfx: window ";

/// Whether the log has said so in what was written since the last look; `tail` keeps the end of that for the next one.
#[cfg(any(test, not(windows)))]
fn window_in_log(log: &mut impl std::io::Read, tail: &mut Vec<u8>) -> bool {
    let _ = log.read_to_end(tail);
    if tail.windows(WINDOW_LINE.len()).any(|w| w == WINDOW_LINE) {
        return true;
    }
    tail.drain(..tail.len().saturating_sub(WINDOW_LINE.len()));
    false
}

/// Elsewhere the desktop puts a new window in front by itself; the game's log says when there is one.
#[cfg(not(windows))]
fn watch_window(log: &Path, game: Arc<GameWindow>) {
    let Ok(mut log) = std::fs::File::open(log) else { return };
    std::thread::spawn(move || {
        let mut tail = Vec::new();
        while !game.ended.load(Ordering::SeqCst) {
            if window_in_log(&mut log, &mut tail) {
                game.opened.store(true, Ordering::SeqCst);
                return;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    });
}

/// Linux: the 64-bit system zlib (`libz.so.1`), from the usual library folders (multiarch first, so a 32-bit copy in
/// /usr/lib on Fedora is never picked), else from the loader cache.
fn system_zlib() -> Option<std::path::PathBuf> {
    for dir in ["/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu", "/usr/lib64", "/lib64", "/usr/lib", "/lib"] {
        let lib = Path::new(dir).join("libz.so.1");
        if lib.is_file() {
            return Some(lib);
        }
    }
    let out = Command::new("ldconfig").arg("-p").output().or_else(|_| Command::new("/sbin/ldconfig").arg("-p").output()).ok()?;
    let text = String::from_utf8_lossy(&out.stdout);
    let line = text.lines().find(|l| l.trim_start().starts_with("libz.so.1 ") && l.contains("x86-64"))?;
    let lib = std::path::PathBuf::from(line.rsplit("=> ").next()?.trim());
    lib.is_file().then_some(lib)
}

/// The end of a log as text: its last `max` bytes, without the line the cut fell in. Read as bytes from the end: a
/// game log can be many megabytes and can hold bytes that are not UTF-8 (a file name in another code page).
pub fn log_end(log: &Path, max: u64) -> Option<String> {
    use std::io::{Read, Seek, SeekFrom};
    let mut file = std::fs::File::open(log).ok()?;
    let size = file.metadata().ok()?.len();
    file.seek(SeekFrom::Start(size.saturating_sub(max))).ok()?;
    let mut bytes = Vec::new();
    file.take(max).read_to_end(&mut bytes).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    if size <= max {
        return Some(text.into_owned());
    }
    Some(text.split_once('\n').map(|(_, whole)| whole.to_string()).unwrap_or_default())
}

/// The mean FPS the runtime reports when it exits ("frametime: exit: … mean 59.9 fps"), if any.
pub fn session_fps(log: &Path) -> Option<f64> {
    let text = log_end(log, 64 * 1024)?;
    let line = text.lines().rev().find(|l| l.contains("frametime: exit:"))?;
    let at = line.find("mean ")? + 5;
    line[at..].split_whitespace().next()?.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_game_is_told_which_card_a_number_is_here() {
        let cards = || {
            ["Intel(R) Graphics", "RTX 5070 Ti"].into_iter().zip(0..).map(|(name, index)| crate::system::Gpu {
                index, name: name.into(), label: name.into(), vendor: String::new(),
                rank: 1, missing: None,
            }).collect()
        };
        let of = |key: &str, value: &str, older| gpu_env(&[(key.to_string(), value.to_string())].into(), older, cards);
        assert_eq!(of("gpu_index", "1", false), Some(("AOD_GPU_NUMBER_NAME", "RTX 5070 Ti".to_string())));
        assert_eq!(of("gpu_index", "2", false), None);
        assert_eq!(of("gpu_index", "x", true), None);
        assert_eq!(of("gpu_name", "RTX 5070 Ti (2)", false), None);
        assert_eq!(of("gpu_name", "RTX 5070 Ti (2)", true), Some(("HWAOI_GPU_NAME", "RTX 5070 Ti".to_string())));
        assert_eq!(of("gpu_name", "RX 6800 XT (RADV NAVI21)", true), None);
        assert_eq!(of("fov", "100", true), None);
    }

    fn built(version: &str, newer: Option<&str>) -> config::Built {
        config::Built { version: Some(version.into()), engine: Some("1a2b3c4d".into()), newer: newer.map(str::to_string) }
    }

    /// A program in the game's place, with a log of its own.
    fn started(name: &str, script: &str) -> Launched {
        let log = std::env::temp_dir().join(format!("aod-game-{name}-{}.log", std::process::id()));
        std::fs::write(&log, "[host] boot\n").unwrap();
        let mut cmd = Command::new(if cfg!(windows) { "cmd" } else { "sh" });
        let child = cmd.args([if cfg!(windows) { "/C" } else { "-c" }, script]).stdin(Stdio::null()).stdout(Stdio::null()).spawn();
        Launched { child: child.unwrap(), log, started: Instant::now(), settings: BTreeMap::new(), window: Arc::default(), built: built("0.4.9", None) }
    }

    #[test]
    fn only_a_game_the_player_closed_ends_without_a_word() {
        let say = |code: i32| end_text(Some(code), true, false);
        assert_eq!(say(0), None);
        assert_eq!(end_text(Some(0), false, false), Some("The game ended before its window opened."));
        assert_eq!(end_text(Some(0), false, true), Some("You stopped the game."));
        assert_eq!(end_text(None, true, false), Some("How the game ended is not known."));
        for code in (1..=255).chain([0xC000_0005u32, 0xC000_0135, 0x4001_0004, 0x8000_0003, u32::MAX].map(|c| c as i32)) {
            for opened in [true, false] {
                assert!(end_text(Some(code), opened, false).is_some(), "{code} says nothing");
            }
        }
        assert_eq!(say(70), Some("The game stopped on an error."));
        assert!(say(72).unwrap().starts_with("The graphics driver stopped the game."));
        assert!(say(73).unwrap().starts_with("The game is already running with the same saves."));
        for crash in [71, 0xC000_0005u32 as i32, 0xC000_0409u32 as i32, 128 + 11, 128 + 6] {
            assert_eq!(say(crash), Some("The game crashed."), "{crash}");
        }
        assert!(say(0xC000_0135u32 as i32).unwrap().contains("could not load a file"));
        #[cfg(windows)]
        assert!([1, -1].iter().all(|&c| say(c).unwrap().starts_with("Another program ended the game")));
        assert!(say(128 + 9).unwrap().contains("memory runs out"));
        assert_eq!(say(128 + 15), Some("The game was ended from outside."));
        assert_eq!([70, -1073741819, 139, 1].map(code_text), ["70", "0xC0000005", "139 (signal 11)", "1"]);
    }

    /// GitHub #149: the log ended in the middle of the start, and nothing said how.
    #[test]
    fn the_games_log_ends_with_its_exit_code_and_time() {
        let mut l = started("end", "exit 71");
        let code = l.wait(&AtomicBool::new(false), || panic!("no window here"));
        assert_eq!(code, Some(71));
        let log = std::fs::read_to_string(&l.log).unwrap();
        let line = log.strip_prefix("[host] boot\n").unwrap();
        assert!(line.starts_with(&format!("[launcher] Age of Decomp {}: the game ended with code 71 after ", crate::VERSION)), "{line}");
        assert!(line.ends_with(" s, before its window opened\n"), "{line}");
        std::fs::remove_file(&l.log).unwrap();
    }

    /// GitHub #201: launcher 0.4.9, a game built before 0.4.0, and nothing in the log said so.
    #[test]
    fn the_games_log_says_which_version_built_it() {
        let mut l = started("older", "exit 0");
        l.built = built("0.3.9", Some("5e6f7a8b"));
        let log = std::fs::File::create(&l.log).unwrap();
        begin_log(&log, &l.built);
        let mut game = Command::new(if cfg!(windows) { "cmd" } else { "sh" });
        game.args([if cfg!(windows) { "/C" } else { "-c" }, "echo the game"]).stdout(Stdio::from(log)).status().unwrap();
        l.wait(&AtomicBool::new(false), || {});
        let log = std::fs::read_to_string(&l.log).unwrap();
        let lines: Vec<&str> = log.lines().collect();
        assert_eq!(lines[..2], [format!("[launcher] Age of Decomp {} starts a game built by 0.3.9 (engine 1a2b3c4d), not by its own engine \
                                          (5e6f7a8b): rebuild the game to get what has changed since", crate::VERSION).as_str(), "the game"]);
        assert!(lines[2].ends_with("; the game was built by 0.3.9 (engine 1a2b3c4d) and not rebuilt since"), "{log}");
        std::fs::remove_file(&l.log).unwrap();
    }

    #[test]
    fn a_game_that_never_opens_its_window_can_be_stopped() {
        // As the game that ran itself again: the program started here only waits for another one.
        let mut l = started("stop", if cfg!(windows) { "ping -n 60 127.0.0.1" } else { "sleep 60" });
        let stop = Arc::new(AtomicBool::new(false));
        let press = stop.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(300));
            press.store(true, Ordering::SeqCst);
        });
        let code = l.wait(&stop, || panic!("no window here"));
        assert!(l.started.elapsed() < Duration::from_secs(20) && code != Some(0), "{code:?}");
        assert!(std::fs::read_to_string(&l.log).unwrap().ends_with("before its window opened, stopped by the player\n"));
        let end = l.end(code, true).unwrap();
        assert_eq!((end.text.as_str(), end.code, end.stopped), ("You stopped the game.", None, true));
        std::fs::remove_file(&l.log).unwrap();
    }

    #[test]
    fn the_end_shows_the_last_fatal_line_and_a_lost_graphics_device() {
        let mut l = started("fatal", "exit 70");
        let code = l.wait(&AtomicBool::new(false), || {});
        std::fs::write(&l.log, "FATAL: an older line\n[host] x\nFATAL: vk: upload submit failed (-4)\n[host] fatal: memory\n").unwrap();
        let end = l.end(code, false).unwrap();
        assert_eq!(end.fatal.as_deref(), Some("FATAL: vk: upload submit failed (-4)"));
        assert!(end.text.starts_with("The graphics driver stopped the game.") && end.code.as_deref() == Some("70"), "{end:?}");
        std::fs::write(&l.log, format!("FATAL: {}\n", "é".repeat(400))).unwrap();
        let end = l.end(code, false).unwrap();
        assert_eq!((end.text.as_str(), end.fatal.unwrap().chars().count()), ("The game stopped on an error.", 301));
        std::fs::remove_file(&l.log).unwrap();
    }

    #[test]
    fn the_log_says_when_the_games_window_is_there() {
        let mut tail = Vec::new();
        assert!(!window_in_log(&mut &b"[host] gfx: monitor refresh rate 60.000 Hz\nFATAL: gfx: window creation failed\n[host] gfx: win"[..], &mut tail));
        assert!(window_in_log(&mut &b"dow 1920x1080 at DPI 144, swapchain 1920x1080 format 44\n"[..], &mut tail), "a line cut by the look");
        let runtime = include_str!("../../../../engine/source/runtime/gfx_present.c");
        assert!(runtime.contains("rt_log(\"gfx: window %dx%d at DPI"), "the runtime still writes the line");
    }

    #[cfg(windows)]
    #[test]
    fn a_running_program_is_seen_as_in_use() {
        assert!(in_use(&std::env::current_exe().unwrap()));
        let copy = std::env::temp_dir().join(format!("aod-in-use-{}.exe", std::process::id()));
        std::fs::write(&copy, "not running").unwrap();
        assert!(!in_use(&copy) && !in_use(&copy.with_extension("missing")));
        std::fs::remove_file(copy).unwrap();
    }

    #[test]
    fn restart_only_on_its_code_after_a_few_seconds() {
        let mut l = started("restart", "exit 0");
        let _ = l.child.wait();
        let ago = |s| Instant::now().checked_sub(Duration::from_secs(s)).unwrap();
        l.started = ago(10);
        assert!(l.wants_restart(Some(RESTART_EXIT)));
        assert!(!l.wants_restart(Some(0)));
        assert!(!l.wants_restart(Some(64)));
        assert!(!l.wants_restart(None));
        l.started = ago(1);
        assert!(!l.wants_restart(Some(RESTART_EXIT)), "a game that asks again at once is not started again");
        std::fs::remove_file(&l.log).unwrap();
    }

    #[test]
    fn launch_error_exit_codes_do_not_depend_on_message() {
        assert_eq!(LaunchError::NotBuilt("anything".into()).exit_code(), 64);
        assert_eq!(LaunchError::GameFile("anything".into()).exit_code(), 65);
        assert_eq!(LaunchError::Other("game file incomplete".into()).exit_code(), 1);
    }

    #[test]
    fn the_end_of_a_log_is_read_as_bytes_and_in_whole_lines() {
        let file = std::env::temp_dir().join(format!("aod-log-end-{}.log", std::process::id()));
        let mut bytes = b"first line\nsecond \xff line\n".to_vec();
        bytes.extend_from_slice(b"[host] frametime: exit: 987 frames in 22.3 s, mean 44.3 fps, 1% low\nlast\n");
        std::fs::write(&file, &bytes).unwrap();
        assert_eq!(session_fps(&file), Some(44.3));
        let all = log_end(&file, 4096).unwrap();
        assert!(all.starts_with("first line\n") && all.contains("second \u{fffd} line"));
        // A cut inside a line gives that line up.
        assert_eq!(log_end(&file, 8).unwrap(), "last\n");
        assert_eq!(log_end(&file, 3).unwrap(), "");
        assert!(log_end(&file.with_extension("missing"), 16).is_none());
        std::fs::remove_file(file).unwrap();
    }

    #[test]
    fn identity_requires_header_toc_and_size() {
        let id = aod_nup::Identity { header: "a".into(), toc: "b".into(), size: 42 };
        assert!(same_identity(&serde_json::json!({"header": "a", "toc": "b", "size": 42}), &id));
        assert!(!same_identity(&serde_json::json!({"header": "a", "toc": "c", "size": 42}), &id));
        assert!(!same_identity(&serde_json::Value::Null, &id));
    }
}
