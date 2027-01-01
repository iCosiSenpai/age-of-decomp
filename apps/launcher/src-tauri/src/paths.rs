//! Where things live. Release layout (Windows zip / Linux AppImage AppDir):
//!   AgeOfDecomp(.exe)  aod-cli(.exe)  engine/ (staged engine bundle)  recomplauncher.json  licenses/
//! Launcher data: AOD_DATA_DIR, else RecompLauncher's `{data}` folder (RECOMPLAUNCHER_DATA, which it sets for the game
//! and the setup step, so all we write stays in the game's folder), else `data/` next to the program when
//! `portable.txt` is there, else %LOCALAPPDATA%\AgeOfDecomp (Windows) / $XDG_DATA_HOME/AgeOfDecomp (Linux).

use std::ffi::OsString;
use std::path::{Path, PathBuf};

#[derive(Clone, Debug)]
pub struct Paths {
    pub exe_dir: PathBuf,
    pub data: PathBuf,
    pub engine: Option<PathBuf>,
}

fn engine_ok(dir: &Path) -> bool {
    dir.join("bundle.json").is_file() || dir.join("source/tools/hwaoi.py").is_file()
}

impl Paths {
    pub fn detect() -> Paths {
        let exe = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("."));
        let exe_dir = exe.parent().map(Path::to_path_buf).unwrap_or_else(|| PathBuf::from("."));
        let portable = exe_dir.join("portable.txt").is_file();
        let data = data_dir(std::env::var_os("AOD_DATA_DIR"), std::env::var_os("RECOMPLAUNCHER_DATA"), portable, &exe_dir);
        Paths { engine: find_engine(&exe_dir), exe_dir, data }
    }

    /// The launcher's data is beside the program (`portable.txt`): the two move together.
    pub fn portable(&self) -> bool {
        self.data == self.exe_dir.join("data")
    }
    pub fn config_file(&self) -> PathBuf {
        self.data.join("launcher.json")
    }
    pub fn default_game_dir(&self) -> PathBuf {
        self.data.join("game")
    }
    pub fn logs(&self) -> PathBuf {
        self.data.join("logs")
    }
    pub fn pending_ini(&self) -> PathBuf {
        self.data.join("hwaoi.pending.ini")
    }
}

/// The launcher's data folder from its sources, in order (an empty variable counts as unset). A relative one is taken
/// from the folder this program was started in, once: the game and the setup run in folders of their own, and get it
/// whole.
fn data_dir(aod: Option<OsString>, recomplauncher: Option<OsString>, portable: bool, exe_dir: &Path) -> PathBuf {
    let whole = |d: OsString| std::path::absolute(&d).unwrap_or_else(|_| PathBuf::from(d));
    if let Some(d) = aod.filter(|d| !d.is_empty()) {
        whole(d)
    } else if let Some(d) = recomplauncher.filter(|d| !d.is_empty()) {
        whole(d)
    } else if portable {
        exe_dir.join("data")
    } else {
        platform_data_dir().join("AgeOfDecomp")
    }
}

/// The standalone launcher's data folder (its settings, and the game folder it builds into by default), wherever
/// this run keeps its own.
pub fn standalone_data_dir() -> PathBuf {
    platform_data_dir().join("AgeOfDecomp")
}

/// RecompLauncher started this program: it installs, moves and updates its games itself, and names their data folder.
pub fn under_recomplauncher() -> bool {
    std::env::var_os("RECOMPLAUNCHER").is_some() || std::env::var_os("RECOMPLAUNCHER_DATA").is_some_and(|d| !d.is_empty())
}

fn platform_data_dir() -> PathBuf {
    if cfg!(windows) {
        std::env::var_os("LOCALAPPDATA").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."))
    } else {
        unix_data_dir(std::env::var_os("XDG_DATA_HOME"), std::env::var_os("HOME"))
    }
}

