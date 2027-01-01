//! The one-time build of the game from the player's NUP, driven through the engine bundle's own workflow
//! (`source/compiler/backend.py build`). Its stage headers and progress lines become one overall fraction:
//!   [1/6] identity + tools → [2/6] ExeFS → [3/6] RomFS cache (`RomFS n/N`) → [3/6] DLC → [4/6] ARM64→C
//!   (`emitted n/N chunks`) → [5/6] compile + link (Ninja `[n/N]`) → [6/6] translator + settings → BUILD COMPLETE.
//! Re-running reuses every verified stage, so "stop" and "continue" are free.

use crate::config::Config;
use crate::paths::{self, Paths};
use aod_nup::payload::{self, Damage, Outcome, Piece};
use serde::Serialize;
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;

/// Share of the total time per stage, measured on a Core Ultra 7 265K (sync 43 s, RomFS 21 s, C 30 s, compile 298 s).
const WEIGHTS: [f64; 7] = [0.11, 0.01, 0.06, 0.005, 0.08, 0.73, 0.005];
pub const STAGE_TEXT: [&str; 7] = [
    "Checking the game files",
    "Extracting the game code",
    "Preparing the game resources",
    "Installing DLC",
    "Translating the ARM64 code to C",
    "Compiling for your PC",
    "Shaders and settings",
];

#[derive(Clone, Debug, Serialize)]
pub struct Event {
    pub kind: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stage: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fraction: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub line: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub elapsed_s: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub eta_s: Option<f64>,
    /// An error the launcher words itself, in the player's language (`text` stays the English one): "saves-not-back",
    /// with `path`, the folder the saves wait in (the build itself is complete); "copy-damaged", the player's .nup,
    /// with `missing_mb` when its end is missing.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub code: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub path: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub missing_mb: Option<u64>,
}

impl Event {
    fn new(kind: &'static str) -> Event {
        Event {
            kind, stage: None, fraction: None, text: None, line: None, elapsed_s: None, eta_s: None, code: None, path: None,
            missing_mb: None,
        }
    }
}

/// The files the game will read from the player's .nup while it plays (`aod_nup::payload`), which the engine leaves
/// unread: the last of them is read before anything is built, the rest while the engine compiles. A copy that stopped
/// before its end, or went bad on the drive, is then found here and not in the middle of a battle (GitHub #105). A copy
/// read whole once is remembered in `nup-checked.json` and not read again while it stays the same file.
struct CopyCheck {
    nup: PathBuf,
    pieces: Vec<Piece>,
    record: PathBuf,
    stamp: serde_json::Value,
    /// The engine has read what it needs from the .nup: a hard disk is not asked for two things at once.
    go: AtomicBool,
    stop: AtomicBool,
    done: AtomicU64,
    whole: AtomicBool,
    damage: Mutex<Option<Damage>>,
}

impl CopyCheck {
    /// None: this very file was read whole before, or it cannot be listed (the engine then says what is wrong with it).
    fn new(paths: &Paths, job: &Job) -> Option<CopyCheck> {
        let nup = aod_nup::Nup::open(&job.nup).ok()?;
        let update = job.update.as_ref().map(aod_nup::Nup::open).transpose().ok()?;
        let pieces = payload::pieces(&nup, update.as_ref(), &aod_nup::profile::GameProfile::hwaoi()).ok()?;
        let (record, stamp) = (paths.data.join("nup-checked.json"), copy_stamp(&nup)?);
        let known = fs::read(&record).ok().and_then(|b| serde_json::from_slice::<serde_json::Value>(&b).ok());
        (!pieces.is_empty() && known.as_ref() != Some(&stamp)).then(|| CopyCheck {
            nup: job.nup.clone(),
            pieces,
            record,
            stamp,
            go: AtomicBool::new(false),
            stop: AtomicBool::new(false),
            done: AtomicU64::new(0),
            whole: AtomicBool::new(false),
            damage: Mutex::new(None),
        })
    }

    fn read(&self, pieces: &[Piece], control: &Control, told: &mut dyn FnMut(f64)) -> Outcome {
        payload::check(&self.nup, pieces, &mut |done, total| {
            self.done.store(done, Ordering::SeqCst);
            told(done as f64 / total.max(1) as f64);
            !self.stop.load(Ordering::SeqCst) && !control.cancel.load(Ordering::SeqCst)
        })
    }

    /// All but the last file, beside the engine, which is stopped when one is damaged.
    fn read_rest(&self, control: &Control) {
        while !self.go.load(Ordering::SeqCst) {
            if self.stop.load(Ordering::SeqCst) || control.cancel.load(Ordering::SeqCst) {
                return;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        match self.read(&self.pieces[..self.pieces.len() - 1], control, &mut |_| {}) {
            Outcome::Whole => self.whole.store(true, Ordering::SeqCst),
            Outcome::Damaged(d) => {
                *self.damage.lock().unwrap() = Some(d);
                stop_engine(control);
            }
            Outcome::Stopped => {}
        }
    }

    /// How much of `read_rest` is done.
    fn share(&self) -> f64 {
        let total: u64 = self.pieces[..self.pieces.len() - 1].iter().map(|p| p.size).sum();
        self.done.load(Ordering::SeqCst) as f64 / total.max(1) as f64
    }

    fn remember(&self) {
        // Not written: the copy is only read again the next time.
        let _ = paths::write_whole(&self.record, self.stamp.to_string().as_bytes());
    }
}

/// What tells this file from another one, or from the same one copied again.
fn copy_stamp(nup: &aod_nup::Nup) -> Option<serde_json::Value> {
    let m = fs::metadata(nup.path()).ok()?;
    let ns = |t: std::io::Result<std::time::SystemTime>| {
        t.ok().and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok()).map(|d| d.as_nanos().to_string())
    };
    #[cfg(unix)]
    let file = { use std::os::unix::fs::MetadataExt; m.ino().to_string() };
    #[cfg(not(unix))]
    let file = ns(m.created()).unwrap_or_default();
    let id = nup.identity();
    Some(serde_json::json!({ "size": id.size, "header": id.header, "toc": id.toc, "modified": ns(m.modified())?, "file": file }))
}

/// The setup ends because the player's copy is damaged: `text` says how and what to do.
fn copy_damaged(d: &Damage, stage: u32, log: &Mutex<fs::File>, sink: &mut dyn FnMut(Event)) -> Result<(), String> {
    let _ = writeln!(log.lock().unwrap(), "Age of Decomp: {} ({}, {} bytes at the end are zero)", d.reason(), d.name, d.empty_end);
    let mut e = Event::new("error");
    e.text = Some(d.reason());
    e.stage = Some(stage);
    e.code = Some("copy-damaged");
    e.missing_mb = d.missing_mb();
    sink(e);
    Err(d.reason())
}

pub struct Job {
    pub nup: PathBuf,
    pub update: Option<PathBuf>,
    pub dlc: Option<PathBuf>,
    pub output: PathBuf,
    pub jobs: u32,
    pub resolution: String,
}

impl Job {
    pub fn from_config(cfg: &Config, paths: &Paths) -> Result<Job, String> {
        Ok(Job {
            nup: cfg.nup.as_ref().map(PathBuf::from).ok_or("Choose your game file first")?,
            update: cfg.update_nup.as_ref().map(PathBuf::from),
            dlc: cfg.dlc_nup.as_ref().map(PathBuf::from),
            output: cfg.output(paths),
            jobs: cfg.ui.jobs.min(8),
            // The size the player chose is in the settings file, and the engine leaves it alone. Named here, it was
            // written over what they had changed it to while the game was built.
            resolution: "auto".into(),
        })
    }
}

#[derive(Default)]
pub struct Control {
    pub cancel: AtomicBool,
    pub pid: AtomicU32,
}

#[cfg(windows)]
fn assign_job(child: &std::process::Child) -> Result<(), String> {
    use std::os::windows::io::AsRawHandle;
    use std::sync::OnceLock;
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOB_OBJECT_LIMIT_PRIORITY_CLASS, JobObjectExtendedLimitInformation,
        SetInformationJobObject,
    };
    use windows_sys::Win32::System::Threading::BELOW_NORMAL_PRIORITY_CLASS;

