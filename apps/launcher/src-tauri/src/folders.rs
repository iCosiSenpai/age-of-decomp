//! The folders the System page shows: the game's, its saves and the launcher's own data, with what each takes on the
//! disk; the move of the game to another folder; and "Portable", the launcher's data beside the program.
//!
//! A built game can be moved as it is. The start hands the game every folder it reads (game.rs `launch`), its indexes and
//! caches lie beside its program, and the engine's record (`hwaoi-compiler.json`) names only the player's .nup, which is
//! never inside the game folder. What does name the old folder is build.ninja, whose commands carry the compiler's whole
//! path: the next setup compiles the game's code again, once. The times of the files go along, because the setup knows
//! by them what it has compiled already.

use crate::config::{self, Config};
use crate::paths::{self, Paths};
use serde::Serialize;
use std::collections::BTreeMap;
use std::fs;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

#[derive(Debug, Serialize)]
pub struct Folder {
    pub path: String,
    /// `None`: there is no such folder yet.
    pub bytes: Option<u64>,
}

#[derive(Debug, Serialize)]
pub struct Folders {
    pub game: Folder,
    pub saves: Folder,
    pub data: Folder,
    /// `None`: something else says where the launcher's data is (RecompLauncher, `AOD_DATA_DIR`).
    pub portable: Option<Portable>,
}

#[derive(Debug, PartialEq, Serialize)]
pub struct Portable {
    pub on: bool,
    /// The program's folder takes files (not one inside an AppImage, or under Program Files).
    pub possible: bool,
}

/// Bytes of the files below `dir` without what is in `except`; links are not followed.
fn size(dir: &Path, except: Option<&Path>) -> u64 {
    fs::read_dir(dir).into_iter().flatten().flatten().map(|e| match e.file_type() {
        Ok(t) if t.is_dir() && except.is_none_or(|other| other != e.path()) => size(&e.path(), except),
        Ok(t) if t.is_file() => e.metadata().map_or(0, |m| m.len()),
        _ => 0,
    }).sum()
}

/// Reads through the game's folder (about 15,000 files): not on the window's thread.
pub fn read(cfg: &Config, paths: &Paths) -> Folders {
    let output = cfg.output(paths);
    let folder = |dir: &Path, except: Option<&Path>| Folder {
        path: dir.to_string_lossy().into_owned(),
        bytes: dir.is_dir().then(|| size(dir, except)),
    };
    Folders {
        game: folder(&output, None),
        saves: folder(&paths::saves_dir(&output), None),
        // The game's folder is in the launcher's by default, and has its own line.
        data: folder(&paths.data, Some(&output)),
        portable: read_portable(paths),
    }
}

pub fn read_portable(paths: &Paths) -> Option<Portable> {
    let elsewhere = paths::under_recomplauncher() || std::env::var_os("AOD_DATA_DIR").is_some_and(|d| !d.is_empty());
    (!elsewhere).then(|| Portable { on: portable_file(&paths.exe_dir).is_file(), possible: takes_files(&paths.exe_dir) })
}

fn takes_files(dir: &Path) -> bool {
    let probe = dir.join(format!(".aod-write-{}.part", std::process::id()));
    fs::File::create_new(&probe).and_then(|_| fs::remove_file(&probe)).is_ok()
}

// ── the move of the game ────────────────────────────────────────────────────────────────────────────────────────────

/// What a move will do, for the question the window asks first.
#[derive(Debug, Serialize)]
pub struct Plan {
    pub to: String,
    /// Another drive: every file is copied. On the same one the folder only gets another name.
    pub copy: bool,
    pub bytes: u64,
}

/// Where a copy is until it is whole, inside the new folder. What an earlier try left there (the power went) goes.
const PARTIAL: &str = ".aod-moving";
/// The engine's record: the last file to come into its place, so half a game is never taken for one.
const RECORD: &str = "hwaoi-compiler.json";
pub const CANCELLED: &str = "cancelled";

/// Gets the bytes of each piece that is copied, and can stop the copy.
type Told<'a> = dyn FnMut(u64) -> io::Result<()> + 'a;

/// What a move asks of the disks; a test puts others in their place.
struct Disk<'a> {
    rename: &'a dyn Fn(&Path, &Path) -> io::Result<()>,
    copy: &'a dyn Fn(&Path, &Path, &mut Told) -> io::Result<()>,
    free: &'a dyn Fn(&Path) -> Option<u64>,
}

const DISK: Disk = Disk {
    rename: &|from, to| crate::update::rename(from, to, Instant::now() + Duration::from_secs(10)),
    copy: &copy_file,
    free: &|dir| crate::system::disk_space(dir).map(|(free, _)| free),
};

