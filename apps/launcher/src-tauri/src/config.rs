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

impl Config {
    /// The game folder becomes `output`. The one it replaces is remembered when it has a save, or when none is
    /// remembered yet: a folder that never held a game would otherwise take the place of the one with the player's save,
    /// and the game would start from its beginning.
    pub fn set_output(&mut self, output: String) {
        if let Some(old) = self.output.take().filter(|old| !old.is_empty() && *old != output)
            && (self.previous_output.as_deref().is_none_or(str::is_empty)
                || crate::saves::has_save(&paths::saves_dir(Path::new(&old))))
        {
            self.previous_output = Some(old);
        }
        self.output = Some(output);
    }

    pub fn load(paths: &Paths) -> Config {
        let file = paths.config_file();
        // A file another program holds for a moment (an antivirus scan, a backup) is read again, and one that cannot be
        // read is never set aside as bad: only one whose contents are not a configuration is (the ninth audit).
        let mut read = std::fs::read_to_string(&file);
        for _ in 0..4 {
            match &read {
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => {
                    std::thread::sleep(std::time::Duration::from_millis(150));
                    read = std::fs::read_to_string(&file);
                }
                _ => break,
            }
        }
        let error = match read {
            Ok(text) => match serde_json::from_str(&text) {
                Ok(config) => return config,
                Err(e) => e.to_string(),
            },
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Config::default(),
            Err(e) => {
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

    pub fn save(&self, paths: &Paths) -> Result<(), String> {
        std::fs::create_dir_all(&paths.data).map_err(|e| e.to_string())?;
        let file = paths.config_file();
        // A failed backup in load must never turn a later settings change into data loss.
        match std::fs::read_to_string(&file) {
            Ok(text) if serde_json::from_str::<Config>(&text).is_err() => {
                return Err(format!("{} is invalid; preserve or repair it before saving", file.display()));
            }
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(e.to_string()),
            _ => {}
        }
        // A name of this process's own: the window and aod-cli can save at the same moment.
        let tmp = file.with_extension(format!("json.{}.part", std::process::id()));
        std::fs::write(&tmp, serde_json::to_string_pretty(self).unwrap()).map_err(|e| e.to_string())?;
        std::fs::rename(&tmp, &file).map_err(|e| {
            let _ = std::fs::remove_file(&tmp);
            e.to_string()
        })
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
    pub built_at: Option<String>,
    pub nup_present: bool,
    /// The engine this launcher carries is not the one the game was built with: a rebuild brings its changes, and
    /// the build the player has still plays (a rebuild that is needed is `status` "stale").
    pub engine_changed: bool,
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
    let built_at = std::fs::metadata(&exe)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_secs().to_string());
    let bundle = paths.engine.as_deref().and_then(bundle_revision);
    GameState {
        engine_changed: status == "complete" && st.as_ref().is_some_and(|s| engine_changed(s, bundle.as_deref())),
        nup_present: cfg.nup.as_ref().is_some_and(|n| Path::new(n).is_file()),
        nup: cfg.nup.clone(),
        update_nup: cfg.update_nup.clone(),
        dlc_nup: cfg.dlc_nup.clone(),
        output: output.to_string_lossy().into_owned(),
        status,
        built_at,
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
        let mut cfg = Config { output: Some(folder("played")), ..Config::default() };
        cfg.set_output(folder("empty"));
        assert_eq!(cfg.previous_output, Some(folder("played")));
        cfg.set_output(folder("third"));
        assert_eq!((cfg.output.clone(), cfg.previous_output.clone()), (Some(folder("third")), Some(folder("played"))));
        assert_eq!(crate::saves::earlier_profiles(&cfg, &root.join("third"))[0], paths::saves_dir(&root.join("played")));
        save("third");
        cfg.set_output(folder("fourth"));
        assert_eq!(cfg.previous_output, Some(folder("third")), "the newest folder with a save");
        // The first folder is remembered with or without one: nothing better is known.
        let mut first = Config { output: Some(folder("empty")), ..Config::default() };
        first.set_output(folder("third"));
        assert_eq!(first.previous_output, Some(folder("empty")));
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