    static JOB: OnceLock<Result<usize, String>> = OnceLock::new();
    let handle = *JOB.get_or_init(|| unsafe {
        let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job.is_null() {
            return Err(format!("no build job: {}", std::io::Error::last_os_error()));
        }
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        // Below normal for the engine and everything it starts (Python, Ninja, clang, the shader preparation): an
        // automatic build uses all processors but one in eight (the engine's hostmem.build_threads), and the desktop,
        // a game or a call still gets the processor first.
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_PRIORITY_CLASS;
        limits.BasicLimitInformation.PriorityClass = BELOW_NORMAL_PRIORITY_CLASS;
        if SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        ) == 0 {
            let error = std::io::Error::last_os_error();
            CloseHandle(job);
            return Err(format!("the build job's limits: {error}"));
        }
        Ok(job as usize)
    }).as_ref().map_err(Clone::clone)?;
    if unsafe { AssignProcessToJobObject(handle as _, child.as_raw_handle() as _) } == 0 {
        return Err(format!("the engine's build job: {}", std::io::Error::last_os_error()));
    }
    Ok(())
}

fn stage_of(line: &str) -> Option<u32> {
    let rest = line.strip_prefix('[')?;
    let (n, tail) = rest.split_once("/6]")?;
    let n: u32 = n.parse().ok()?;
    Some(match n {
        1 | 2 => n,
        3 if tail.contains("DLC") => 4,
        3 => 3,
        4 => 5,
        5 => 6,
        6 => 7,
        _ => return None,
    })
}

/// "RomFS 201/2153, …", "emitted 200/362 chunks, …", "[12/485] CC …" → done/total.
fn sub_progress(stage: u32, line: &str) -> Option<f64> {
    let ratio = |s: &str| -> Option<f64> {
        let (a, b) = s.split_once('/')?;
        let a: f64 = a.trim().parse().ok()?;
        let b: f64 = b.trim().parse().ok()?;
        (b > 0.0).then(|| (a / b).clamp(0.0, 1.0))
    };
    match stage {
        3 => ratio(line.strip_prefix("RomFS ")?.split(',').next()?),
        5 => ratio(line.strip_prefix("emitted ")?.split(' ').next()?),
        6 => ratio(line.strip_prefix('[')?.split(']').next()?),
        _ => None,
    }
}

/// The file that says a game folder is built for this version (RecompLauncher's done marker).
pub fn ready_marker(output: &Path) -> PathBuf {
    output.join(format!("aod-ready-v{}.json", crate::config::prepare_version()))
}

/// Whether a line of the engine's output is one of work it does (a chunk translated, a file compiled or linked), not of
/// what it finds in place.
pub fn is_work(line: &str) -> bool {
    stage_of(line).is_none() && (sub_progress(5, line).is_some() || sub_progress(6, line).is_some())
}

fn overall(stage: u32, sub: f64) -> f64 {
    let i = (stage.clamp(1, 7) - 1) as usize;
    let before: f64 = WEIGHTS[..i].iter().sum();
    (before + WEIGHTS[i] * sub).clamp(0.0, 0.999)
}

/// The folder next to a game folder where its saves and logs wait while the engine builds: `<game folder>.kept`, on
/// the same disk, so they are moved there and never copied.
pub fn kept_dir(output: &Path) -> PathBuf {
    let mut name = output.file_name().map(|n| n.to_os_string()).unwrap_or_default();
    name.push(".kept");
    output.with_file_name(name)
}

/// What is in a game folder the engine has not built into yet.
#[derive(Default)]
struct Early {
    ini: bool,
    saves: bool,
    logs: bool,
    /// Files that are neither the game's nor a player's of this game. A link is one too: the player's own arrangement,
    /// never followed, never moved.
    others: Vec<PathBuf>,
}

/// Looks no further than the fourth file of `others`: the folder is somebody else's then, and can be a whole drive.
fn early_files(output: &Path) -> Result<Early, String> {
    let io = |e: std::io::Error| e.to_string();
    let (ini, saves) = (paths::game_ini(output), output.join("work").join("saves"));
    let (logs, mods) = (paths::game_logs_dir(output), paths::game_mods_dir(output));
    let mut found = Early::default();
    let mut stack = vec![output.to_path_buf()];
    while let Some(d) = stack.pop() {
        let inside = match fs::read_dir(&d) {
            Ok(inside) => inside,
            Err(e) if d == output => return Err(e.to_string()),
            Err(_) => { found.others.push(d); continue }   // a folder of the system's
        };
        for e in inside {
            if found.others.len() > 3 { return Ok(found); }
            let e = e.map_err(io)?;
            let kind = e.file_type().map_err(io)?;
            let p = e.path();
            if kind.is_symlink() {
                found.others.push(p);
            } else if kind.is_dir() {
                if p == saves || p == mods {
                    found.saves = true; // the whole folder is the player's (saves, mods): it moves as it is
                } else if p == logs {
                    found.logs = true;
                } else {
                    stack.push(p);
                }
            } else if p == ini {
                found.ini = true;
            } else if !(d == output && e.file_name() == ".hwaoi-compiler.lock") {
                found.others.push(p); // the lock is the engine's own, which it allows in an empty folder
            }
        }
    }
    Ok(found)
}

/// The folder has things of its own in it, so no game can be built there (`set_aside_early_files` stops the setup, and the
/// engine too): said where the player chooses it, before it becomes the launcher's game folder.
pub fn taken(output: &Path) -> bool {
    if output.join("hwaoi-compiler.json").is_file() || !output.is_dir() {
        return false;
    }
    if output.parent().is_none() {   // a whole drive, which the engine takes only when nothing at all is on it
        return output.read_dir().map_or(true, |mut inside| inside.next().is_some());
    }
    early_files(output).map_or(true, |found| !found.others.is_empty())
}