/// The folder as the disk names it, links followed, also when its last parts are not made yet.
fn real(path: &Path) -> PathBuf {
    let there = path.ancestors().find(|p| p.exists()).unwrap_or(path);
    let whole = there.canonicalize().unwrap_or_else(|_| there.to_path_buf());
    paths::plain(match path.strip_prefix(there) {
        Ok(rest) if !rest.as_os_str().is_empty() => whole.join(rest),
        _ => whole,
    })
}

#[cfg(unix)]
fn same_drive(a: &Path, b: &Path) -> bool {
    use std::os::unix::fs::MetadataExt;
    let of = |p: &Path| p.ancestors().find_map(|p| fs::metadata(p).ok()).map(|m| m.dev());
    of(a).is_some() && of(a) == of(b)
}

#[cfg(windows)]
fn same_drive(a: &Path, b: &Path) -> bool {
    use std::os::windows::ffi::OsStrExt;
    let of = |p: &Path| {
        let name: Vec<u16> = p.as_os_str().encode_wide().chain([0]).collect();
        let mut root = vec![0u16; name.len().max(261)];
        // SAFETY: a name that ends in 0, and a buffer of the length given.
        let ok = unsafe {
            windows_sys::Win32::Storage::FileSystem::GetVolumePathNameW(name.as_ptr(), root.as_mut_ptr(), root.len() as u32)
        };
        (ok != 0).then(|| String::from_utf16_lossy(&root[..root.iter().position(|c| *c == 0).unwrap_or(0)]).to_lowercase())
    };
    of(a).is_some() && of(a) == of(b)
}

/// The folder the game is in, links followed, and the one it goes to, or why it cannot.
fn ends(output: &Path, to: &Path, engine: Option<&Path>) -> Result<(PathBuf, PathBuf), String> {
    if config::engine_state(output).is_none() {
        return Err("There is no game to move yet: open Setup".into());
    }
    let from = real(output);
    let to: PathBuf = std::path::absolute(to).map_err(|e| e.to_string())?.components().collect();   // no separator at the end
    let there = real(&to);
    if there.starts_with(&from) || engine.is_some_and(|e| there.starts_with(real(e))) {
        return Err("Choose another folder: this one belongs to the game or to Age of Decomp's engine".into());
    }
    match fs::read_dir(&to) {
        Ok(mut inside) => if inside.any(|e| e.is_ok_and(|e| e.file_name() != PARTIAL)) {
            return Err("That folder is not empty. Choose an empty one, or make a new one.".into());
        },
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(format!("That folder cannot be used ({e}). Choose another one.")),
    }
    Ok((from, to))
}

fn room(disk: &Disk, to: &Path, bytes: u64) -> Result<(), String> {
    let gb = |bytes: u64| format!("{:.1}", bytes as f64 / (1u64 << 30) as f64);
    let there = to.ancestors().find(|p| p.exists()).unwrap_or(to);
    // 256 MB more than the files: they take whole blocks, and the game writes as soon as it plays.
    let need = bytes + (256 << 20);
    match (disk.free)(there) {
        Some(free) if free < need =>
            Err(format!("The game needs {} GB on that drive, and only {} GB are free there", gb(need), gb(free))),
        _ => Ok(()),
    }
}

/// What moving the game of `output` to `to` takes. Reads through the game's folder.
pub fn plan(output: &Path, to: &Path, engine: Option<&Path>) -> Result<Plan, String> {
    let (from, to) = ends(output, to, engine)?;
    let copy = !same_drive(&from, &real(&to));
    let bytes = if copy { tree(&from)?.values().flatten().sum() } else { size(&from, None) };
    if copy {
        room(&DISK, &to, bytes)?;
    }
    Ok(Plan { to: to.to_string_lossy().into_owned(), copy, bytes })
}

/// Everything below `dir` by its path from there: a file with its size, a folder with `None`. A link stops a copy: what
/// it leads to is the player's own arrangement, and a copy would lose it or bring all of it along.
fn tree(dir: &Path) -> Result<BTreeMap<PathBuf, Option<u64>>, String> {
    let mut found = BTreeMap::new();
    let mut open = vec![PathBuf::new()];
    let failed = |e: io::Error| format!("The game's folder cannot be read ({e}). Nothing has changed.");
    while let Some(inside) = open.pop() {
        for e in fs::read_dir(dir.join(&inside)).map_err(failed)? {
            let e = e.map_err(failed)?;
            let (name, kind) = (inside.join(e.file_name()), e.file_type().map_err(failed)?);
            if kind.is_dir() {
                open.push(name.clone());
                found.insert(name, None);
            } else if kind.is_file() {
                found.insert(name, Some(e.metadata().map_err(failed)?.len()));
            } else {
                return Err(format!("The game's folder has a link in it, {}, which cannot go to another drive. Nothing has changed: \
                                    put the files themselves there, then try again.", name.display()));
            }
        }
    }
    Ok(found)
}

