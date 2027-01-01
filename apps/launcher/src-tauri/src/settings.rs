//! Game settings backed by the shared catalogue (src/lib/settings/catalog.json): validation, and reads/writes of
//! `hwaoi.ini`. Before the game is built, changes go to a pending file in the launcher data folder and are merged into
//! `hwaoi.ini` once the build has written it.

use crate::config::Config;
use crate::ini::Ini;
use crate::paths::{self, Paths};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard, OnceLock};

/// One change of a settings file at a time in this process: each one reads the file, changes it and writes it back,
/// and the window runs its commands on several threads (a slider dragged sends one after another), so two at once
/// would each keep their own key and lose the other's.
fn file_lock() -> MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

const CATALOG: &str = include_str!("../../src/lib/settings/catalog.json");

#[derive(Clone, Debug, Deserialize)]
pub struct Choice {
    pub value: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Setting {
    pub key: String,
    pub section: String,
    pub kind: String,
    pub default: String,
    #[serde(default)]
    pub choices: Vec<Choice>,
    pub min: Option<f64>,
    pub max: Option<f64>,
    pub source: Option<String>,
}

#[derive(Deserialize)]
struct Catalog {
    settings: Vec<Setting>,
}

/// What the game takes for a key that is not set on a Steam Deck, or with Device profile set to Steam Deck, instead of
/// the catalogue's default (runtime/cfg.c `DECK`; the test `the_steam_decks_defaults_are_the_games` compares them). The
/// window shows these for such a row, and after "Restore defaults" (state.svelte.ts `defaultOf`).
pub const DECK: [(&str, &str); 5] = [
    ("fullscreen", "1"),
    ("window_size", "1280x800"),
    ("output_res", "1280x720"),
    ("render_scale", "game"),
    ("vk_present", "fifo"),
];

pub fn catalog() -> &'static [Setting] {
    static C: OnceLock<Vec<Setting>> = OnceLock::new();
    C.get_or_init(|| serde_json::from_str::<Catalog>(CATALOG).expect("catalog.json is valid").settings)
}

/// A value that stays one value in the file: no control character and nothing the file's own syntax uses.
fn plain_value(value: &str) -> bool {
    !value.chars().any(|c| c < '\u{20}' || c == '\u{7f}' || matches!(c, '=' | '#' | ';' | '[' | ']' | '"'))
}

pub fn validate(key: &str, value: &str) -> Result<&'static Setting, String> {
    let s = catalog().iter().find(|s| s.key == key).ok_or_else(|| format!("unknown setting {key}"))?;
    // an output's name is the maker's or the player's own text: any character may be in it, but the line must stay one and
    // the game takes quotation marks around a whole value off (runtime/cfg.c add)
    let output = s.source.as_deref() == Some("outputs") && !value.chars().any(|c| c < '\u{20}' || c == '\u{7f}')
        && !(value.len() > 1 && value.starts_with('"') && value.ends_with('"'));
    if !plain_value(value) && !output {
        return Err(format!("{value} is not a valid value for {key}"));
    }
    let ok = match s.kind.as_str() {
        "toggle" => value == "0" || value == "1",
        "choice" => s.choices.iter().any(|c| c.value == value),
        "slider" => plain_decimal(value)
            && value.parse::<f64>().is_ok_and(|v| {
                v.is_finite() && v >= s.min.unwrap_or(f64::MIN) && v <= s.max.unwrap_or(f64::MAX)
            }),
        "dynamic" => match s.source.as_deref() {
            // a card's name (system.rs labels); the game takes the best card when none has it
            Some("gpus") => value.len() < 272 && value.trim() == value,
            // an output's name (gamepad.rs output_names); the game takes the system's when none has it
            Some("outputs") => value.len() < 272 && value.trim() == value,
            Some("pads") => {
                // none leaves player 2 out; player 1 with none would get no input at all (runtime/input.c assign)
                matches!(value, "auto" | "keyboard")
                    || (value == "none" && s.key != "player1_device")
                    || value.strip_prefix("pad:").and_then(|r| r.split_once(':')).is_some_and(|(guid, index)| {
                        (1..=64).contains(&guid.len()) && guid.bytes().all(|b| b.is_ascii_hexdigit())
                            && (1..=3).contains(&index.len()) && index.bytes().all(|b| b.is_ascii_digit())
                    })
            }
            _ => false,
        },
        _ => false,
    };
    if ok { Ok(s) } else { Err(format!("{value} is not a valid value for {key}")) }
}