/// What may be in a game folder before its first build and is the player's, not a build's: settings (RecompLauncher
/// writes `hwaoi.ini` as soon as a setting changes on the game's page), saves (RecompLauncher puts a backup or the
/// cloud's saves into the folder its manifest names, also before the setup has run) and logs (a Play that stopped
/// before there was a game). The engine only builds into an empty folder and never overwrites what it finds, so these
/// are put aside before it runs: the settings go into the pending settings (merged back by `settings::merge_pending`
/// after the build), the saves and logs into `kept_dir` (put back by `put_back_kept_files`), and the folders they
/// leave empty go. Anything else in the folder, and any link, stops the setup here with its name and nothing moved.
pub fn set_aside_early_files(paths: &Paths, output: &Path) -> Result<(), String> {
    if output.join("hwaoi-compiler.json").is_file() || !output.is_dir() || output.parent().is_none() {
        return Ok(()); // an engine build folder (updates are the engine's business), or nothing there yet
    }
    // A step that fails after something moved undoes it before the error goes up: the saves and logs go back from
    // `kept_dir` (before, they stayed there, away from the place the game and RecompLauncher's backups read, until a
    // later setup), and the pending settings get back their bytes from before this step (before, a failed step left this
    // folder's early settings in them, for the next setup of any game folder).
    struct Undo<'a> {
        output: &'a Path,
        moved: bool,
        pending: Option<(PathBuf, Option<Vec<u8>>)>,
    }
    impl Drop for Undo<'_> {
        fn drop(&mut self) {
            if self.moved {
                for line in put_back_kept_files(self.output) {
                    eprintln!("Age of Decomp: {line}");
                }
            }
            if let Some((path, before)) = self.pending.take() {
                let undone = match before {
                    Some(bytes) => fs::write(&path, bytes),
                    None => fs::remove_file(&path).or_else(|e| if e.kind() == std::io::ErrorKind::NotFound { Ok(()) } else { Err(e) }),
                };
                if let Err(e) = undone {
                    eprintln!("Age of Decomp: the pending settings {} could not be put back as they were ({e})", path.display());
                }
            }
        }
    }
    let mut undo = Undo { output, moved: false, pending: None };
    let io = |e: std::io::Error| e.to_string();
    let ini = paths::game_ini(output);
    let saves = output.join("work").join("saves");
    let logs = paths::game_logs_dir(output);
    let mods = paths::game_mods_dir(output);
    let Early { ini: early_ini, saves: has_saves, logs: has_logs, mut others } = early_files(output)?;
    if !others.is_empty() {
        others.sort();
        let names: Vec<String> =
            others.iter().take(3).map(|p| p.strip_prefix(output).unwrap_or(p).display().to_string()).collect();
        return Err(format!(
            "The game folder {} has files that are not from a build ({}{}). Move them somewhere else, then run the \
             setup again: the game is only built into an empty folder.",
            output.display(),
            names.join(", "),
            if others.len() > 3 { ", ..." } else { "" }
        ));
    }
    // Both settings files are read before anything moves: an unreadable one stops here with everything in its place.
    let early = if early_ini { crate::settings::existing_ini(&ini)? } else { None };
    let mut pending = match early {
        Some(_) => Some(crate::settings::load_ini(&paths.pending_ini())?),
        None => None,
    };
    if has_saves || has_logs {
        let kept = kept_dir(output);
        fs::create_dir_all(&kept).map_err(io)?;
        undo.moved = true;
        for (from, name) in [(&saves, "saves"), (&mods, "mods"), (&logs, "logs")] {
            if !from.is_dir() {
                continue;
            }
            let to = kept.join(name);
            if to.exists() {
                // What a setup that never ended put aside: it stays under a name of its own, never overwritten.
                let older = kept.join(format!("{name}-{}-{}", paths::stamp(), std::process::id()));
                fs::rename(&to, older).map_err(io)?;
            }
            fs::rename(from, &to).map_err(io)?;
        }
        eprintln!(
            "Age of Decomp: the game folder had saves, mods or logs before its first build; they wait in {} and go \
             back when the build is over",
            kept.display()
        );
    }
    if let (Some(early), Some(pending)) = (early, pending.as_mut()) {
        crate::settings::carry(&early, pending); // the newer choice wins; a key without a row here goes along
        let path = paths.pending_ini();
        let before = match fs::read(&path) {
            Ok(bytes) => Some(bytes),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
            Err(e) => return Err(e.to_string()),
        };
        undo.pending = Some((path.clone(), before));
        pending.save(&path).map_err(|e| e.to_string())?;
        fs::remove_file(&ini).map_err(io)?;
    }
    prune_empty_dirs(output, output);
    // set aside for the build: put_back_kept_files brings them back when it is over, merge_pending the settings
    undo.moved = false;
    undo.pending = None;
    Ok(())
}

/// Removes the folders below `root` that hold nothing; `root` itself stays.
fn prune_empty_dirs(dir: &Path, root: &Path) {
    if let Ok(entries) = fs::read_dir(dir) {
        for e in entries.flatten() {
            if e.file_type().is_ok_and(|t| t.is_dir() && !t.is_symlink()) {
                prune_empty_dirs(&e.path(), root);
            }
        }
    }
    if dir != root {
        let _ = fs::remove_dir(dir); // fails on a folder that is not empty: then it stays
    }
}

/// Whether a folder holds a file anywhere below it (a missing folder holds none).
fn holds_files(dir: &Path) -> bool {
    let Ok(entries) = fs::read_dir(dir) else { return false };
    entries.flatten().any(|e| match e.file_type() {
        Ok(t) if t.is_dir() && !t.is_symlink() => holds_files(&e.path()),
        _ => true,
    })
}

/// Puts back what `set_aside_early_files` put aside: after the engine has run, however that ended, and before the
/// game starts (a setup that was killed leaves them waiting). Saves go back only into a folder that holds none: one
/// that has saves of its own keeps them, and the ones put aside stay where they wait. Logs go back file by file.
/// Returns what to tell the player.
pub fn put_back_kept_files(output: &Path) -> Vec<String> {
    let kept = kept_dir(output);
    if !kept.is_dir() {
        return Vec::new();
    }
    let mut told = Vec::new();
    let (from, to) = (kept.join("saves"), output.join("work").join("saves"));
    if from.is_dir() {
        if holds_files(&to) {
            told.push(format!(
                "the saves that were in the game folder before its first build stay in {}: the folder has saves of \
                 its own now",
                from.display()
            ));
        } else {
            let _ = crate::saves::remove_empty_tree(&to); // folders only: a file that turns up stops it
            let moved = to.parent().map_or(Ok(()), fs::create_dir_all).and_then(|_| fs::rename(&from, &to));
            told.push(match moved {
                Ok(()) => format!("the saves that were in the game folder before its first build are back in {}", to.display()),
                Err(e) => format!("the saves put aside for the build could not go back ({e}): they are in {}", from.display()),
            });
        }
    }
    let (from, to) = (kept.join("mods"), paths::game_mods_dir(output));
    if from.is_dir() {
        if holds_files(&to) {
            told.push(format!(
                "the mods that were in the game folder before its first build stay in {}: the folder has mods of its \
                 own now",
                from.display()
            ));
        } else {
            let _ = crate::saves::remove_empty_tree(&to);
            told.push(match fs::rename(&from, &to) {
                Ok(()) => format!("the mods that were in the game folder before its first build are back in {}", to.display()),
                Err(e) => format!("the mods put aside for the build could not go back ({e}): they are in {}", from.display()),
            });
        }
    }
    let (from, to) = (kept.join("logs"), paths::game_logs_dir(output));
    if from.is_dir() {
        if !to.exists() && fs::rename(&from, &to).is_ok() {
            // back as it was
        } else if fs::create_dir_all(&to).is_ok() {
            for e in fs::read_dir(&from).into_iter().flatten().flatten() {
                let target = to.join(e.file_name());
                if !target.exists() {
                    let _ = fs::rename(e.path(), target); // a name that is there already stays behind
                }
            }
            let _ = fs::remove_dir(&from);
        }
    }
    let _ = fs::remove_dir(&kept); // only when nothing waits in it any more
    told
}