/// The file keeps its times: Ninja and the generator compile and translate again what is newer than they remember.
fn copy_file(from: &Path, to: &Path, told: &mut Told) -> io::Result<()> {
    let mut source = fs::File::open(from)?;
    let about = source.metadata()?;
    let mut target = fs::File::create_new(to)?;
    let mut buffer = vec![0u8; about.len().clamp(1, 4 << 20) as usize];
    loop {
        let n = source.read(&mut buffer)?;
        if n == 0 { break; }
        target.write_all(&buffer[..n])?;
        told(n as u64)?;
    }
    if from.components().any(|c| c.as_os_str() == "saves") {
        target.sync_all()?;   // the one thing here no setup can make again: on the disk before the old one goes
    }
    target.set_times(fs::FileTimes::new().set_modified(about.modified()?))?;
    drop(target);
    fs::set_permissions(to, about.permissions())
}

/// Moves the game of `output` to `to`. On the same drive the folder gets its new name; on another one every file is
/// copied, the copy compared with the game (each file and its size), and only when `switch` has made it the launcher's
/// game folder does the old one go. Whatever fails before that leaves the old folder as it was and takes away what was
/// copied. `Ok(Some(old))`: the game is in its new folder, and the old one could not be removed whole.
pub fn move_game(output: &Path, to: &Path, engine: Option<&Path>, stop: &AtomicBool, progress: &mut dyn FnMut(f64),
                 switch: &mut dyn FnMut(&Path) -> Result<(), String>) -> Result<Option<PathBuf>, String> {
    move_with(&DISK, output, to, engine, stop, progress, switch)
}

fn move_with(disk: &Disk, output: &Path, to: &Path, engine: Option<&Path>, stop: &AtomicBool, progress: &mut dyn FnMut(f64),
             switch: &mut dyn FnMut(&Path) -> Result<(), String>) -> Result<Option<PathBuf>, String> {
    let (from, to) = ends(output, to, engine)?;
    // Saves a setup set aside beside the folder (prepare.rs) go along with it.
    for line in crate::prepare::put_back_kept_files(&from) {
        eprintln!("Age of Decomp: {line}");
    }
    let existed = to.is_dir();
    let copied = !(same_drive(&from, &real(&to)) && rename_whole(disk, &from, &to, existed, switch)?);
    if copied {
        let _ = fs::remove_dir_all(to.join(PARTIAL));
        let list = tree(&from)?;
        room(disk, &to, list.values().flatten().sum())?;
        if let Err(e) = copy_whole(disk, &from, &to, &list, stop, progress, switch) {
            let _ = fs::remove_dir_all(to.join(PARTIAL));
            for name in list.keys().filter(|name| name.components().count() == 1) {
                let _ = fs::remove_dir_all(to.join(name)).or_else(|_| fs::remove_file(to.join(name)));
            }
            if !existed {
                let _ = fs::remove_dir(&to);
            }
            return Err(e);
        }
    }
    follow_in_settings(&[&from, output], &to);
    let left = copied && fs::remove_dir_all(&from).is_err() && from.exists();
    if fs::symlink_metadata(output).is_ok_and(|m| m.file_type().is_symlink()) {
        // The game was reached through a link: it leads nowhere now.
        let _ = if cfg!(windows) { fs::remove_dir(output) } else { fs::remove_file(output) };
    }
    Ok(left.then_some(from))
}

/// The folder under its new name; `false` when the two turn out to be on different drives.
fn rename_whole(disk: &Disk, from: &Path, to: &Path, existed: bool, switch: &mut dyn FnMut(&Path) -> Result<(), String>)
                -> Result<bool, String> {
    let failed = |e: io::Error| if matches!(e.raw_os_error(), Some(5 | 32)) && cfg!(windows) {
        "A program has a file of the game's folder open, so the game was not moved. Nothing has changed: close that program \
         (a file window, a backup), then try again.".to_string()
    } else {
        format!("The game could not be moved ({e}). Nothing has changed.")
    };
    if existed {
        let _ = fs::remove_dir_all(to.join(PARTIAL));
        fs::remove_dir(to).map_err(failed)?;
    } else if let Some(parent) = to.parent() {
        fs::create_dir_all(parent).map_err(failed)?;
    }
    let as_it_was = || if existed { let _ = fs::create_dir(to); };
    if let Err(e) = (disk.rename)(from, to) {
        as_it_was();
        return if e.kind() == io::ErrorKind::CrossesDevices { Ok(false) } else { Err(failed(e)) };
    }
    if let Err(e) = switch(to) {
        return Err(match (disk.rename)(to, from) {
            Ok(()) => {
                as_it_was();
                e
            }
            Err(_) => format!("The game is in {} now, but the launcher could not note it ({e}). Choose that folder in Setup.", to.display()),
        });
    }
    Ok(true)
}

