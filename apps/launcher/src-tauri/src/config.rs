//! The launcher's own settings (launcher.json in the data folder) and the game's build state.

use crate::paths::{self, Paths};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct UiPrefs {
    pub language: String,
    pub close_on_play: bool,
    pub check_updates: bool,
    pub jobs: u32,
}

impl Default for UiPrefs {
    fn default() -> Self {
        UiPrefs { language: "auto".into(), close_on_play: false, check_updates: true, jobs: 0 }
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Config {
    pub nup: Option<String>,
    pub update_nup: Option<String>,
    pub dlc_nup: Option<String>,
    pub output: Option<String>,
    /// The game folder used before `output`, when the player chose another one: its save is copied into the new
    /// folder the first time the game starts there (saves.rs).
    pub previous_output: Option<String>,
    pub ui: UiPrefs,
}

/// Why launcher.json gives no configuration.
enum Unread {
    /// Another program holds it (an antivirus scan, a backup): what is in it is not known.
    Held(std::io::Error),
    Bad(String),
}

impl Config {
    /// The game folder becomes `output`. The one it replaces is remembered when it has a save, or when none is
    /// remembered yet: a folder that never held a game would otherwise take the place of the one with the player's save,
    /// and the game would start from its beginning.
    pub fn set_output(&mut self, output: String, paths: &Paths) {
        let default = || {
            let dir = paths.default_game_dir();   // named nowhere (`text`)
            crate::saves::has_save(&paths::saves_dir(&dir)).then(|| dir.to_string_lossy().into_owned())
        };
        if let Some(old) = self.output.take().or_else(default).filter(|old| *old != output)
            && (self.previous_output.is_none() || crate::saves::has_save(&paths::saves_dir(Path::new(&old))))
        {
            self.previous_output = Some(old);
        }
        self.output = Some(output);
    }

    /// What the file has now; `None`: there is none.
    fn read(paths: &Paths) -> Result<Option<Config>, Unread> {
        match std::fs::read(paths.config_file()) {
            Ok(bytes) => serde_json::from_slice::<Config>(&bytes).map(|c| Some(c.found(paths))).map_err(|e| Unread::Bad(e.to_string())),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(e) => Err(Unread::Held(e)),
        }
    }

    /// A file another program holds for a moment is read again.
    fn read_patiently(paths: &Paths) -> Result<Option<Config>, Unread> {
        let mut read = Config::read(paths);
        for _ in 0..4 {
            if !matches!(read, Err(Unread::Held(_))) { break; }
            std::thread::sleep(std::time::Duration::from_millis(150));
            read = Config::read(paths);
        }
        read
    }

    pub fn load(paths: &Paths) -> Config {
        let file = paths.config_file();
        // One that cannot be read is never set aside as bad: only one whose contents are not a configuration is (the
        // ninth audit).
        let error = match Config::read_patiently(paths) {
            Ok(config) => return config.unwrap_or_default(),
            Err(Unread::Bad(e)) => e,
            Err(Unread::Held(e)) => {
                eprintln!("{} could not be read ({e}); the launcher starts with its defaults and leaves the file as it is",
                          file.display());
                return Config::default();
            }
        };
        let mut bad = file.with_file_name(format!("launcher.json.bad-{}", paths::stamp()));
        let mut n = 0;
        while bad.exists() {
            n += 1;
            bad = file.with_file_name(format!("launcher.json.bad-{}-{n}", paths::stamp()));
        }
        match std::fs::rename(&file, &bad) {
            Ok(()) => eprintln!("{} could not be read ({error}); kept as {}", file.display(), bad.display()),
            Err(e) => eprintln!("{} could not be read ({error}); could not preserve it ({e})", file.display()),
        }
        Config::default()
    }

    /// The file as it is now in the place of this copy of it: another window or aod-cli may have written it. `self` stays
    /// when there is no file, or none that can be read.
    pub fn refresh(&mut self, paths: &Paths) {
        if let Ok(Some(now)) = Config::read(paths) { *self = now; }
    }

    /// One change of launcher.json: made to what the file has now, and written back. This copy can be older than the file
    /// (two windows, aod-cli beside one, a start while an antivirus held the file): written back whole, it undid what the
    /// file had got since, the game's folder too. Without a file, `self` is where the change is made.
    pub fn change(&self, paths: &Paths, change: impl FnOnce(&mut Config)) -> Result<Config, String> {
        let mut next = self.writable(paths)?.unwrap_or_else(|| self.clone());
        change(&mut next);
        next.write(paths)?;
        Ok(next)
    }

    pub fn save(&self, paths: &Paths) -> Result<(), String> {
        self.writable(paths)?;
        self.write(paths)
    }

    /// What the file has; an error when it must not be written over: a failed backup in `load` must never turn a later
    /// settings change into data loss.
    fn writable(&self, paths: &Paths) -> Result<Option<Config>, String> {
        Config::read_patiently(paths).map_err(|e| match e {
            Unread::Bad(_) => format!("{} is invalid; preserve or repair it before saving", paths.config_file().display()),
            Unread::Held(e) => e.to_string(),
        })
    }

    fn write(&self, paths: &Paths) -> Result<(), String> {
        paths::write_whole(&paths.config_file(), self.text(paths).as_bytes()).map_err(|e| e.to_string())
    }

    /// The file's text. The game's default folder is not named, and one inside a portable program's folder only from there:
    /// that folder can be renamed, moved or get another drive letter, with the game in it.
    pub(crate) fn text(&self, paths: &Paths) -> String {
        let mut file = self.clone();
        file.output = file.output.filter(|o| Path::new(o) != paths.default_game_dir());
        if paths.portable() {
            for folder in [&mut file.output, &mut file.previous_output].into_iter().flatten() {
                if let Ok(inside) = Path::new(folder).strip_prefix(&paths.exe_dir) {
                    *folder = inside.to_string_lossy().into_owned();
                }
            }
        }
        serde_json::to_string_pretty(&file).unwrap()
    }

    /// The file's folders where they are now (`text`).
    fn found(mut self, paths: &Paths) -> Config {
        for folder in [&mut self.output, &mut self.previous_output] {
            *folder = folder.take().filter(|f| !f.is_empty()).map(|f| match Path::new(&f).is_relative() {
                true => paths.exe_dir.join(f).to_string_lossy().into_owned(),
                false => f,
            });
        }
        // Up to 0.4.9 the default folder was named whole: once the program's folder has moved, that names nothing.
        if paths.portable()
            && self.output.as_deref().map(Path::new).is_some_and(|o| o.ends_with("data/game") && !o.exists())
            && engine_state(&paths.default_game_dir()).is_some()
        {
            self.output = None;
        }
        self
    }

    pub fn output(&self, paths: &Paths) -> PathBuf {
        self.output.as_ref().map(PathBuf::from).unwrap_or_else(|| paths.default_game_dir())
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct GameState {
    pub nup: Option<String>,
    pub update_nup: Option<String>,
    pub dlc_nup: Option<String>,
    pub output: String,
    pub status: &'static str,
    pub nup_present: bool,
    /// The engine this launcher carries is not the one the game was built with: a rebuild brings its changes, and
    /// the build the player has still plays (a rebuild that is needed is `status` "stale").
    pub engine_changed: bool,
    /// With `engine_changed`, the settings that game does not know yet: they do nothing until it is rebuilt.
    pub unknown_settings: Vec<&'static str>,
}

/// The engine's own state file in the output folder (compiler/backend.py `STATE`).
pub fn engine_state(output: &Path) -> Option<serde_json::Value> {
    let text = std::fs::read_to_string(output.join("hwaoi-compiler.json")).ok()?;
    serde_json::from_str(&text).ok()
}

/// The engine revision of a bundle (`bundle.json`, written by tools/engine.py stage); None for a folder without one.
pub fn bundle_revision(engine: &Path) -> Option<String> {
    let text = std::fs::read_to_string(engine.join("bundle.json")).ok()?;
    let json: serde_json::Value = serde_json::from_str(&text).ok()?;
    json.get("source_revision")?.as_str().filter(|r| !r.is_empty()).map(str::to_string)
}

/// A complete build made by another engine revision than the bundle's. Unknown on either side is not a change.
pub fn engine_changed(state: &serde_json::Value, bundle: Option<&str>) -> bool {
    match (state.get("source_revision").and_then(|r| r.as_str()), bundle) {
        (Some(built), Some(now)) => !built.is_empty() && built != now,
        _ => false,
    }
}

/// The settings of the catalogue that the game built in `output` does not know, from the source it was built with
/// (`known` in the game folder's runtime/cfg.c, what the game itself goes by). Empty too when that cannot be read.
fn unknown_settings(output: &Path) -> Vec<&'static str> {
    let source = std::fs::read_to_string(output.join("runtime").join("cfg.c")).unwrap_or_default();
    let Some((table, _)) = source.split_once("known[] = {").and_then(|(_, rest)| rest.split_once("};")) else { return Vec::new() };
    let known: std::collections::HashSet<&str> = table.split('"').skip(1).step_by(2).collect();
    crate::settings::catalog().iter().map(|s| s.key.as_str()).filter(|key| !known.contains(key.to_ascii_uppercase().as_str())).collect()
}

/// Which version and engine made the game in `output`. A report carries this launcher's version, and the game can be weeks
/// older (GitHub #201): its log, `--play` and the diagnostics say which one it is.
#[derive(Clone, Debug, PartialEq)]
pub struct Built {
    /// `None`: the folder does not say.
    pub version: Option<String>,
    pub(crate) engine: Option<String>,
    /// This version's engine, when it is another one (`engine_changed`).
    pub(crate) newer: Option<String>,
}

impl Built {
    pub fn of(output: &Path, engine: Option<&Path>) -> Built {
        let marker = std::fs::read(crate::prepare::ready_marker(output)).ok()
            .and_then(|b| serde_json::from_slice::<serde_json::Value>(&b).ok()).unwrap_or_default();
        let state = engine_state(output).unwrap_or_default();
        let bundle = engine.and_then(bundle_revision);
        let short = |revision: &str| revision.chars().take(8).collect::<String>();
        Built {
            version: marker["compiler_version"].as_str().map(str::to_string),
            engine: state["source_revision"].as_str().filter(|r| !r.is_empty()).map(short),
            newer: bundle.filter(|b| engine_changed(&state, Some(b))).map(|b| short(&b)),
        }
    }

    /// Made by another engine than this version's.
    pub fn older(&self) -> bool {
        self.newer.is_some()
    }

    pub fn by(&self) -> String {
        format!("{} (engine {})", self.version.as_deref().unwrap_or("an unknown version"), self.engine.as_deref().unwrap_or("unknown"))
    }

    /// The version the diagnostics count this game under; `None`: an older one that is not known.
    pub fn counted_as(&self) -> Option<&str> {
        self.version.as_deref().or((!self.older()).then_some(crate::VERSION))
    }

    /// The first line of the game's log, and what `--play` says of an older game.
    pub fn line(&self) -> String {
        match &self.newer {
            None => format!("Age of Decomp {} starts the game, built by {}", crate::VERSION, self.by()),
            Some(now) => format!("Age of Decomp {} starts a game built by {}, not by its own engine ({now}): rebuild the game to get what \
                                  has changed since", crate::VERSION, self.by()),
        }
    }
}

pub(crate) fn prepare_version() -> u64 {
    include_str!("../../../../packaging/prepare-version.txt")
        .trim().parse().expect("prepare-version.txt must contain a number")
}

pub fn rebuild_required(state: &serde_json::Value) -> bool {
    // Releases before the compatibility marker require one migration build.
    // UI-only releases keep this number unchanged.
    state["aod_prepare_version"].as_u64().unwrap_or(0) < prepare_version()
}

pub fn game_state(cfg: &Config, paths: &Paths) -> GameState {
    let output = cfg.output(paths);
    let st = engine_state(&output);
    let exe = paths::game_exe(&output);
    let status = match st.as_ref().and_then(|s| s.get("status")).and_then(|s| s.as_str()) {
        Some("complete") if exe.is_file() => {
            if st.as_ref().is_some_and(rebuild_required) { "stale" } else { "complete" }
        }
        Some(_) => "incomplete",
        None => "none",
    };
    let bundle = paths.engine.as_deref().and_then(bundle_revision);
    let engine_changed = status == "complete" && st.as_ref().is_some_and(|s| engine_changed(s, bundle.as_deref()));
    // Without the launcher's own word (its settings were lost), the player's files are those the game was built from.
    let (nup, update_nup, dlc_nup) = if cfg.nup.is_some() {
        (cfg.nup.clone(), cfg.update_nup.clone(), cfg.dlc_nup.clone())
    } else {
        let of = |key: &str| st.as_ref().and_then(|s| s[key].as_str()).map(str::to_string);
        (of("nup"), of("update_nup"), of("dlc_nup"))
    };
    GameState {
        nup_present: nup.as_ref().is_some_and(|n| Path::new(n).is_file()),
        nup,
        update_nup,
        dlc_nup,
        unknown_settings: if engine_changed { unknown_settings(&output) } else { Vec::new() },
        output: output.to_string_lossy().into_owned(),
        status,
        engine_changed,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_changes_to_the_setup_contract_require_rebuilding() {
        let required = prepare_version();
        assert!(rebuild_required(&serde_json::json!({"status": "complete", "source_revision": "old"})));
        assert!(rebuild_required(&serde_json::json!({"aod_prepare_version": required - 1})));
        assert!(!rebuild_required(&serde_json::json!({"aod_prepare_version": required, "source_revision": "old"})));
        assert!(!rebuild_required(&serde_json::json!({"aod_prepare_version": required + 1})));
    }

    #[test]
    fn another_engine_revision_offers_a_rebuild_and_an_unknown_one_does_not() {
        let built = serde_json::json!({"status": "complete", "source_revision": "aaa"});
        assert!(engine_changed(&built, Some("bbb")));
        assert!(!engine_changed(&built, Some("aaa")));
        assert!(!engine_changed(&built, None));
        assert!(!engine_changed(&serde_json::json!({"status": "complete"}), Some("bbb")));
        assert!(!engine_changed(&serde_json::json!({"source_revision": ""}), Some("bbb")));
        let dir = std::env::temp_dir().join(format!("aod-bundle-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        assert_eq!(bundle_revision(&dir), None);
        std::fs::write(dir.join("bundle.json"), r#"{"source_revision": "abc", "files": {}}"#).unwrap();
        assert_eq!(bundle_revision(&dir).as_deref(), Some("abc"));
        std::fs::write(dir.join("bundle.json"), "{}").unwrap();
        assert_eq!(bundle_revision(&dir), None);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn invalid_config_is_preserved_before_using_defaults() {
        let root = std::env::temp_dir().join(format!(
            "aod-config-{}-{}",
            std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()
        ));
        std::fs::create_dir_all(&root).unwrap();
        let paths = Paths { exe_dir: root.clone(), data: root.clone(), engine: None };
        std::fs::write(paths.config_file(), b"{invalid").unwrap();
        let cfg = Config::load(&paths);
        assert!(cfg.nup.is_none() && cfg.output.is_none());
        assert!(!paths.config_file().exists());
        let bad: Vec<_> = std::fs::read_dir(&root).unwrap().map(|e| e.unwrap().path()).collect();
        assert_eq!(bad.len(), 1);
        assert!(bad[0].file_name().unwrap().to_string_lossy().starts_with("launcher.json.bad-"));
        assert_eq!(std::fs::read(&bad[0]).unwrap(), b"{invalid");
        let _ = std::fs::remove_dir_all(root);
    }

    /// Build pressed for a folder that never got a game, then for a third one: the first folder's save was forgotten.
    #[test]
    fn a_folder_without_a_save_does_not_replace_the_remembered_one() {
        let root = std::env::temp_dir().join(format!("aod-config-previous-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let folder = |name: &str| root.join(name).to_string_lossy().into_owned();
        let save = |name: &str| {
            let account = paths::saves_dir(&root.join(name)).join("save").join("01ffeeddccbbaa998877665544332211");
            std::fs::create_dir_all(&account).unwrap();
            std::fs::write(account.join("DATA.BIN"), "progress").unwrap();
        };
        save("played");
        let paths = Paths { exe_dir: root.clone(), data: root.join("data"), engine: None };
        let mut cfg = Config { output: Some(folder("played")), ..Config::default() };
        cfg.set_output(folder("empty"), &paths);
        assert_eq!(cfg.previous_output, Some(folder("played")));
        cfg.set_output(folder("third"), &paths);
        assert_eq!((cfg.output.clone(), cfg.previous_output.clone()), (Some(folder("third")), Some(folder("played"))));
        assert_eq!(crate::saves::earlier_profiles(&cfg, &root.join("third"))[0], paths::saves_dir(&root.join("played")));
        save("third");
        cfg.set_output(folder("fourth"), &paths);
        assert_eq!(cfg.previous_output, Some(folder("third")), "the newest folder with a save");
        // The first folder is remembered with or without one: nothing better is known.
        let mut first = Config { output: Some(folder("empty")), ..Config::default() };
        first.set_output(folder("third"), &paths);
        assert_eq!(first.previous_output, Some(folder("empty")));
        std::fs::remove_dir_all(root).unwrap();
    }

    fn at(name: &str) -> (PathBuf, Paths) {
        let root = std::env::temp_dir().join(format!("aod-config-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("data")).unwrap();
        (root.clone(), Paths { exe_dir: root.clone(), data: root.join("data"), engine: None })
    }

    fn built(game: &Path, state: serde_json::Value) {
        std::fs::create_dir_all(paths::game_bin_dir(game)).unwrap();
        std::fs::write(paths::game_exe(game), "a game").unwrap();
        std::fs::write(game.join("hwaoi-compiler.json"), state.to_string()).unwrap();
    }

    fn ready() -> serde_json::Value {
        serde_json::json!({ "status": "complete", "aod_prepare_version": prepare_version() })
    }

    /// The program's folder renamed, or on a drive with another letter: "Setup needed", with the game in it.
    #[test]
    fn a_portable_game_is_found_where_its_folder_is_now() {
        let (root, before) = at("portable");
        let program = |name: &str| Paths { exe_dir: root.join(name), data: root.join(name).join("data"), engine: None };
        let text = |p: &Path| Some(p.to_string_lossy().into_owned());
        let status = |paths: &Paths| { let cfg = Config::load(paths); (game_state(&cfg, paths).status, cfg.output(paths)) };
        let here = program("here");
        for (game, file) in [(here.default_game_dir(), None), (here.exe_dir.join("my game"), Some("my game"))] {
            let before = Config { output: text(&game), previous_output: text(&here.exe_dir.join("old")), ..Config::default() };
            before.save(&here).unwrap();
            let written: Config = serde_json::from_str(&std::fs::read_to_string(here.config_file()).unwrap()).unwrap();
            assert_eq!((written.output.as_deref(), written.previous_output.as_deref()), (file, Some("old")));
            built(&game, ready());
            assert_eq!(status(&here), ("complete", game.clone()));
            let there = program("there");
            std::fs::rename(&here.exe_dir, &there.exe_dir).unwrap();
            assert_eq!(status(&there), ("complete", there.exe_dir.join(game.strip_prefix(&here.exe_dir).unwrap())));
            assert_eq!(Config::load(&there).previous_output, text(&there.exe_dir.join("old")));
            std::fs::rename(&there.exe_dir, &here.exe_dir).unwrap();
        }
        // What 0.4.9 wrote: the default folder whole, from before the move.
        std::fs::write(here.config_file(), serde_json::json!({ "output": root.join("E").join("data").join("game") }).to_string()).unwrap();
        assert_eq!(status(&here), ("complete", here.default_game_dir()));
        // Not portable: a folder that is away (a drive that is not plugged in) stays the player's choice.
        let home = Paths { exe_dir: root.join("program"), data: here.data.clone(), engine: None };
        assert_eq!(status(&home), ("none", root.join("E").join("data").join("game")));
        let elsewhere = Config { output: text(&home.data.join("other")), ..Config::default() };
        elsewhere.save(&home).unwrap();
        assert!(std::fs::read_to_string(home.config_file()).unwrap().contains(&serde_json::json!(elsewhere.output).to_string()));
        drop(before);
        std::fs::remove_dir_all(root).unwrap();
    }

    /// The default folder is named nowhere, and its save is still the one to go back to.
    #[test]
    fn the_default_folders_save_is_remembered_too() {
        let (root, paths) = at("default");
        let account = paths::saves_dir(&paths.default_game_dir()).join("save").join("01ffeeddccbbaa998877665544332211");
        std::fs::create_dir_all(&account).unwrap();
        std::fs::write(account.join("DATA.BIN"), "progress").unwrap();
        Config { output: Some(paths.default_game_dir().to_string_lossy().into_owned()), ..Config::default() }.save(&paths).unwrap();
        let mut cfg = Config::load(&paths);
        assert_eq!(cfg.output, None);
        cfg.set_output(root.join("other").to_string_lossy().into_owned(), &paths);
        assert_eq!(cfg.previous_output.map(PathBuf::from), Some(paths.default_game_dir()));
        std::fs::remove_dir_all(root).unwrap();
    }

    /// An antivirus held launcher.json at the start: the next change wrote the defaults over it.
    #[cfg(windows)]
    #[test]
    fn a_file_held_at_the_start_keeps_what_it_has() {
        use std::os::windows::fs::OpenOptionsExt;
        let (root, paths) = at("held");
        Config { nup: Some("D:/game.nup".into()), output: Some("E:/Games/AoD".into()), ..Config::default() }.save(&paths).unwrap();
        let held = std::fs::OpenOptions::new().read(true).share_mode(0).open(paths.config_file()).unwrap();
        let cfg = Config::load(&paths);
        assert!(cfg.nup.is_none() && cfg.change(&paths, |next| next.ui.jobs = 2).is_err());
        drop(held);
        let now = cfg.change(&paths, |next| next.ui.jobs = 2).unwrap();
        assert_eq!((now.nup.as_deref(), now.output.as_deref(), now.ui.jobs), (Some("D:/game.nup"), Some("E:/Games/AoD"), 2));
        assert_eq!(Config::load(&paths).nup, now.nup);
        std::fs::remove_dir_all(root).unwrap();
    }

    /// The launcher's settings lost (zeros after a power cut): "Your game file has moved", with Play off, though the build
    /// knows the file and it is where it was.
    #[test]
    fn a_game_plays_from_the_file_it_was_built_from() {
        let (root, paths) = at("lost");
        let nup = root.join("game.nup");
        std::fs::write(&nup, "the copy").unwrap();
        let mut state = ready();
        state["nup"] = nup.to_string_lossy().into();
        built(&paths.default_game_dir(), state);
        std::fs::write(paths.config_file(), vec![0u8; 412]).unwrap();
        let of = |cfg: &Config| { let s = game_state(cfg, &paths); (s.status, s.nup_present, s.nup.map(PathBuf::from)) };
        assert_eq!(of(&Config::load(&paths)), ("complete", true, Some(nup)));
        let chosen = Config { nup: Some("D:/elsewhere.nup".into()), ..Config::default() };
        assert_eq!(of(&chosen), ("complete", false, Some("D:/elsewhere.nup".into())), "the player's own choice stays");
        std::fs::remove_dir_all(root).unwrap();
    }

    /// GitHub #201: launcher 0.4.9 with a game built before 0.4.0, whose battle buttons did nothing and said nothing.
    #[test]
    fn an_older_game_says_what_it_does_not_know_and_who_built_it() {
        let (root, mut paths) = at("older");
        let (game, engine) = (paths.default_game_dir(), root.join("engine"));
        let mut state = ready();
        state["source_revision"] = "1a2b3c4d5e6f".into();
        built(&game, state);
        std::fs::create_dir_all(&engine).unwrap();
        std::fs::create_dir_all(game.join("runtime")).unwrap();
        let bundle = |revision: &str| std::fs::write(engine.join("bundle.json"), serde_json::json!({ "source_revision": revision }).to_string()).unwrap();
        bundle("5e6f7a8b9c0d");
        paths.engine = Some(engine.clone());
        let now = include_str!("../../../../engine/source/runtime/cfg.c");
        let unknown = |source: &str| {
            std::fs::write(game.join("runtime/cfg.c"), source).unwrap();
            let state = game_state(&Config::default(), &paths);
            assert!(state.engine_changed);
            state.unknown_settings
        };
        assert_eq!(unknown(now), Vec::<&str>::new(), "the game knows every setting of the catalogue");
        assert_eq!(unknown(&now.replace("\"BATTLE_A\", ", "").replace("\"CHEAT_EXP\", ", "")), ["cheat_exp", "battle_a"]);
        assert_eq!(unknown("nothing to read"), Vec::<&str>::new());
        let who = || Built::of(&game, Some(&engine));
        assert!(who().older() && who().line().contains("a game built by an unknown version (engine 1a2b3c4d), not by its own engine (5e6f7a8b)"));
        assert_eq!(who().counted_as(), None, "no report says another version's");
        std::fs::write(crate::prepare::ready_marker(&game), r#"{"compiler_version": "0.3.9"}"#).unwrap();
        assert!(who().line().contains("built by 0.3.9 (engine 1a2b3c4d), not by"), "{}", who().line());
        assert_eq!(who().counted_as(), Some("0.3.9"));
        bundle("1a2b3c4d5e6f");
        assert!(!who().older() && who().line().ends_with("starts the game, built by 0.3.9 (engine 1a2b3c4d)"), "{}", who().line());
        assert!(game_state(&Config::default(), &paths).unknown_settings.is_empty());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn save_refuses_to_overwrite_an_unpreserved_bad_config() {
        let root = std::env::temp_dir().join(format!("aod-config-save-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let paths = Paths { exe_dir: root.clone(), data: root.clone(), engine: None };
        std::fs::write(paths.config_file(), b"{invalid").unwrap();
        assert!(Config::default().save(&paths).is_err());
        assert_eq!(std::fs::read(paths.config_file()).unwrap(), b"{invalid");
        std::fs::remove_dir_all(root).unwrap();
    }
}