/// Puts back what waits in `kept_dir` before a finished build says it is ready (the marker, the `done` event, exit 0):
/// saves that could not go back into a folder that holds none fail the setup with their place, so RecompLauncher's
/// backups and the game never start without them; a setup run again puts them back. Saves kept aside because the
/// folder has saves of its own are not a failure (the message says where they are). Returns what to tell the player.
fn put_back_before_ready(output: &Path) -> Result<Vec<String>, String> {
    let told = put_back_kept_files(output);
    let left = kept_dir(output).join("saves");
    if left.is_dir() && !holds_files(&output.join("work").join("saves")) {
        return Err(format!(
            "The game was built, but the saves put aside for the build could not go back: they are safe in {}. Close \
             any program that may have them open (a cloud sync or backup tool, the game), then run the setup again: it \
             puts them back first.",
            left.display()
        ));
    }
    Ok(told)
}

/// Puts back what waits in `kept_dir` of a folder the engine has built into (it holds `hwaoi-compiler.json`), before
/// the engine runs there again: a setup that stopped on saves it could not put back (`put_back_before_ready`), or that
/// was killed after its build began, left them there, and a run that then fails or is cancelled would keep them from
/// the game a while longer. A folder not built yet keeps them aside: `set_aside_early_files` and the engine need it
/// empty. Returns what to tell the player.
fn put_back_into_built_folder(output: &Path) -> Vec<String> {
    if output.join("hwaoi-compiler.json").is_file() { put_back_kept_files(output) } else { Vec::new() }
}

/// Puts the saves, mods and logs back when `run` is over, on every way out of it.
struct PutBack<'a>(&'a Path);

impl Drop for PutBack<'_> {
    fn drop(&mut self) {
        for line in put_back_kept_files(self.0) {
            eprintln!("Age of Decomp: {line}");
        }
    }
}

/// The marker RecompLauncher looks for (`aod-ready-v…json`) goes when a run begins, and comes back here when the run ends
/// and the finished build is as it was: stopped, or refused by the engine before it changed anything (the game is open,
/// the disk is full).
struct Marker<'a> {
    file: &'a Path,
    output: &'a Path,
    was: Option<Vec<u8>>,
}

impl Drop for Marker<'_> {
    fn drop(&mut self) {
        let intact = || crate::config::engine_state(self.output).is_some_and(|state| {
            state["status"] == "complete" && !crate::config::rebuild_required(&state)
        }) && paths::game_exe(self.output).is_file();
        if let Some(bytes) = self.was.take() && !self.file.exists() && intact() {
            let _ = fs::write(self.file, bytes);
        }
    }
}

/// The variables that name the temporary folder of the compiler the build runs: clang writes its object files there
/// first and stops with "unable to make temporary file" when the folder does not exist (RecompLauncher #551: its setup
/// step gave TEMP and TMP a folder of its own that was never made).
const TEMP_VARS: &[&str] = if cfg!(windows) { &["TEMP", "TMP"] } else { &["TMPDIR"] };

/// Makes every temporary folder the build's environment names that is missing; one that cannot be made is replaced by
/// `<output>.tmp` for the build. `output` is absolute, and so is every folder the build is given: the build runs in
/// the engine's folder, not in this process's. Returns what was done, for the log.
fn temp_folders_ready(cmd: &mut Command, output: &Path) -> Vec<String> {
    temp_folders_ready_with(cmd, output, |var| std::env::var_os(var))
}

fn temp_folders_ready_with(cmd: &mut Command, output: &Path, value_of: impl Fn(&str) -> Option<std::ffi::OsString>)
                           -> Vec<String> {
    let mut done = Vec::new();
    for var in TEMP_VARS {
        let Some(value) = value_of(var).filter(|v| !v.is_empty()) else { continue };
        let named = PathBuf::from(&value);
        let dir = std::path::absolute(&named).unwrap_or_else(|_| named.clone());
        if dir != named {
            cmd.env(var, &dir);   // a relative folder means the same one in the build's own working folder
        }
        if dir.is_dir() {
            continue;
        }
        match fs::create_dir_all(&dir) {
            Ok(()) => done.push(format!("{var} named {}, which did not exist: made it", dir.display())),
            Err(e) => {
                let own = output.with_extension("tmp");
                let made = fs::create_dir_all(&own).is_ok();
                cmd.env(var, &own);
                done.push(format!("{var} named {}, which could not be made ({e}): the build uses {}{}", dir.display(),
                                  own.display(), if made { "" } else { ", which could not be made either" }));
            }
        }
    }
    done
}