fn copy_whole(disk: &Disk, from: &Path, to: &Path, list: &BTreeMap<PathBuf, Option<u64>>, stop: &AtomicBool,
              progress: &mut dyn FnMut(f64), switch: &mut dyn FnMut(&Path) -> Result<(), String>) -> Result<(), String> {
    let stopped = || stop.load(Ordering::SeqCst);
    let failed = |e: io::Error| if stopped() {
        CANCELLED.to_string()
    } else {
        format!("The game could not be copied to that folder ({e}). It is still in its old one and plays from there.")
    };
    let total = list.values().flatten().sum::<u64>().max(1);
    let staging = to.join(PARTIAL);
    fs::create_dir_all(&staging).map_err(failed)?;
    let mut done = 0u64;
    for (name, size) in list {
        // A folder comes before what is in it: the paths are in order.
        if size.is_none() {
            fs::create_dir(staging.join(name)).map_err(failed)?;
            continue;
        }
        (disk.copy)(&from.join(name), &staging.join(name), &mut |bytes| {
            done += bytes;
            progress(done as f64 / total as f64);
            if stopped() { Err(io::ErrorKind::Interrupted.into()) } else { Ok(()) }
        }).map_err(failed)?;
    }
    if tree(&staging)? != tree(from)? {
        return Err("The copy is not the same as the game, so it was not kept. The game is still in its old folder and plays from \
                    there: try again.".into());
    }
    if stopped() {
        return Err(CANCELLED.into());
    }
    let (last, first): (Vec<_>, Vec<_>) = list.keys().filter(|name| name.components().count() == 1).partition(|name| *name == Path::new(RECORD));
    for name in first.into_iter().chain(last) {
        (disk.rename)(&staging.join(name), &to.join(name)).map_err(failed)?;
    }
    let _ = fs::remove_dir(&staging);
    switch(to)
}

/// A folder the player wrote into the game's settings by hand (`mods_dir`) that was inside the game's folder is in the new
/// one now.
fn follow_in_settings(from: &[&Path], to: &Path) {
    let file = paths::game_ini(to);
    let Ok(Some(mut ini)) = crate::settings::existing_ini(&file) else { return };
    let mut changed = false;
    for (key, value) in ini.values() {
        if let Some(rest) = from.iter().find_map(|old| Path::new(&value).strip_prefix(old).ok()) {
            ini.set(&key, &to.join(rest).to_string_lossy(), "");
            changed = true;
        }
    }
    if changed && let Err(e) = ini.save(&file) {
        eprintln!("Age of Decomp: {} still names the game's old folder ({e})", file.display());
    }
}

// ── Portable ────────────────────────────────────────────────────────────────────────────────────────────────────────

fn portable_file(exe_dir: &Path) -> PathBuf {
    exe_dir.join("portable.txt")
}

/// What the launcher keeps in its data folder. The game's folder, inside it by default, is not of these: it stays.
const OWN: [&str; 7] = ["launcher.json", "hwaoi.pending.ini", "logs", "ngx", "nup-checked.json", "diagnostics", "diagnostics-consent"];

/// Keeps the launcher's data beside the program from its next start on, or in the user's folder again. Everything is
/// copied before `portable.txt`, which decides, is made or removed, and the old copies go last: a step that fails leaves
/// the launcher with the data it had.
pub fn set_portable(on: bool, cfg: &Config, paths: &Paths) -> Result<(), String> {
    set_portable_with(on, cfg, paths, &paths::standalone_data_dir())
}