fn plain_decimal(value: &str) -> bool {
    let value = value.strip_prefix('-').unwrap_or(value);
    let mut parts = value.split('.');
    let whole = parts.next().unwrap_or("");
    !whole.is_empty() && whole.bytes().all(|b| b.is_ascii_digit())
        && parts.next().is_none_or(|fraction| !fraction.is_empty() && fraction.bytes().all(|b| b.is_ascii_digit()))
        && parts.next().is_none()
}

fn read_error(path: &Path, error: impl std::fmt::Display) -> String {
    format!("{} could not be read ({error}): nothing was changed", path.display())
}

pub(crate) fn load_ini(path: &Path) -> Result<Ini, String> {
    Ini::load(path).map_err(|e| read_error(path, e))
}

pub(crate) fn existing_ini(path: &Path) -> Result<Option<Ini>, String> {
    match std::fs::metadata(path) {
        Ok(_) => load_ini(path).map(Some),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(read_error(path, e)),
    }
}

/// The file settings are read from and written to now.
pub fn ini_path(cfg: &Config, paths: &Paths) -> PathBuf {
    let dir = paths::game_bin_dir(&cfg.output(paths));
    if dir.is_dir() { dir.join("hwaoi.ini") } else { paths.pending_ini() }
}

pub fn read(cfg: &Config, paths: &Paths) -> BTreeMap<String, String> {
    let mut v = Ini::load(&paths.pending_ini()).map(|i| i.values()).unwrap_or_default();
    v.extend(Ini::load(&ini_path(cfg, paths)).map(|i| i.values()).unwrap_or_default());
    for (key, old, new) in RETIRED {
        if let Some(value) = v.get_mut(*key).filter(|value| old.contains(&value.as_str())) {
            *value = (*new).to_string();
        }
    }
    if v.contains_key(OLD_GPU) {
        v.remove("gpu_name");
    }
    v
}

/// The graphics card's number, which versions up to 0.4.3 saved where `gpu_name` is now. The game reads it once more and
/// writes the name in its place (runtime/vk_device.c card_number_to_name); here it goes when the player chooses a card
/// or resets the row. So a number beside a name is the newer choice of the two: the in-game menu of a game built by
/// 0.4.3 or older saved it after the launcher saved the name.
pub const OLD_GPU: &str = "gpu_index";

pub fn write(cfg: &Config, paths: &Paths, key: &str, value: &str) -> Result<(), String> {
    let s = validate(key, value)?;
    let _file = file_lock();
    let path = ini_path(cfg, paths);
    let mut ini = load_ini(&path)?;
    ini.set(key, value, &s.section);
    if key == "gpu_name" {
        ini.remove(OLD_GPU);
    }
    ini.save(&path).map_err(|e| e.to_string())
}

/// The buttons the game's menu can give another key or pad button (runtime/input_map.c, src/lib/controls.ts `ACTIONS`).
/// Their lines, `bind_a` and player 2's `p2_bind_a`, have no row here, but "Restore defaults" on Controls takes them too.
const BUTTONS: [&str; 25] = [
    "a", "b", "x", "y", "lclick", "rclick", "l", "r", "zl", "zr", "plus", "minus", "left", "up", "right", "down",
    "lstick_left", "lstick_up", "lstick_right", "lstick_down", "rstick_left", "rstick_up", "rstick_right", "rstick_down", "menu",
];

fn is_binding(key: &str) -> bool {
    key.strip_prefix("p2_").unwrap_or(key).strip_prefix("bind_").is_some_and(|button| BUTTONS.contains(&button))
}