/// Runs the build and calls `sink` with progress, log lines and the final result. Blocking.
pub fn run(paths: &Paths, job: &Job, control: Arc<Control>, mut sink: impl FnMut(Event) + Send) -> Result<(), String> {
    // A set `control.cancel` stops this run at once: the caller clears it when the job starts (lib.rs start_prepare;
    // the command line makes a new Control for its one run).
    let absolute = |p: &Path| std::path::absolute(p).map_err(|e| e.to_string());
    let engine = absolute(paths.engine.as_deref().ok_or("The engine is missing: reinstall Age of Decomp")?)?;
    // The bundle's own Python (Windows: NuGet CPython, Linux: python-build-standalone), which runs the bundle's own
    // compiler on both systems.
    let python = if cfg!(windows) { engine.join("python").join("python.exe") } else { engine.join("python/bin/python3") };
    if !python.is_file() {
        return Err(format!("The engine is incomplete ({} is missing): reinstall Age of Decomp", python.display()));
    }
    if !job.nup.is_file() {
        return Err(format!("Game file not found: {}", job.nup.display()));
    }
    let marker = ready_marker(&job.output);
    let was = fs::read(&marker).ok();
    let finished = match fs::remove_file(&marker) {
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(e.to_string()),
        removed => removed.is_ok(),
    };
    let _marker = Marker { file: &marker, output: &job.output, was };
    set_aside_early_files(paths, &job.output)?;
    let cfg = Config { output: Some(job.output.to_string_lossy().into_owned()), ..Config::default() };
    crate::settings::merge_pending(&cfg, paths)?;
    let _put_back = PutBack(&job.output);
    std::fs::create_dir_all(paths.logs()).map_err(|e| e.to_string())?;
    paths::prune_logs(&paths.logs(), "prepare", paths::LOGS_KEPT - 1);
    let log_path = paths.logs().join(format!("prepare-{}.log", paths::stamp()));
    let log = Arc::new(Mutex::new(std::fs::File::create(&log_path).map_err(|e| e.to_string())?));
    for line in put_back_into_built_folder(&job.output) {
        let _ = writeln!(log.lock().unwrap(), "Age of Decomp: {line}");
        eprintln!("Age of Decomp: {line}");
    }

    let started = Instant::now();
    let mut last_emit = Instant::now() - std::time::Duration::from_secs(1);
    // The engine's share of the bar: (where it starts, how long it is).
    let mut engine_share = (0.0f64, 1.0f64);
    let mut emit_progress = |stage: u32, frac: f64, sink: &mut dyn FnMut(Event), force: bool| {
        if !force && last_emit.elapsed().as_millis() < 150 {
            return;
        }
        last_emit = Instant::now();
        let elapsed = started.elapsed().as_secs_f64();
        let mut e = Event::new("progress");
        e.stage = Some(stage);
        e.fraction = Some(frac);
        e.text = Some(STAGE_TEXT[(stage - 1) as usize].to_string());
        e.elapsed_s = Some(elapsed);
        e.eta_s = (frac > 0.04).then_some(elapsed / frac * (1.0 - frac));
        sink(e);
    };
    emit_progress(1, 0.0, &mut sink, true);

    let check = CopyCheck::new(paths, job).map(Arc::new);
    if let Some(c) = &check {
        // A copy that stopped shows in its last file, before anything is built. The engine is done with a finished build
        // in about ten seconds: there the whole copy is read first, and the bar is its progress.
        let last = if finished { 0 } else { c.pieces.len() - 1 };
        engine_share = if finished { (0.9, 0.1) } else { (0.0, 0.96) };
        let outcome = c.read(&c.pieces[last..], &control, &mut |f| if finished { emit_progress(1, f * 0.9, &mut sink, false) });
        match outcome {
            Outcome::Whole => c.whole.store(finished, Ordering::SeqCst),
            Outcome::Damaged(d) => return copy_damaged(&d, 1, &log, &mut sink),
            Outcome::Stopped => {
                control.cancel.store(false, Ordering::SeqCst);
                sink(Event::new("cancelled"));
                return Err("cancelled".into());
            }
        }
    }

    let mut cmd = Command::new(&python);
    paths::pc_env(&mut cmd);
    // -X utf8: -E leaves PYTHONUTF8 out, and the engine's output is read as UTF-8
    cmd.arg("-E").arg("-s").arg("-X").arg("utf8").arg(engine.join("source/compiler/backend.py")).arg("build");
    cmd.arg("--bundle").arg(&engine).arg("--nup").arg(absolute(&job.nup)?).arg("--output").arg(absolute(&job.output)?);
    cmd.arg("--jobs").arg(job.jobs.to_string()).arg("--resolution").arg(&job.resolution);
    if let Some(u) = &job.update {
        cmd.arg("--update-nup").arg(absolute(u)?);
    }
    if let Some(d) = &job.dlc {
        cmd.arg("--dlc-nup").arg(absolute(d)?);
    }
    cmd.current_dir(&engine).env("PYTHONUTF8", "1").env("PYTHONNOUSERSITE", "1");
    for line in temp_folders_ready(&mut cmd, &absolute(&job.output)?) {
        let _ = writeln!(log.lock().unwrap(), "Age of Decomp: {line}");
        eprintln!("Age of Decomp: {line}");
    }
    cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        cmd.process_group(0); // a group of its own, so `cancel` stops Python, Ninja and clang together
        #[cfg(target_os = "linux")]
        {
            let parent = unsafe { libc::getpid() };
            // SIGKILL of aod-cli still leaves Ninja / clang running: the process group outlives it.
            unsafe {
                cmd.pre_exec(move || {
                    // A lower priority for the engine and its children, as the Windows job object gives them: the
                    // build uses most processors and the desktop still comes first. A failure changes nothing else.
                    libc::nice(10);
                    if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM, 0, 0, 0) != 0 {
                        return Err(std::io::Error::last_os_error());
                    }
                    if libc::getppid() != parent {
                        return Err(std::io::Error::from_raw_os_error(libc::ESRCH));
                    }
                    Ok(())
                });
            }
        }
    }
    let mut child = cmd.spawn().map_err(|e| format!("Could not start the engine: {e}"))?;
    #[cfg(windows)]
    if let Err(e) = assign_job(&child) {
        let _ = child.kill();
        let _ = child.wait();
        return Err(format!("Could not start the engine: {e}"));
    }
    control.pid.store(child.id(), Ordering::SeqCst);
    if control.cancel.load(Ordering::SeqCst) {
        cancel(&control); // Cancel was pressed before the engine had started
    }

    // stderr carries `ERROR: …`; read it on its own thread so neither pipe can fill up.
    let err_lines = Arc::new(Mutex::new(Vec::<String>::new()));
    let stderr = child.stderr.take().unwrap();
    let (err_store, err_log) = (err_lines.clone(), log.clone());
    let err_thread = std::thread::spawn(move || {
        for line in BufReader::new(stderr).split(b'\n').map_while(Result::ok) {
            let line = String::from_utf8_lossy(&line).trim_end().to_string();
            let _ = writeln!(err_log.lock().unwrap(), "{line}");
            err_store.lock().unwrap().push(line);
        }
    });

    let reader = check.clone().filter(|c| !c.whole.load(Ordering::SeqCst)).map(|c| {
        let control = control.clone();
        std::thread::spawn(move || c.read_rest(&control))
    });
    let mut stage = 1u32;
    let stdout = child.stdout.take().unwrap();
    let mut complete = false;
    for raw in BufReader::new(stdout).split(b'\n').map_while(Result::ok) {
        // Engine output is read as bytes: dump names can hold characters a code page cannot show.
        let line = String::from_utf8_lossy(&raw).trim_end().to_string();
        let _ = writeln!(log.lock().unwrap(), "{line}");
        if let Some(s) = stage_of(&line) {
            // With its second stage the engine has made the folder its own.
            if stage == 1 && s > 1 && let Err(e) = crate::settings::begin_build(&cfg, paths) {
                let _ = writeln!(log.lock().unwrap(), "Age of Decomp: the settings could not go into the game's file yet ({e})");
            }
            stage = s;
            emit_progress(stage, engine_share.0 + engine_share.1 * overall(stage, 0.0), &mut sink, true);
            if let Some(c) = check.as_ref().filter(|_| s >= 5) {
                c.go.store(true, Ordering::SeqCst); // from the translation on the engine no longer reads the .nup
            }
        } else if let Some(sub) = sub_progress(stage, &line) {
            emit_progress(stage, engine_share.0 + engine_share.1 * overall(stage, sub), &mut sink, false);
        }
        if line.starts_with("BUILD COMPLETE") {
            complete = true;
        }
        let mut e = Event::new("log");
        e.line = Some(line);
        sink(e);
    }
    let status = child.wait().map_err(|e| e.to_string())?;
    let _ = err_thread.join();
    control.pid.store(0, Ordering::SeqCst);
    let built = status.success() && complete;
    if let (Some(c), Some(t)) = (&check, reader) {
        // The engine is usually the slower of the two; on a hard disk the copy can be.
        c.stop.fetch_or(!built, Ordering::SeqCst);
        c.go.store(true, Ordering::SeqCst);
        while !t.is_finished() {
            emit_progress(stage, engine_share.1 + (0.999 - engine_share.1) * c.share(), &mut sink, false);
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        let _ = t.join();
    }
    let cancelled = control.cancel.swap(false, Ordering::SeqCst);
    if let Some(d) = check.as_ref().and_then(|c| c.damage.lock().unwrap().take()) {
        return copy_damaged(&d, stage, &log, &mut sink);
    }
    // Stopped while the copy was still being read: the build is there, and the next run reads the copy again.
    if built && check.as_ref().is_none_or(|c| c.whole.load(Ordering::SeqCst)) {
        if let Some(c) = &check {
            let read: u64 = c.pieces.iter().map(|p| p.size).sum();
            let _ = writeln!(log.lock().unwrap(), "Age of Decomp: the copy of the game is whole: {} files in it, {:.1} GB, read and compared",
                             c.pieces.len(), read as f64 / 1e9);
            c.remember();
        }
        // The saves go back before the build says it is ready: before, the marker and `done` came first and a save
        // that could not go back stayed in kept_dir behind an exit 0.
        match put_back_before_ready(&job.output) {
            Ok(told) => {
                for line in told {
                    let _ = writeln!(log.lock().unwrap(), "Age of Decomp: {line}");
                    eprintln!("Age of Decomp: {line}");
                }
            }
            Err(msg) => {
                let _ = writeln!(log.lock().unwrap(), "Age of Decomp: {msg}");
                let mut e = Event::new("error");
                e.text = Some(msg.clone());
                e.stage = Some(stage);
                e.code = Some("saves-not-back");
                e.path = Some(kept_dir(&job.output).join("saves").display().to_string());
                sink(e);
                return Err(msg);
            }
        }
        crate::settings::merge_pending(&cfg, paths)?;
        let result = serde_json::json!({ "prepare_version": crate::config::prepare_version(), "compiler_version": crate::VERSION, "built": paths::stamp() });
        paths::write_whole(&marker, result.to_string().as_bytes()).map_err(|e| e.to_string())?;
        let mut e = Event::new("done");
        e.fraction = Some(1.0);
        e.elapsed_s = Some(started.elapsed().as_secs_f64());
        sink(e);
        Ok(())
    } else if cancelled {
        sink(Event::new("cancelled"));
        Err("cancelled".into())
    } else {
        crate::diagnostics::build_failed(paths, stage);
        let errs = err_lines.lock().unwrap();
        let msg = errs
            .iter()
            .rev()
            .find_map(|l| l.strip_prefix("ERROR: ").map(str::to_string))
            .unwrap_or_else(|| format!("The engine stopped (exit {}). Log: {}", status.code().unwrap_or(-1), log_path.display()));
        let mut e = Event::new("error");
        e.text = Some(msg.clone());
        e.stage = Some(stage);
        sink(e);
        Err(msg)
    }
}