fn set_portable_with(on: bool, cfg: &Config, paths: &Paths, standalone: &Path) -> Result<(), String> {
    let beside = paths.exe_dir.join("data");
    let (from, to) = (&paths.data, if on { beside.as_path() } else { standalone });
    if from == to {
        return Err("The launcher's data is there already".into());
    }
    let failed = |e: io::Error| format!("The launcher's data could not be moved ({e}). Nothing has changed.");
    let there: Vec<&str> = OWN.into_iter().filter(|name| from.join(name).exists()).collect();
    let (partial, before) = (to.join(PARTIAL), to.join(format!("before-{}", paths::stamp())));
    let mut placed: Vec<&str> = Vec::new();
    let mut aside: Vec<&str> = Vec::new();
    let result = (|| -> Result<(), String> {
        let _ = fs::remove_dir_all(&partial);
        fs::create_dir_all(&partial).map_err(failed)?;
        for name in &there {
            copy_all(&from.join(name), &partial.join(name)).map_err(failed)?;
        }
        // The marks of the launchers that run now (diagnostics.rs): each takes its own away where it knows it, and one left
        // behind would count as a crash.
        for mark in fs::read_dir(partial.join("diagnostics")).into_iter().flatten().flatten() {
            if mark.file_name().to_string_lossy().starts_with("active-") {
                fs::remove_file(mark.path()).map_err(failed)?;
            }
        }
        // A game that is in the old folder by default has to be named now.
        let mut cfg = cfg.clone();
        let output = cfg.output(paths);
        let built = output.read_dir().is_ok_and(|mut inside| inside.next().is_some());
        cfg.output = (built || output != paths.default_game_dir()).then(|| output.to_string_lossy().into_owned());
        paths::write_whole(&partial.join("launcher.json"), cfg.text(&Paths { data: to.to_path_buf(), ..paths.clone() }).as_bytes())
            .map_err(failed)?;
        for name in OWN {
            if to.join(name).exists() {   // from another time the launcher kept its data there
                fs::create_dir_all(&before).and_then(|_| fs::rename(to.join(name), before.join(name))).map_err(failed)?;
                aside.push(name);
            }
            if partial.join(name).exists() {
                fs::rename(partial.join(name), to.join(name)).map_err(failed)?;
                placed.push(name);
            }
        }
        let file = portable_file(&paths.exe_dir);
        if on {
            fs::write(&file, "Age of Decomp keeps its own data in the folder \"data\" beside this file.\n").map_err(failed)
        } else {
            fs::remove_file(&file).map_err(failed)
        }
    })();
    let _ = fs::remove_dir_all(&partial);
    let remove = |path: PathBuf| fs::remove_dir_all(&path).or_else(|_| fs::remove_file(&path));
    if result.is_err() {
        for name in placed {
            let _ = remove(to.join(name));
        }
        for name in aside {
            let _ = fs::rename(before.join(name), to.join(name));
        }
        let _ = fs::remove_dir(&before);
        let _ = fs::remove_dir(to);   // only when nothing else is in it
        return result;
    }
    for name in there {
        let _ = remove(from.join(name));
    }
    let _ = fs::remove_dir(from);
    Ok(())
}