pub fn reset(cfg: &Config, paths: &Paths, keys: &[String]) -> Result<(), String> {
    let _file = file_lock();
    let mut files = Vec::new();
    for path in [ini_path(cfg, paths), paths.pending_ini()] {
        if files.iter().any(|(p, _): &(PathBuf, Ini)| p == &path) {
            continue;
        }
        let Some(mut ini) = existing_ini(&path)? else { continue };
        for k in keys {
            if catalog().iter().any(|s| &s.key == k) || is_binding(k) {
                ini.remove(k);
                if k == "gpu_name" {
                    ini.remove(OLD_GPU);
                }
            }
        }
        files.push((path, ini));
    }
    for (path, ini) in files {
        ini.save(&path).map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// Values earlier versions offered and this one no longer does, with the value that replaces them.
/// `temporal = dlaa` (0.1.2) is NVIDIA DLSS at its default quality, DLAA: the same picture under the newer name.
const RETIRED: &[(&str, &[&str], &str)] = &[
    ("temporal", &["dlaa"], "dlss"),
    // The runtime's other two names for Chinese (it reads zh-CN as zh-Hans and zh-TW as zh-Hant, ov_system.c): a
    // settings file written by hand or by another tool may carry them, and the catalogue has one name for each.
    ("lang", &["zh-CN"], "zh-Hans"),
    ("lang", &["zh-TW"], "zh-Hant"),
    // Player 1 with no device (the row offered None up to 0.4.2): the game then gave player 1 no input at all
    ("player1_device", &["none"], "auto"),
];

/// Before the game starts: rewrite retired values (from an older launcher or RecompLauncher) to their replacement.
pub fn retire_values(path: &Path) -> Result<(), String> {
    let _file = file_lock();
    let Some(mut ini) = existing_ini(path)? else { return Ok(()) };
    let values = ini.values();
    let mut changed = false;
    for (key, old, new) in RETIRED {
        if values.get(*key).is_some_and(|v| old.contains(&v.as_str())) {
            let s = validate(key, new)?;
            ini.set(key, new, &s.section);
            changed = true;
        }
    }
    if values.contains_key("gpu_name") && values.contains_key(OLD_GPU) {
        ini.remove("gpu_name");   // the older choice (OLD_GPU); that game would start only on a card that fits both
        changed = true;
    }
    if changed { ini.save(path).map_err(|e| e.to_string()) } else { Ok(()) }
}

/// Carries the values of `from` into `to` (the newer choice wins): a setting of the catalogue when its value is one
/// the launcher would take, and any other key as it is, because the runtime reads keys the launcher has no row for
/// (a line the player wrote by hand, like `lod_guard = 1`). Comments are not carried.
pub(crate) fn carry(from: &Ini, to: &mut Ini) {
    if from.values().keys().any(|k| k == "gpu_name" || k == OLD_GPU) {
        to.remove("gpu_name");   // one choice of a card replaces the other, whichever of the two keys it has
        to.remove(OLD_GPU);
    }
    for (k, v) in from.values() {
        match catalog().iter().find(|s| s.key == k) {
            Some(s) if validate(&k, &v).is_ok() => to.set(&k, &v, &s.section),
            Some(_) => {}
            None if plain_value(&v) => to.set(&k, &v, ""),
            None => {}
        }
    }
}

/// The settings file of a game that has none, as the engine writes it (compiler/backend.py, its last stage).
const FIRST_INI: &str = "[settings]\nrender_scale=100\nfps_limit=60\n";

/// A build has begun in its folder: the game's hwaoi.ini is made now, with the settings chosen before there was one. From
/// here on every change goes into that file, from this window and from RecompLauncher, and the build leaves it alone. The
/// settings chosen before used to go in at the end, over what the player had changed while the game was built. A file
/// that is there already was written since the build began: its values are the newer ones.
pub fn begin_build(cfg: &Config, paths: &Paths) -> Result<(), String> {
    let _file = file_lock();
    let (pending, target) = (paths.pending_ini(), paths::game_ini(&cfg.output(paths)));
    let (chosen, since) = (existing_ini(&pending)?, existing_ini(&target)?);
    if chosen.is_none() && since.is_some() {
        return Ok(());
    }
    let mut ini = Ini::parse(FIRST_INI);
    for newer in [&chosen, &since].into_iter().flatten() {
        carry(newer, &mut ini);
    }
    ini.save(&target).map_err(|e| e.to_string())?;
    if chosen.is_some() { std::fs::remove_file(pending).map_err(|e| e.to_string()) } else { Ok(()) }
}

/// The player chose another game folder. The settings of a build that never finished in the one before wait again, as
/// they did before it began, for the new folder; not where a game has settings of its own.
pub fn follow(before: &Path, now: &Path, paths: &Paths) -> Result<(), String> {
    let _file = file_lock();
    if before == now || paths::game_exe(before).is_file() || paths::game_ini(now).is_file() {
        return Ok(());
    }
    let Some(unfinished) = existing_ini(&paths::game_ini(before))? else { return Ok(()) };
    let mut pending = load_ini(&paths.pending_ini())?;
    carry(&unfinished, &mut pending);
    pending.save(&paths.pending_ini()).map_err(|e| e.to_string())
}

/// Settings chosen while no game was built in this folder go into its hwaoi.ini, when there is a game.
pub fn merge_pending(cfg: &Config, paths: &Paths) -> Result<(), String> {
    let _file = file_lock();
    let pending = paths.pending_ini();
    let Some(pending_ini) = existing_ini(&pending)? else { return Ok(()) };
    let target = paths::game_ini(&cfg.output(paths));
    if !target.parent().is_some_and(|p| p.is_dir()) {
        return Ok(());
    }
    let mut ini = load_ini(&target)?;
    carry(&pending_ini, &mut ini);
    ini.save(&target).map_err(|e| e.to_string())?;
    std::fs::remove_file(pending).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn setup(name: &str) -> (PathBuf, Config, Paths) {
        let root = std::env::temp_dir().join(format!(
            "aod-settings-{name}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()
        ));
        let output = root.join("game");
        std::fs::create_dir_all(paths::game_bin_dir(&output)).unwrap();
        let cfg = Config { output: Some(output.to_string_lossy().into_owned()), ..Config::default() };
        let paths = Paths { exe_dir: root.clone(), data: root.join("data"), engine: None };
        (root, cfg, paths)
    }

    #[test]
    fn rejects_invalid_values() {
        assert!(validate("player1_device", "pad:00ff\nfps_limit = 120:1").is_err());
        assert!(validate("volume", "1e2").is_err());
        assert!(validate("player1_device", "pad:030000005e0400008e02000000007200:1").is_ok());
        for value in ["pad::1", "pad:00ff:", "pad:00gg:1", "pad:00ff:1234", "pad:00ff:1:2"] {
            assert!(validate("player1_device", value).is_err(), "{value}");
        }
        for value in [".5", "1.", "+1", "NaN", "inf", "1e2", "1\n2"] {
            assert!(validate("volume", value).is_err(), "{value}");
        }
        for value in ["", "NVIDIA GeForce RTX 3050 Ti Laptop GPU", "AMD Radeon RX 6800 XT (RADV NAVI21)", "Intel(R) Graphics (2)"] {
            assert!(validate("gpu_name", value).is_ok(), "{value}");
        }
        for value in ["a\nfov = 140", " a", "a=b", &"a".repeat(272)] {
            assert!(validate("gpu_name", value).is_err(), "{value}");
        }
        assert!(validate("gpu_index", "1").is_err());
        for value in ["", "Speakers (Realtek(R) Audio)", "Anna's [blue] earphones; 2 = L+R", "Głośniki \"HD\" #1", "耳机 (2)"] {
            assert!(validate("audio_device", value).is_ok(), "{value}");
        }
        for value in ["a\nvolume = 300", " a", "\"a\"", "a\u{7f}", &"a".repeat(272)] {
            assert!(validate("audio_device", value).is_err(), "{value}");
        }
    }

    #[test]
    fn a_graphics_cards_old_number_goes_with_a_new_choice() {
        let (root, cfg, paths) = setup("gpu");
        let path = ini_path(&cfg, &paths);
        let old = "[display]\ngpu_index = 1\nfov = 100\n";
        let text = || std::fs::read_to_string(&path).unwrap();
        // The game turns the number into a name: until then a start leaves it alone.
        std::fs::write(&path, old).unwrap();
        retire_values(&path).unwrap();
        assert_eq!(text(), old);
        assert_eq!(read(&cfg, &paths).get("gpu_index").map(String::as_str), Some("1"));
        write(&cfg, &paths, "gpu_name", "Intel(R) Graphics").unwrap();
        assert_eq!(text(), "[display]\nfov = 100\ngpu_name = Intel(R) Graphics\n");
        std::fs::write(&path, old).unwrap();
        write(&cfg, &paths, "gpu_name", "").unwrap();   // Automatic
        assert!(!read(&cfg, &paths).contains_key("gpu_name") && !text().contains("gpu_index"));
        std::fs::write(&path, old).unwrap();
        reset(&cfg, &paths, &["gpu_name".to_string()]).unwrap();
        assert_eq!(text(), "[display]\nfov = 100\n");
        std::fs::write(&path, format!("{old}gpu_name = Intel(R) Graphics\n")).unwrap();
        assert!(!read(&cfg, &paths).contains_key("gpu_name"), "the number is the newer choice");
        retire_values(&path).unwrap();
        assert_eq!(text(), old);
        let mut to = load_ini(&path).unwrap();
        std::fs::create_dir_all(&paths.data).unwrap();
        std::fs::write(paths.pending_ini(), "gpu_name = Intel(R) Graphics\n").unwrap();
        carry(&load_ini(&paths.pending_ini()).unwrap(), &mut to);
        assert_eq!(to.values().get("gpu_name").map(String::as_str), Some("Intel(R) Graphics"));
        assert!(!to.values().contains_key("gpu_index"));
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn write_rejects_non_utf8_without_modifying_it() {
        let (root, cfg, paths) = setup("invalid");
        let path = ini_path(&cfg, &paths);
        let bytes = b"[audio]\nvolume=150\n# \xff\n";
        std::fs::write(&path, bytes).unwrap();
        let err = write(&cfg, &paths, "volume", "100").unwrap_err();
        assert!(err.contains("is not UTF-8 text") && err.contains("nothing was changed"));
        assert_eq!(std::fs::read(&path).unwrap(), bytes);
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn write_creates_a_missing_ini() {
        let (root, cfg, paths) = setup("missing");
        let path = ini_path(&cfg, &paths);
        write(&cfg, &paths, "volume", "100").unwrap();
        assert_eq!(Ini::load(&path).unwrap().values().get("volume").map(String::as_str), Some("100"));
        let _ = std::fs::remove_dir_all(root);
    }

    /// "Restore defaults" on Controls said so and left the remapped buttons as they were.
    #[test]
    fn a_reset_takes_the_remapped_buttons_too() {
        let (root, cfg, paths) = setup("bindings");
        let path = ini_path(&cfg, &paths);
        std::fs::write(&path, "volume = 50\nbind_a = key:f\nP2_BIND_LSTICK_UP = key:i\nbind_skip = 0\n").unwrap();
        let keys = ["bind_a", "p2_bind_lstick_up", "bind_skip"].map(str::to_string);
        reset(&cfg, &paths, &keys).unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "volume = 50\nbind_skip = 0\n", "the last one is no button");
        let quoted = |text: &str| text.split('\'').skip(1).step_by(2).map(str::to_ascii_lowercase).collect::<Vec<_>>();
        let page = include_str!("../../src/lib/controls.ts").split_once("export const ACTIONS = [").unwrap().1;
        assert_eq!(quoted(page.split_once("] as const;").unwrap().0), BUTTONS);
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn reset_reads_all_files_before_writing() {
        let (root, cfg, paths) = setup("reset");
        let path = ini_path(&cfg, &paths);
        std::fs::create_dir_all(&paths.data).unwrap();
        std::fs::write(&path, "volume=150\n").unwrap();
        std::fs::write(paths.pending_ini(), b"\xff").unwrap();
        assert!(reset(&cfg, &paths, &["volume".to_string()]).is_err());
        assert_eq!(std::fs::read_to_string(path).unwrap(), "volume=150\n");
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn frame_rates_above_60_are_kept() {
        let (root, cfg, paths) = setup("rates");
        let path = ini_path(&cfg, &paths);
        retire_values(&path).unwrap();
        assert!(!path.exists());
        std::fs::write(&path, "[frame rate]\nTOTK_FPS_LIMIT = 120\n[audio]\nvolume=150\n").unwrap();
        assert_eq!(read(&cfg, &paths).get("fps_limit").map(String::as_str), Some("120"));
        retire_values(&path).unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "[frame rate]\nTOTK_FPS_LIMIT = 120\n[audio]\nvolume=150\n");
        for (rate, taken) in [("30", true), ("60", true), ("90", true), ("120", true), ("45", false), ("144", false)] {
            assert_eq!(validate("fps_limit", rate).is_ok(), taken);
        }
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn dlaa_of_0_1_2_becomes_dlss() {
        let (root, cfg, paths) = setup("dlaa");
        let path = ini_path(&cfg, &paths);
        std::fs::write(&path, "[display]\ntemporal = dlaa\n").unwrap();
        assert_eq!(read(&cfg, &paths).get("temporal").map(String::as_str), Some("dlss"));
        retire_values(&path).unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "[display]\ntemporal = dlss\n");
        assert!(validate("temporal", "dlaa").is_err() && validate("dlss_quality", "native").is_ok());
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn the_button_layout_is_no_setting_and_an_old_line_does_no_harm() {
        // 0.2.0: the game keeps every button where a Switch controller has it whatever pad_layout says
        // (runtime/input_map.c input_pad_layout_pick), so the launcher offers no such setting and leaves a line an
        // older version wrote as it is.
        let (root, cfg, paths) = setup("layout");
        let path = ini_path(&cfg, &paths);
        std::fs::write(&path, "[input]\npad_layout = xbox\n").unwrap();
        retire_values(&path).unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "[input]\npad_layout = xbox\n");
        assert!(validate("pad_layout", "auto").is_err() && validate("pad_layout", "xbox").is_err());
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn the_runtimes_other_names_for_chinese_become_the_catalogues() {
        let (root, cfg, paths) = setup("zh");
        let path = ini_path(&cfg, &paths);
        std::fs::write(&path, "[language]\nlang = zh-CN\n").unwrap();
        assert_eq!(read(&cfg, &paths).get("lang").map(String::as_str), Some("zh-Hans"));
        retire_values(&path).unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "[language]\nlang = zh-Hans\n");
        std::fs::write(&path, "lang = zh-TW\n").unwrap();
        assert_eq!(read(&cfg, &paths).get("lang").map(String::as_str), Some("zh-Hant"));
        assert!(validate("lang", "zh-CN").is_err() && validate("lang", "zh-Hant").is_ok());
        let _ = std::fs::remove_dir_all(root);
    }

    /// FSR and 1440p chosen before the first build, DLSS and 4K while the game compiled: the file said FSR and 1440p when
    /// it was done (the tenth audit).
    #[test]
    fn a_setting_changed_while_the_first_build_runs_stays() {
        let (root, cfg, paths) = setup("during");
        std::fs::remove_dir_all(cfg.output(&paths)).unwrap();
        for (key, value) in [("temporal", "fsr"), ("output_res", "2560x1440"), ("volume", "50")] {
            write(&cfg, &paths, key, value).unwrap();
        }
        assert!(paths.pending_ini().is_file());
        begin_build(&cfg, &paths).unwrap();
        assert!(!paths.pending_ini().exists());
        for (key, value) in [("temporal", "dlss"), ("output_res", "3840x2160")] {
            write(&cfg, &paths, key, value).unwrap();
        }
        begin_build(&cfg, &paths).unwrap();   // a build that is stopped and started again
        merge_pending(&cfg, &paths).unwrap();
        let file = load_ini(&paths::game_ini(&cfg.output(&paths))).unwrap().values();
        let of = |key: &str| file.get(key).map(String::as_str);
        assert_eq!([of("temporal"), of("output_res"), of("volume")], [Some("dlss"), Some("3840x2160"), Some("50")]);
        assert_eq!([of("render_scale"), of("fps_limit")], [Some("100"), Some("60")], "the engine's own lines are there");
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn the_settings_of_a_stopped_first_build_go_along_to_another_folder() {
        let (root, first, paths) = setup("follow");
        std::fs::remove_dir_all(first.output(&paths)).unwrap();
        write(&first, &paths, "volume", "50").unwrap();
        begin_build(&first, &paths).unwrap();
        write(&first, &paths, "temporal", "dlss").unwrap();   // ... and the build is stopped, the folder changed
        let other = root.join("other");
        let second = Config { output: Some(other.to_string_lossy().into_owned()), ..Config::default() };
        follow(&first.output(&paths), &other, &paths).unwrap();
        begin_build(&second, &paths).unwrap();
        let of = |cfg: &Config, key: &str| read(cfg, &paths).get(key).cloned();
        assert_eq!([of(&second, "volume"), of(&second, "temporal")], [Some("50".into()), Some("dlss".into())]);
        // A game that is built keeps its settings to itself, and so does the folder that has some.
        std::fs::write(paths::game_exe(&other), "a game").unwrap();
        follow(&other, &root.join("third"), &paths).unwrap();
        follow(&first.output(&paths), &other, &paths).unwrap();
        assert!(!paths.pending_ini().exists());
        let _ = std::fs::remove_dir_all(root);
    }

    /// RecompLauncher writes the file itself, also between the start of the setup and the folder's first stage.
    #[test]
    fn a_file_written_since_the_build_began_is_the_newer_choice() {
        let (root, cfg, paths) = setup("since");
        std::fs::create_dir_all(&paths.data).unwrap();
        std::fs::write(paths.pending_ini(), "fps_limit=30\ntemporal=fsr\n").unwrap();
        std::fs::write(ini_path(&cfg, &paths), "fps_limit=120\n").unwrap();
        begin_build(&cfg, &paths).unwrap();
        let file = read(&cfg, &paths);
        assert_eq!(file.get("fps_limit").map(String::as_str), Some("120"));
        assert_eq!(file.get("temporal").map(String::as_str), Some("fsr"));
        let _ = std::fs::remove_dir_all(root);
    }

    /// Full screen, 720p and V-Sync on a Steam Deck, where the launcher showed a window, Automatic and Fast.
    #[test]
    fn the_steam_decks_defaults_are_the_games() {
        let game = include_str!("../../../../engine/source/runtime/cfg.c");
        let rows = game.split_once("DECK[] = {\n#if RT_TARGET_HWAOI\n").expect("cfg.c has the Deck's rows").1.split_once("#else").unwrap().0;
        let wanted: Vec<(String, String)> = rows.split("{\"").skip(1).map(|row| {
            let mut texts = row.split('"');
            (texts.next().unwrap().to_lowercase(), texts.nth(1).unwrap().to_string())
        }).collect();
        let ours: Vec<(String, String)> = DECK.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
        assert_eq!(ours, wanted);
        for (key, value) in DECK {
            let s = catalog().iter().find(|s| s.key == key).unwrap_or_else(|| panic!("{key} is a setting"));
            assert_ne!(s.default, value, "{key}: the profile changes nothing");
        }
    }

    #[test]
    fn the_first_settings_file_is_the_engines() {
        let engine = include_str!("../../../../engine/source/compiler/backend.py");
        assert!(engine.contains(r#"write_text("[settings]\n" + asked + "render_scale=100\nfps_limit=60\n""#));
        assert_eq!(FIRST_INI, "[settings]\nrender_scale=100\nfps_limit=60\n");
    }

    #[test]
    fn merge_rejects_unreadable_pending_or_target() {
        let (root, cfg, paths) = setup("merge");
        let target = ini_path(&cfg, &paths);
        std::fs::create_dir_all(&paths.data).unwrap();
        std::fs::write(&target, "volume=150\n").unwrap();
        std::fs::write(paths.pending_ini(), b"\xff").unwrap();
        assert!(merge_pending(&cfg, &paths).is_err());
        assert_eq!(std::fs::read_to_string(&target).unwrap(), "volume=150\n");
        std::fs::write(paths.pending_ini(), "volume=100\n").unwrap();
        std::fs::write(&target, b"\xff").unwrap();
        assert!(merge_pending(&cfg, &paths).is_err());
        assert_eq!(std::fs::read(&target).unwrap(), b"\xff");
        assert!(paths.pending_ini().exists());
        let _ = std::fs::remove_dir_all(root);
    }
}