/// Stops a running build (the whole process tree: Python, Ninja, clang).
pub fn cancel(control: &Control) {
    // Kept also while the engine has not started yet: `run` stops it as soon as it has.
    control.cancel.store(true, Ordering::SeqCst);
    stop_engine(control);
}

fn stop_engine(control: &Control) {
    let pid = control.pid.load(Ordering::SeqCst);
    if pid == 0 {
        return;
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // Its words, in Windows' language and code page, are not for the launcher's own output (RecompLauncher reads it).
        let _ = Command::new("taskkill").args(["/T", "/F", "/PID", &pid.to_string()]).creation_flags(0x0800_0000)
            .stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
    #[cfg(not(windows))]
    {
        // The build runs in its own process group (see `run`): signal the group, not only Python.
        let _ = Command::new("kill").args(["-TERM", "--", &format!("-{pid}")]).status();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn run_leaves_a_cancel_to_its_caller() {
        // A Cancel pressed between Set Up and the worker's start is kept: the caller clears the flag when the job
        // starts (lib.rs start_prepare), never `run`, which would lose it.
        let p = Paths { exe_dir: PathBuf::new(), data: PathBuf::new(), engine: None };
        let job = Job {
            nup: PathBuf::new(), update: None, dlc: None, output: PathBuf::new(), jobs: 0,
            resolution: "1920x1080".into(),
        };
        let control = Arc::new(Control::default());
        control.cancel.store(true, Ordering::SeqCst);
        assert!(run(&p, &job, control.clone(), |_| {}).is_err());
        assert!(control.cancel.load(Ordering::SeqCst));
    }

    #[test]
    fn parses_stages_and_progress() {
        assert_eq!(stage_of("[3/6] Preparing the read-only game resource cache..."), Some(3));
        assert_eq!(stage_of("[3/6] Installing DLC (add-on content)..."), Some(4));
        assert_eq!(stage_of("[5/6] Compiling and linking"), Some(6));
        assert_eq!(sub_progress(3, "RomFS 1001/2153, cache 2.40 GiB, 6.0s").map(|f| (f * 1000.0) as u32), Some(464));
        assert_eq!(sub_progress(5, "emitted 362/362 chunks, 26s"), Some(1.0));
        assert_eq!(sub_progress(6, "[1/485] CC work/generated/main_table.c").map(|f| f > 0.0), Some(true));
        assert!(overall(7, 1.0) < 1.0 && overall(1, 0.0) == 0.0);
    }

    #[test]
    fn missing_temp_folders_are_made_before_the_build() {
        // RecompLauncher #551: the setup step's TEMP named a folder that did not exist, and clang could not write.
        let root = std::env::temp_dir().join(format!("aod-temp-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        let missing = root.join("rl-tmp").join("deeper");
        let blocked = root.join("a-file");
        fs::write(&blocked, b"x").unwrap();
        let output = root.join("game");
        let mut cmd = Command::new("unused");
        let lines = temp_folders_ready_with(&mut cmd, &output, |var| {
            Some(if var == TEMP_VARS[0] { missing.clone() } else { blocked.join("sub") }.into_os_string())
        });
        assert!(missing.is_dir());
        assert!(lines[0].contains("did not exist: made it"), "{lines:?}");
        if TEMP_VARS.len() > 1 {
            // A folder that cannot be made (a file is in the way) is replaced by <output>.tmp for the build.
            assert!(root.join("game.tmp").is_dir());
            let set: Vec<_> = cmd.get_envs().filter(|(k, _)| *k == TEMP_VARS[1]).collect();
            assert_eq!(set.len(), 1);
            assert_eq!(set[0].1, Some(root.join("game.tmp").as_os_str()));
        }
        assert!(temp_folders_ready_with(&mut Command::new("unused"), &output, |_| Some(root.clone().into_os_string()))
            .is_empty());
        // A relative folder is the same one for the build, which runs in the engine's folder: it gets the absolute path.
        let mut cmd = Command::new("unused");
        let relative = PathBuf::from(format!("aod-temp-rel-{}", std::process::id()));
        assert!(temp_folders_ready_with(&mut cmd, &output, |_| Some(relative.clone().into_os_string())).len() == 1);
        let absolute = std::path::absolute(&relative).unwrap();
        assert!(absolute.is_dir());
        assert!(cmd.get_envs().all(|(_, v)| v == Some(absolute.as_os_str())));
        let _ = fs::remove_dir_all(&absolute);
        let _ = fs::remove_dir_all(&root);
    }
}

#[cfg(test)]
mod early_settings_tests {
    use super::*;

    fn temp(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("aod-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    fn paths_in(data: &std::path::Path) -> Paths {
        Paths { exe_dir: data.to_path_buf(), data: data.to_path_buf(), engine: None }
    }

    #[test]
    fn moves_a_lone_settings_file_into_pending() {
        let root = temp("early");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let ini = paths::game_ini(&game);
        std::fs::create_dir_all(ini.parent().unwrap()).unwrap();
        std::fs::write(&ini, "fps_limit=30\nvolume=9999\nlod_guard = 1\n").unwrap();
        set_aside_early_files(&p, &game).unwrap();
        assert!(!ini.exists() && !game.join("work").exists(), "the game folder is empty again");
        let pending = crate::ini::Ini::load(&p.pending_ini()).unwrap().values();
        assert_eq!(pending.get("fps_limit").map(String::as_str), Some("30"));
        assert!(!pending.contains_key("volume"), "a value the launcher would refuse for its own setting is left out");
        // A key the runtime reads and the launcher has no row for is the player's own line: it goes along.
        assert_eq!(pending.get("lod_guard").map(String::as_str), Some("1"));
        // After the build both reach the game's settings file.
        std::fs::create_dir_all(ini.parent().unwrap()).unwrap();
        std::fs::write(&ini, "[display]\noutput_res = auto\n").unwrap();
        let cfg = Config { output: Some(game.to_string_lossy().into_owned()), ..Config::default() };
        crate::settings::merge_pending(&cfg, &p).unwrap();
        let merged = crate::ini::Ini::load(&ini).unwrap().values();
        assert_eq!(merged.get("fps_limit").map(String::as_str), Some("30"));
        assert_eq!(merged.get("lod_guard").map(String::as_str), Some("1"));
        assert_eq!(merged.get("output_res").map(String::as_str), Some("auto"));
        assert!(!p.pending_ini().exists());
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn leaves_folders_with_other_files_alone() {
        let root = temp("early2");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let ini = paths::game_ini(&game);
        std::fs::create_dir_all(ini.parent().unwrap()).unwrap();
        std::fs::write(&ini, "fps_limit=30\n").unwrap();
        std::fs::write(game.join("notes.txt"), "player file").unwrap();
        std::fs::create_dir_all(paths::saves_dir(&game)).unwrap();
        std::fs::write(paths::saves_dir(&game).join("account.uid"), "0123456789abcdef").unwrap();
        // A file that is nobody's we know stops the setup with its name, and nothing has moved.
        let refused = set_aside_early_files(&p, &game).unwrap_err();
        assert!(refused.contains("notes.txt") && refused.contains("not from a build"), "{refused}");
        assert!(ini.exists() && game.join("notes.txt").exists() && paths::saves_dir(&game).join("account.uid").exists());
        assert!(!kept_dir(&game).exists() && !p.pending_ini().exists());
        let _ = std::fs::remove_dir_all(root);
    }

    /// A game folder as RecompLauncher can leave it before the first build: the cloud's saves, a log and a setting.
    fn early_folder(game: &std::path::Path) -> (PathBuf, PathBuf, PathBuf) {
        let ini = paths::game_ini(game);
        let save = paths::saves_dir(game).join("save").join("ed7e40e4").join("DATA.BIN");
        let log = paths::game_logs_dir(game).join("launch-1.log");
        for (file, text) in [(&ini, "fps_limit=30\n"), (&save, "a save"), (&log, "not built yet")] {
            std::fs::create_dir_all(file.parent().unwrap()).unwrap();
            std::fs::write(file, text).unwrap();
        }
        std::fs::write(paths::saves_dir(game).join("account.uid"), "0123456789abcdef").unwrap();
        std::fs::create_dir_all(paths::saves_dir(game).join("cache")).unwrap();
        (ini, save, log)
    }

    // A step after the saves and logs moved fails (the early settings file cannot be removed: another program holds it
    // open for reading without sharing its deletion): the saves and logs are back in the game folder when the error
    // comes, and the pending settings, shared by every game folder of this data folder, are as they were before the
    // step: their old bytes, or no file when there was none.
    #[cfg(windows)]
    #[test]
    fn a_failure_after_the_move_puts_saves_and_logs_back() {
        use std::os::windows::fs::OpenOptionsExt;
        for pending_before in [Some("; another folder's\nvolume = 10\n"), None] {
            let root = temp("early-undo");
            let (data, game) = (root.join("data"), root.join("game"));
            let p = paths_in(&data);
            let (ini, save, log) = early_folder(&game);
            if let Some(text) = pending_before {
                std::fs::create_dir_all(p.pending_ini().parent().unwrap()).unwrap();
                std::fs::write(p.pending_ini(), text).unwrap();
            }
            let held = std::fs::OpenOptions::new().read(true).share_mode(1).open(&ini).unwrap(); // FILE_SHARE_READ only
            let failed = set_aside_early_files(&p, &game);
            drop(held);
            assert!(failed.is_err(), "the settings file that cannot be removed must stop the step");
            assert_eq!(std::fs::read_to_string(&save).unwrap(), "a save");
            assert_eq!(std::fs::read_to_string(&log).unwrap(), "not built yet");
            assert!(!kept_dir(&game).exists(), "nothing waits beside the folder");
            assert_eq!(std::fs::read_to_string(&ini).unwrap(), "fps_limit=30\n");
            match pending_before {
                Some(text) => assert_eq!(std::fs::read_to_string(p.pending_ini()).unwrap(), text),
                None => assert!(!p.pending_ini().exists(), "a failed step leaves no pending settings behind"),
            }
            let _ = std::fs::remove_dir_all(root);
        }
    }

    // After the build, a save that cannot go back (a file of it held open without delete sharing) stops the setup
    // before it says it is ready, naming the place the saves wait in; once free, the next put-back brings them home.
    #[cfg(windows)]
    #[test]
    fn saves_that_cannot_go_back_stop_the_setup_before_it_is_ready() {
        use std::os::windows::fs::OpenOptionsExt;
        let root = temp("early-stuck");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let (_ini, save, _log) = early_folder(&game);
        set_aside_early_files(&p, &game).unwrap();
        std::fs::create_dir_all(game.join("work/build")).unwrap(); // what the engine made meanwhile
        std::fs::write(game.join("hwaoi-compiler.json"), "{}").unwrap();
        let waiting = kept_dir(&game).join("saves/hwaoi196608/save/ed7e40e4/DATA.BIN");
        let held = std::fs::OpenOptions::new().read(true).share_mode(1).open(&waiting).unwrap();
        let failed = put_back_before_ready(&game);
        drop(held);
        let msg = failed.expect_err("saves left aside must stop the setup");
        assert!(msg.contains(&kept_dir(&game).join("saves").display().to_string()), "{msg}");
        assert_eq!(std::fs::read_to_string(&waiting).unwrap(), "a save");
        let told = put_back_before_ready(&game).expect("free again: the saves go back");
        assert!(told.iter().any(|l| l.contains("are back in")), "{told:?}");
        assert_eq!(std::fs::read_to_string(&save).unwrap(), "a save");
        assert!(!kept_dir(&game).exists());
        let _ = std::fs::remove_dir_all(root);
    }

    // The next setup of a built folder puts the waiting saves back before the engine runs (a run that then fails or is
    // cancelled no longer keeps them away); a folder not built yet keeps them aside for the engine's empty folder.
    #[test]
    fn a_built_folder_takes_its_waiting_saves_back_before_the_engine_runs() {
        let root = temp("early-built-back");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let (_, save, _) = early_folder(&game);
        set_aside_early_files(&p, &game).unwrap();
        assert!(put_back_into_built_folder(&game).is_empty(), "not built yet: the saves stay aside");
        assert!(kept_dir(&game).join("saves").is_dir() && !save.exists());
        std::fs::create_dir_all(game.join("work/build")).unwrap(); // the engine built, then the setup stopped
        std::fs::write(game.join("hwaoi-compiler.json"), "{}").unwrap();
        let told = put_back_into_built_folder(&game);
        assert!(told.iter().any(|l| l.contains("are back in")), "{told:?}");
        assert_eq!(std::fs::read_to_string(&save).unwrap(), "a save");
        assert!(!kept_dir(&game).exists());
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn saves_and_logs_wait_beside_the_folder_and_come_back() {
        let root = temp("early-saves");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let (ini, save, log) = early_folder(&game);
        set_aside_early_files(&p, &game).unwrap();
        assert!(game.is_dir() && std::fs::read_dir(&game).unwrap().next().is_none(), "the engine gets an empty folder");
        let kept = kept_dir(&game);
        assert_eq!(kept, root.join("game.kept"));
        assert_eq!(std::fs::read_to_string(kept.join("saves/hwaoi196608/save/ed7e40e4/DATA.BIN")).unwrap(), "a save");
        assert!(kept.join("saves/hwaoi196608/cache").is_dir() && kept.join("logs/launch-1.log").is_file());
        assert!(p.pending_ini().is_file() && !ini.exists());
        // The engine builds: its marker and its own folders are there when the saves come back.
        std::fs::create_dir_all(game.join("work/build")).unwrap();
        std::fs::write(game.join("hwaoi-compiler.json"), "{}").unwrap();
        let told = put_back_kept_files(&game);
        assert!(told.len() == 1 && told[0].contains("are back in"), "{told:?}");
        assert_eq!(std::fs::read_to_string(&save).unwrap(), "a save");
        assert!(paths::saves_dir(&game).join("account.uid").is_file() && paths::saves_dir(&game).join("cache").is_dir());
        assert_eq!(std::fs::read_to_string(&log).unwrap(), "not built yet");
        assert!(!kept.exists(), "nothing waits any more");
        assert!(put_back_kept_files(&game).is_empty());
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn a_folder_with_other_things_in_it_takes_no_game() {
        let root = temp("taken");
        let output = root.join("game");
        assert!(!taken(&output) && !taken(&root.join("not there")));
        for (file, yes) in [("game/.hwaoi-compiler.lock", false), ("game/logs/launch-1.log", false), ("game/holiday.jpg", true)] {
            std::fs::create_dir_all(root.join(file).parent().unwrap()).unwrap();
            std::fs::write(root.join(file), "x").unwrap();
            assert_eq!(taken(&output), yes, "{file}");
        }
        for n in 0..50 { std::fs::write(output.join(format!("{n}.jpg")), "x").unwrap(); }
        assert_eq!(early_files(&output).unwrap().others.len(), 4, "a folder full of files is not read to its end");
        std::fs::write(output.join("hwaoi-compiler.json"), "").unwrap();   // the power went: the engine sees to it
        assert!(!taken(&output));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_setup_that_was_killed_loses_no_save() {
        let root = temp("early-killed");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let (_, save, _) = early_folder(&game);
        set_aside_early_files(&p, &game).unwrap(); // ... and the setup is killed here: nothing is put back
        // The next setup finds the folder empty and builds; RecompLauncher has put the saves there again meanwhile.
        std::fs::create_dir_all(save.parent().unwrap()).unwrap();
        std::fs::write(&save, "a newer save").unwrap();
        set_aside_early_files(&p, &game).unwrap();
        let kept = kept_dir(&game);
        let older: Vec<_> = std::fs::read_dir(&kept).unwrap().flatten().map(|e| e.file_name().to_string_lossy().into_owned())
            .filter(|n| n.starts_with("saves-")).collect();
        assert_eq!(older.len(), 1, "the first set stays under a name of its own");
        assert_eq!(std::fs::read_to_string(kept.join(&older[0]).join("hwaoi196608/save/ed7e40e4/DATA.BIN")).unwrap(), "a save");
        put_back_kept_files(&game);
        assert_eq!(std::fs::read_to_string(&save).unwrap(), "a newer save");
        assert!(kept.join(&older[0]).is_dir(), "and is never deleted");
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn saves_put_aside_never_replace_saves_that_are_there() {
        let root = temp("early-other-save");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let (_, save, log) = early_folder(&game);
        set_aside_early_files(&p, &game).unwrap();
        std::fs::create_dir_all(save.parent().unwrap()).unwrap();
        std::fs::write(&save, "played since").unwrap();
        std::fs::create_dir_all(log.parent().unwrap()).unwrap();
        std::fs::write(log.with_file_name("game-2.log"), "a start").unwrap();
        let told = put_back_kept_files(&game);
        assert!(told.len() == 1 && told[0].contains("stay in"), "{told:?}");
        assert_eq!(std::fs::read_to_string(&save).unwrap(), "played since");
        assert_eq!(std::fs::read_to_string(kept_dir(&game).join("saves/hwaoi196608/save/ed7e40e4/DATA.BIN")).unwrap(), "a save");
        assert!(log.is_file() && log.with_file_name("game-2.log").is_file(), "the logs are together again");
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn a_folder_the_engine_built_is_left_to_the_engine() {
        let root = temp("early-built");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let (ini, save, log) = early_folder(&game);
        std::fs::write(game.join("hwaoi-compiler.json"), "{}").unwrap();
        set_aside_early_files(&p, &game).unwrap();
        assert!(ini.is_file() && save.is_file() && log.is_file() && !kept_dir(&game).exists());
        let _ = std::fs::remove_dir_all(root);
    }

    /// A directory link (junction on Windows, symlink elsewhere); false where this system cannot make one.
    fn dir_link(target: &std::path::Path, link: &std::path::Path) -> bool {
        #[cfg(windows)]
        return std::process::Command::new("cmd")
            .args(["/C", "mklink", "/J"])
            .arg(link)
            .arg(target)
            .output()
            .is_ok_and(|o| o.status.success());
        #[cfg(unix)]
        return std::os::unix::fs::symlink(target, link).is_ok();
    }

    /// Removes the link itself, never what it points at.
    fn unlink_dir(link: &std::path::Path) {
        std::fs::remove_dir(link).or_else(|_| std::fs::remove_file(link)).unwrap();
    }

    #[test]
    fn settings_behind_a_link_are_left_alone() {
        let root = temp("early-link");
        let (data, game, outside) = (root.join("data"), root.join("game"), root.join("outside"));
        let p = paths_in(&data);
        let ini = paths::game_ini(&game);
        let inside = ini.strip_prefix(game.join("work")).unwrap();
        std::fs::create_dir_all(outside.join(inside).parent().unwrap()).unwrap();
        std::fs::write(outside.join(inside), "fps_limit=30\n").unwrap();
        std::fs::create_dir_all(&game).unwrap();
        if !dir_link(&outside, &game.join("work")) {
            let _ = std::fs::remove_dir_all(root);
            return; // no directory links on this system
        }
        assert!(ini.is_file(), "the link resolves");
        assert!(set_aside_early_files(&p, &game).is_err());
        assert!(outside.join(inside).is_file() && !p.pending_ini().exists());
        // A link anywhere else in the folder is something the player put there: also left alone.
        unlink_dir(&game.join("work"));
        std::fs::create_dir_all(ini.parent().unwrap()).unwrap();
        std::fs::write(&ini, "fps_limit=30\n").unwrap();
        assert!(dir_link(&outside, &game.join("extra")));
        assert!(set_aside_early_files(&p, &game).is_err());
        assert!(ini.is_file() && outside.join(inside).is_file() && !p.pending_ini().exists());
        unlink_dir(&game.join("extra"));
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn unreadable_settings_are_left_untouched() {
        let root = temp("early-invalid");
        let (data, game) = (root.join("data"), root.join("game"));
        let p = paths_in(&data);
        let ini = paths::game_ini(&game);
        std::fs::create_dir_all(ini.parent().unwrap()).unwrap();
        std::fs::create_dir_all(&data).unwrap();
        std::fs::write(&ini, b"\xff").unwrap();
        std::fs::write(p.pending_ini(), "volume=100\n").unwrap();
        assert!(set_aside_early_files(&p, &game).is_err());
        assert_eq!(std::fs::read(&ini).unwrap(), b"\xff");
        assert_eq!(std::fs::read_to_string(p.pending_ini()).unwrap(), "volume=100\n");
        std::fs::write(&ini, "volume=150\n").unwrap();
        std::fs::write(p.pending_ini(), b"\xff").unwrap();
        assert!(set_aside_early_files(&p, &game).is_err());
        assert_eq!(std::fs::read_to_string(&ini).unwrap(), "volume=150\n");
        assert_eq!(std::fs::read(p.pending_ini()).unwrap(), b"\xff");
        let _ = std::fs::remove_dir_all(root);
    }
}