/// `$XDG_DATA_HOME`, else `$HOME/.local/share`. The XDG Base Directory specification ignores an empty or relative
/// `XDG_DATA_HOME` (a desktop file or a script can set it to ""): taken as it is, the data folder, the game folder and
/// the logs would be made relative to whatever folder the launcher was started from.
fn unix_data_dir(xdg_data_home: Option<OsString>, home: Option<OsString>) -> PathBuf {
    let absolute = |v: OsString| Some(PathBuf::from(v)).filter(|p| p.is_absolute());
    xdg_data_home.and_then(absolute)
        .or_else(|| home.and_then(absolute).map(|h| h.join(".local/share")))
        .unwrap_or_else(|| PathBuf::from("."))
}

/// The engine bundle: AOD_ENGINE_DIR, `engine/` beside the program, the AppImage layout, or (development) the
/// repository's `out/engine/<os>` found by walking up from the program.
fn find_engine(exe_dir: &Path) -> Option<PathBuf> {
    find_engine_from(exe_dir, std::env::var_os("AOD_ENGINE_DIR").map(PathBuf::from))
}

fn find_engine_from(exe_dir: &Path, configured: Option<PathBuf>) -> Option<PathBuf> {
    if let Some(d) = configured
        && engine_ok(&d)
    {
        return Some(std::path::absolute(&d).unwrap_or(d));   // the setup runs the engine from its own folder
    }
    let os = if cfg!(windows) { "windows" } else { "linux" };
    let mut candidates = vec![exe_dir.join("engine"), exe_dir.join("../lib/age-of-decomp/engine")];
    for anc in exe_dir.ancestors().take(8) {
        if anc.join("engine/source/VERSION").is_file() && anc.join("apps/launcher").is_dir() {
            candidates.push(anc.join("out").join("engine").join(os));
        }
    }
    candidates.into_iter().find(|c| engine_ok(c)).map(|c| plain(c.canonicalize().unwrap_or(c)))
}

/// A canonical path without the Windows `\\?\` prefix (Python and child programs get ordinary paths).
pub fn plain(p: PathBuf) -> PathBuf {
    let s = p.to_string_lossy().into_owned();
    match s.strip_prefix(r"\\?\") {
        Some(rest) if !rest.starts_with("UNC") => PathBuf::from(rest),
        _ => p,
    }
}

/// The built game's folder inside a game output directory (engine layout).
pub fn game_bin_dir(output: &Path) -> PathBuf {
    output.join("work").join("build").join("hwaoi196608")
}

pub fn game_exe(output: &Path) -> PathBuf {
    game_bin_dir(output).join(if cfg!(windows) { "hwaoi.exe" } else { "hwaoi" })
}

pub fn game_ini(output: &Path) -> PathBuf {
    game_bin_dir(output).join("hwaoi.ini")
}

pub fn saves_dir(output: &Path) -> PathBuf {
    output.join("work").join("saves").join("hwaoi196608")
}

pub fn game_logs_dir(output: &Path) -> PathBuf {
    output.join("logs")
}

/// Gives a program the launcher starts (the game, the setup, the PC's opener and browser) the environment the PC had.
/// The Linux AppImage's AppRun points GTK, GIO and GdkPixbuf at the window's own libraries in usr/ (#51) and names
/// what it changed in `AOD_WINDOW_ENV`, with each value the PC had in `AOD_PC_<name>`; a program of the PC's would
/// otherwise load modules built for another GLib and GTK. Nothing changes where AppRun did not start the launcher.
pub fn pc_env(cmd: &mut std::process::Command) -> &mut std::process::Command {
    if let Ok(names) = std::env::var("AOD_WINDOW_ENV") {
        for name in names.split_whitespace() {
            let saved = format!("AOD_PC_{name}");
            match std::env::var_os(&saved) {
                Some(value) => cmd.env(name, value),
                None => cmd.env_remove(name),
            };
            cmd.env_remove(saved);
        }
        cmd.env_remove("AOD_WINDOW_ENV");
    }
    cmd
}