fn copy_all(from: &Path, to: &Path) -> io::Result<()> {
    if !from.is_dir() {
        return copy_file(from, to, &mut |_| Ok(()));
    }
    fs::create_dir_all(to)?;
    for e in fs::read_dir(from)? {
        let e = e?;
        copy_all(&e.path(), &to.join(e.file_name()))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A built game with a save, on this disk.
    struct Built {
        root: PathBuf,
        game: PathBuf,
    }

    impl Built {
        fn new(name: &str) -> Built {
            let root = std::env::temp_dir().join(format!("aod-folders-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&root);
            fs::create_dir_all(&root).unwrap();
            let root = paths::plain(root.canonicalize().unwrap());
            let game = root.join("old");
            for dir in [paths::game_bin_dir(&game), paths::saves_dir(&game).join("save"), game.join("work/game/romfs"), game.join("mods")] {
                fs::create_dir_all(dir).unwrap();
            }
            fs::write(game.join(RECORD), r#"{"status": "complete", "aod_prepare_version": 1000}"#).unwrap();
            fs::write(paths::game_exe(&game), "a game").unwrap();
            fs::write(paths::game_ini(&game), "[settings]\nvolume = 50\n").unwrap();
            fs::write(paths::saves_dir(&game).join("save/DATA.BIN"), "progress").unwrap();
            fs::write(game.join("work/game/romfs/cache.bin"), vec![7u8; 5 << 20]).unwrap();
            let old = std::time::SystemTime::UNIX_EPOCH + Duration::from_secs(1_700_000_000);
            fs::File::options().write(true).open(paths::game_exe(&game)).unwrap()
                .set_times(fs::FileTimes::new().set_modified(old)).unwrap();
            Built { root, game }
        }

        fn whole(&self, at: &Path) -> bool {
            fs::read(at.join("work/game/romfs/cache.bin")).is_ok_and(|b| b == vec![7u8; 5 << 20])
                && fs::read_to_string(paths::saves_dir(at).join("save/DATA.BIN")).is_ok_and(|t| t == "progress")
                && fs::read_to_string(paths::game_exe(at)).is_ok_and(|t| t == "a game")
                && at.join("mods").is_dir()
                && config::engine_state(at).is_some()
        }
    }

    impl Drop for Built {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    fn other_drive(from: &Path, to: &Path) -> io::Result<()> {
        // only the whole folder's: what is on the new drive moves there
        if to.parent().is_some_and(|p| p.join(PARTIAL).exists()) { fs::rename(from, to) } else { Err(io::ErrorKind::CrossesDevices.into()) }
    }
    const OTHER_DRIVE: Disk = Disk { rename: &other_drive, copy: &copy_file, free: &|_| Some(1 << 40) };

    #[test]
    fn a_game_on_the_same_drive_gets_another_name() {
        let b = Built::new("rename");
        let to = b.root.join("new place").join("game");
        assert!(!plan(&b.game, &to, None).unwrap().copy);
        let mut noted = None;
        let left = move_game(&b.game, &to, None, &AtomicBool::new(false), &mut |_| {}, &mut |to| { noted = Some(to.to_path_buf()); Ok(()) }).unwrap();
        assert_eq!((left, noted.as_deref()), (None, Some(to.as_path())));
        assert!(b.whole(&to) && !b.game.exists());
        // ... and into an empty folder that is there
        let empty = b.root.join("empty");
        fs::create_dir(&empty).unwrap();
        move_game(&to, &empty, None, &AtomicBool::new(false), &mut |_| {}, &mut |_| Ok(())).unwrap();
        assert!(b.whole(&empty) && !to.exists());
        // The launcher's settings cannot be written: the game is where it was.
        let refused = move_game(&empty, &b.game, None, &AtomicBool::new(false), &mut |_| {}, &mut |_| Err("no settings".into()));
        assert_eq!(refused.unwrap_err(), "no settings");
        assert!(b.whole(&empty) && !b.game.exists());
    }

    #[test]
    fn a_game_for_another_drive_is_copied_compared_and_only_then_removed() {
        let b = Built::new("copy");
        let to = b.root.join("new");
        // what a try that lost its power left
        fs::create_dir_all(to.join(PARTIAL).join("work")).unwrap();
        fs::write(to.join(PARTIAL).join(RECORD), "half").unwrap();
        fs::write(paths::game_ini(&b.game), format!("mods_dir = {}\nvolume = 50\n", b.game.join("my mods").display())).unwrap();
        let (mut told, mut there) = (Vec::new(), false);
        let left = move_with(&OTHER_DRIVE, &b.game, &to, None, &AtomicBool::new(false), &mut |f| told.push(f), &mut |new| {
            there = b.whole(new) && b.whole(&b.game);
            Ok(())
        }).unwrap();
        assert!(there, "both are whole when the launcher takes the new one");
        assert_eq!(left, None);
        assert!(b.whole(&to) && !b.game.exists() && !to.join(PARTIAL).exists());
        assert!(told.is_sorted() && told.last() == Some(&1.0));
        let time = fs::metadata(paths::game_exe(&to)).unwrap().modified().unwrap();
        assert_eq!(time.duration_since(std::time::UNIX_EPOCH).unwrap().as_secs(), 1_700_000_000, "or the setup compiles it all again");
        let ini = crate::ini::Ini::load(&paths::game_ini(&to)).unwrap().values();
        assert_eq!(ini.get("mods_dir").map(PathBuf::from), Some(to.join("my mods")));
        assert_eq!(ini.get("volume").map(String::as_str), Some("50"));
    }

    #[test]
    fn a_move_that_fails_leaves_the_old_game_and_no_copy() {
        let b = Built::new("fails");
        let (to, empty) = (b.root.join("new"), b.root.join("empty"));
        fs::create_dir(&empty).unwrap();
        let full = |from: &Path, to: &Path, told: &mut Told| {
            if from.ends_with("cache.bin") { fs::write(to, "half")?; Err(io::ErrorKind::StorageFull.into()) } else { copy_file(from, to, told) }
        };
        let short = |from: &Path, to: &Path, told: &mut Told| {
            if from.ends_with("DATA.BIN") { fs::write(to, "prog") } else { copy_file(from, to, told) }
        };
        let missing = |from: &Path, to: &Path, told: &mut Told| {
            if from.ends_with("DATA.BIN") { Ok(()) } else { copy_file(from, to, told) }
        };
        let try_it = |disk: &Disk, to: &Path, stop: bool, switch: Result<(), String>| {
            let said = move_with(disk, &b.game, to, None, &AtomicBool::new(stop), &mut |_| {}, &mut |_| switch.clone()).unwrap_err();
            assert!(b.whole(&b.game), "{said}");
            said
        };
        for to in [&to, &empty] {
            assert!(try_it(&Disk { copy: &full, ..OTHER_DRIVE }, to, false, Ok(())).starts_with("The game could not be copied"));
            assert!(try_it(&Disk { copy: &short, ..OTHER_DRIVE }, to, false, Ok(())).starts_with("The copy is not the same"));
            assert!(try_it(&Disk { copy: &missing, ..OTHER_DRIVE }, to, false, Ok(())).starts_with("The copy is not the same"));
            assert_eq!(try_it(&OTHER_DRIVE, to, true, Ok(())), CANCELLED);
            assert_eq!(try_it(&OTHER_DRIVE, to, false, Err("no settings".into())), "no settings");
            assert_eq!(try_it(&Disk { free: &|_| Some(100 << 20), ..OTHER_DRIVE }, to, false, Ok(())),
                       "The game needs 0.3 GB on that drive, and only 0.1 GB are free there");
        }
        assert!(!to.exists(), "made for the move");
        assert_eq!(fs::read_dir(&empty).unwrap().count(), 0, "the player's own folder, empty as it was");
    }

    /// With AOD_TEST_OTHER_DRIVE=<a folder on another drive>: the same with the system's own calls.
    #[test]
    #[ignore]
    fn a_real_move_to_another_drive() {
        let b = Built::new("real");
        let there = PathBuf::from(std::env::var("AOD_TEST_OTHER_DRIVE").expect("AOD_TEST_OTHER_DRIVE")).join("moved game");
        let _ = fs::remove_dir_all(&there);
        let asked = plan(&b.game, &there, None).unwrap();
        assert!(asked.copy && asked.bytes > 5 << 20, "{asked:?}");
        let stopped = move_game(&b.game, &there, None, &AtomicBool::new(true), &mut |_| {}, &mut |_| Ok(()));
        assert_eq!(stopped.unwrap_err(), CANCELLED);
        assert!(b.whole(&b.game) && !there.exists());
        assert_eq!(move_game(&b.game, &there, None, &AtomicBool::new(false), &mut |_| {}, &mut |_| Ok(())).unwrap(), None);
        assert!(b.whole(&there) && !b.game.exists());
        assert_eq!(move_game(&there, &b.game, None, &AtomicBool::new(false), &mut |_| {}, &mut |_| Ok(())).unwrap(), None);
        assert!(b.whole(&b.game) && !there.exists());
    }

    /// A junction on Windows, which needs no rights, a symbolic link elsewhere.
    fn dir_link(target: &Path, link: &Path) {
        #[cfg(windows)]
        assert!(std::process::Command::new("cmd").args(["/C", "mklink", "/J"]).arg(link).arg(target).output().unwrap().status.success());
        #[cfg(unix)]
        std::os::unix::fs::symlink(target, link).unwrap();
    }

    /// A game folder that is a link to another place: the game itself moves, and the link goes.
    #[test]
    fn a_game_behind_a_link_is_moved_itself() {
        let b = Built::new("link");
        let link = b.root.join("link");
        dir_link(&b.game, &link);
        let to = b.root.join("new");
        assert_eq!(move_game(&link, &to, None, &AtomicBool::new(false), &mut |_| {}, &mut |_| Ok(())).unwrap(), None);
        assert!(b.whole(&to) && !b.game.exists() && fs::symlink_metadata(&link).is_err());
        // One inside the game cannot go to another drive, and says so before anything is copied.
        let mods = b.root.join("my mods");
        fs::create_dir(&mods).unwrap();
        dir_link(&mods, &to.join("mods").join("linked"));
        let said = move_with(&OTHER_DRIVE, &to, &b.game, None, &AtomicBool::new(false), &mut |_| {}, &mut |_| Ok(())).unwrap_err();
        assert!(said.contains("linked") && b.whole(&to) && !b.game.exists(), "{said}");
    }

    #[test]
    fn folders_a_game_cannot_go_to_are_refused() {
        let b = Built::new("refused");
        let engine = b.root.join("engine");
        let full = b.root.join("full");
        for dir in [&engine, &full] {
            fs::create_dir(dir).unwrap();
        }
        fs::write(full.join("holiday.jpg"), "a picture").unwrap();
        let said = |to: &Path| plan(&b.game, to, Some(&engine)).unwrap_err();
        for to in [&b.game, &b.game.join("inside"), &engine.join("game")] {
            assert!(said(to).starts_with("Choose another folder"), "{}", to.display());
            assert!(move_game(&b.game, to, Some(&engine), &AtomicBool::new(false), &mut |_| {}, &mut |_| Ok(())).is_err());
        }
        assert!(said(&full).starts_with("That folder is not empty"));
        assert!(plan(&full, &b.root.join("new"), None).unwrap_err().starts_with("There is no game to move yet"));
        assert!(b.whole(&b.game) && full.join("holiday.jpg").is_file());
    }

    #[test]
    fn the_sizes_are_each_folders_own() {
        let b = Built::new("sizes");
        let data = b.root.join("data");
        let paths = Paths { exe_dir: b.root.clone(), data: data.clone(), engine: None };
        fs::create_dir_all(data.join("logs")).unwrap();
        fs::write(data.join("logs/prepare-1.log"), [0u8; 1000]).unwrap();
        let cfg = Config { output: Some(b.game.to_string_lossy().into_owned()), ..Config::default() };
        let of = |cfg: &Config| { let f = read(cfg, &paths); (f.game.bytes, f.saves.bytes, f.data.bytes) };
        assert_eq!(of(&cfg), (Some(size(&b.game, None)), Some(8), Some(1000)));
        assert_eq!(of(&Config::default()), (None, None, Some(1000)), "not built yet");
        fs::rename(&b.game, paths.default_game_dir()).unwrap();
        assert_eq!(of(&Config::default()), (Some(size(&data.join("game"), None)), Some(8), Some(1000)), "the game counts once");
    }

    #[test]
    fn portable_takes_the_launchers_data_along_and_leaves_the_game() {
        let b = Built::new("portable");
        let (exe_dir, home) = (b.root.join("program"), b.root.join("home"));
        fs::create_dir_all(&exe_dir).unwrap();
        fs::create_dir_all(home.join("logs")).unwrap();
        fs::create_dir_all(home.join("ngx")).unwrap();
        fs::create_dir_all(home.join("diagnostics")).unwrap();
        fs::write(home.join("diagnostics/active-4242.json"), "{}").unwrap();   // this launcher's, until it ends
        fs::write(home.join("diagnostics/game_crash.json"), "{}").unwrap();
        fs::write(home.join("logs/prepare-1.log"), "log").unwrap();
        fs::write(home.join("ngx/nvngx_dlss.dll"), "NVIDIA's").unwrap();
        let standalone = Paths { exe_dir: exe_dir.clone(), data: home.clone(), engine: None };
        fs::rename(&b.game, standalone.default_game_dir()).unwrap();   // where it is built by default, named nowhere
        let cfg = Config { nup: Some("D:/game.nup".into()), ..Config::default() };
        cfg.save(&standalone).unwrap();

        set_portable_with(true, &cfg, &standalone, &home).unwrap();
        let portable = Paths { data: exe_dir.join("data"), ..standalone.clone() };
        assert!(exe_dir.join("portable.txt").is_file());
        assert_eq!(fs::read_to_string(portable.data.join("ngx/nvngx_dlss.dll")).unwrap(), "NVIDIA's");
        assert!(portable.data.join("logs/prepare-1.log").is_file() && !portable.data.join(PARTIAL).exists());
        let marks: Vec<_> = fs::read_dir(portable.data.join("diagnostics")).unwrap().flatten().map(|e| e.file_name()).collect();
        assert_eq!(marks, ["game_crash.json"], "a running launcher's mark there would count as a crash at the next start");
        assert!(!home.join("launcher.json").exists() && !home.join("ngx").exists() && !home.join("logs").exists());
        let now = Config::load(&portable);
        assert_eq!(now.nup, cfg.nup);
        assert!(b.whole(&now.output(&portable)) && now.output(&portable) == home.join("game"), "the game stays and is found");
        assert!(fs::read_to_string(portable.config_file()).unwrap().contains("\"D:/game.nup\""));

        // Back, over what an earlier time left there.
        fs::write(home.join("launcher.json"), "{}").unwrap();
        set_portable_with(false, &now, &portable, &home).unwrap();
        assert!(!exe_dir.join("portable.txt").exists() && !portable.data.exists());
        assert_eq!(Config::load(&standalone).nup, cfg.nup);
        assert_eq!(fs::read_to_string(home.join("ngx/nvngx_dlss.dll")).unwrap(), "NVIDIA's");
        assert!(fs::read_dir(&home).unwrap().flatten().any(|e| e.path().join("launcher.json").is_file()), "nothing is overwritten");

        // A folder that takes no file: everything is where it was.
        fs::create_dir(exe_dir.join("portable.txt")).unwrap();
        assert!(set_portable_with(true, &now, &standalone, &home).unwrap_err().ends_with("Nothing has changed."));
        assert!(home.join("launcher.json").is_file() && home.join("ngx/nvngx_dlss.dll").is_file() && !portable.data.exists());
    }

    /// A game nobody built yet has no folder to name: it goes where the launcher's data is then.
    #[test]
    fn portable_before_the_first_build_builds_beside_the_program() {
        let b = Built::new("portable-first");
        let paths = Paths { exe_dir: b.root.join("program"), data: b.root.join("home"), engine: None };
        fs::create_dir_all(&paths.exe_dir).unwrap();
        let cfg = Config { output: Some(paths.default_game_dir().to_string_lossy().into_owned()), ..Config::default() };
        cfg.save(&paths).unwrap();
        set_portable_with(true, &cfg, &paths, &paths.data).unwrap();
        let portable = Paths { data: paths.exe_dir.join("data"), ..paths };
        assert_eq!(Config::load(&portable).output(&portable), portable.data.join("game"));
    }
}