/// The player's RomFS mods, `<game>/mods/<name>/romfs/<the game's file paths>` (GitHub #67). The engine's
/// `runtime/romfs.c` finds this folder by itself, three levels above the game's program (`mods_dir` in hwaoi.ini
/// names another one, or `0` turns mods off); the setup keeps one made before the first build.
pub fn game_mods_dir(output: &Path) -> PathBuf {
    output.join("mods")
}

/// Writes a file whole or not at all: under a name of this process's and this call's own first (the window, aod-cli and
/// RecompLauncher can each write the same one, and two commands of the window at once), on the disk before it takes the
/// place of the one before. A power cut between the two left a file of zeros, which for the settings are no settings.
pub fn write_whole(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    use std::io::Write;
    static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(format!(".{}-{}.part", std::process::id(), NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)));
    let part = path.with_file_name(name);
    std::fs::File::create(&part).and_then(|mut file| file.write_all(bytes).and_then(|_| file.sync_all()))
        .and_then(|_| std::fs::rename(&part, path)).inspect_err(|_| {
            let _ = std::fs::remove_file(&part);
        })
}

/// A local timestamp-free, sortable stamp for file names (seconds since the Unix epoch).
pub fn stamp() -> String {
    let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    secs.to_string()
}

/// A new log file `<kind>-<stamp>.log` in `dir`, made for this run alone: two runs in the same second get
/// `<kind>-<stamp>-2.log` and so on, never each other's file.
pub fn new_log(dir: &Path, kind: &str) -> std::io::Result<(PathBuf, std::fs::File)> {
    let stamp = stamp();
    for n in 1u32.. {
        let path = dir.join(if n == 1 { format!("{kind}-{stamp}.log") } else { format!("{kind}-{stamp}-{n}.log") });
        match std::fs::OpenOptions::new().write(true).create_new(true).open(&path) {
            Ok(file) => return Ok((path, file)),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists && n < 1000 => continue,
            Err(e) => return Err(e),
        }
    }
    unreachable!()
}

/// How many logs of one kind a folder keeps: the newest, for crash reports (RecompLauncher sends the newest `.log`
/// under the install folder) and for a player who attaches the last few to an issue.
pub const LOGS_KEPT: usize = 10;

/// Removes the oldest `<kind>-<stamp>[-<n>].log` files of `dir` (the names [`new_log`] gives, and `launch-<stamp>.log`)
/// so that at most `keep` of that kind are left, and returns how many went. Every Play and every setup made one more
/// and none was ever removed, while a game log grows by megabytes an hour of play (GitHub #43: over 20 MB a session).
/// Files of other names are not touched; one that cannot be removed (a game still writing it) stays.
pub fn prune_logs(dir: &Path, kind: &str, keep: usize) -> usize {
    let Ok(entries) = std::fs::read_dir(dir) else { return 0 };
    let prefix = format!("{kind}-");
    let mut logs: Vec<((u64, u32), PathBuf)> = entries
        .filter_map(|e| e.ok())
        .filter(|e| e.file_type().is_ok_and(|t| t.is_file()))
        .filter_map(|e| {
            let name = e.file_name().into_string().ok()?;
            let rest = name.strip_prefix(&prefix)?.strip_suffix(".log")?;
            let (stamp, n) = rest.split_once('-').unwrap_or((rest, "1"));
            let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
            if !digits(stamp) || !digits(n) {
                return None;
            }
            Some(((stamp.parse().ok()?, n.parse().ok()?), e.path()))
        })
        .collect();
    if logs.len() <= keep {
        return 0;
    }
    logs.sort();
    let old = logs.len() - keep;
    logs.into_iter().take(old).filter(|(_, p)| std::fs::remove_file(p).is_ok()).count()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_newest_logs_of_a_kind_are_kept() {
        let dir = std::env::temp_dir().join(format!("aod-prune-logs-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        // 9 before 10 by number, not by text; -2 is the second log of its second.
        for name in ["game-9.log", "game-10.log", "game-10-2.log", "game-11.log", "launch-5.log", "launch-6.log",
                     "game-notes.log", "game-12.txt", "compiler.log", "game-x-1.log"] {
            std::fs::write(dir.join(name), "log").unwrap();
        }
        std::fs::create_dir_all(dir.join("game-1.log")).unwrap(); // a folder is never removed
        assert_eq!(prune_logs(&dir, "game", 2), 2);
        let mut left: Vec<String> =
            std::fs::read_dir(&dir).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
        left.sort();
        assert_eq!(left, ["compiler.log", "game-1.log", "game-10-2.log", "game-11.log", "game-12.txt", "game-notes.log",
                          "game-x-1.log", "launch-5.log", "launch-6.log"]);
        assert_eq!(prune_logs(&dir, "launch", 2), 0, "no more than it keeps: nothing goes");
        assert_eq!(prune_logs(&dir, "launch", 1), 1);
        assert!(dir.join("launch-6.log").is_file() && !dir.join("launch-5.log").exists());
        assert_eq!(prune_logs(&dir.join("missing"), "game", 0), 0);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_file_is_written_whole_or_stays_as_it_was() {
        let dir = std::env::temp_dir().join(format!("aod-write-whole-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let file = dir.join("data").join("launcher.json");
        write_whole(&file, b"one").unwrap();
        write_whole(&file, b"two").unwrap();
        assert_eq!(std::fs::read(&file).unwrap(), b"two");
        let taken = dir.join("data").join("a folder");
        std::fs::create_dir_all(taken.join("full")).unwrap();
        assert!(write_whole(&taken, b"three").is_err());
        assert!(taken.join("full").is_dir());
        assert_eq!(std::fs::read_dir(dir.join("data")).unwrap().count(), 2, "nothing half written stays");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn development_engine_requires_repository_markers() {
        let root = std::env::temp_dir().join(format!(
            "aod-engine-search-{}-{}",
            std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()
        ));
        let exe = root.join("apps/launcher/src-tauri/target/release");
        let engine = root.join("out/engine").join(if cfg!(windows) { "windows" } else { "linux" });
        std::fs::create_dir_all(&exe).unwrap();
        std::fs::create_dir_all(&engine).unwrap();
        std::fs::write(engine.join("bundle.json"), "{}").unwrap();
        assert!(find_engine_from(&exe, None).is_none());
        std::fs::create_dir_all(root.join("engine/source")).unwrap();
        std::fs::write(root.join("engine/source/VERSION"), "0\n").unwrap();
        assert_eq!(find_engine_from(&exe, None), Some(plain(engine.canonicalize().unwrap())));
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    #[cfg(unix)] // "/data/xdg" is absolute only there
    fn an_empty_or_relative_xdg_data_home_is_ignored() {
        let os = |s: &str| Some(OsString::from(s));
        assert_eq!(unix_data_dir(os("/data/xdg"), os("/home/p")), PathBuf::from("/data/xdg"));
        assert_eq!(unix_data_dir(os(""), os("/home/p")), PathBuf::from("/home/p/.local/share"));
        assert_eq!(unix_data_dir(os("relative/share"), os("/home/p")), PathBuf::from("/home/p/.local/share"));
        assert_eq!(unix_data_dir(None, os("/home/p")), PathBuf::from("/home/p/.local/share"));
        assert_eq!(unix_data_dir(None, os("")), PathBuf::from("."));
    }

    #[test]
    fn data_folder_follows_recomplauncher_after_our_own_override() {
        let exe = Path::new("release");
        let os = |s: &str| Some(OsString::from(s));
        let whole = |s: &str| std::path::absolute(s).unwrap();
        assert_eq!(data_dir(os("mine"), os("recompdata"), true, exe), whole("mine"));
        assert_eq!(data_dir(None, os("recompdata"), true, exe), whole("recompdata"));
        assert_eq!(data_dir(os(""), os("recompdata"), false, exe), whole("recompdata"));
        assert!(data_dir(os("mine"), None, false, exe).is_absolute(), "the game and the setup run in other folders");
        assert_eq!(data_dir(None, os(""), true, exe), exe.join("data"));
        assert_eq!(data_dir(None, None, false, exe), platform_data_dir().join("AgeOfDecomp"));
    }
}
