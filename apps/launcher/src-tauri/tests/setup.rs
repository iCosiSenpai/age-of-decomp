//! A whole setup (`prepare::run`) with a program in the engine's place that says and writes what compiler/backend.py does.
//! That program is this one: a copy of it stands where the bundle's Python would be, and is known by its arguments.
//! No test harness, which would not take those (`harness = false` in Cargo.toml).

use aod_launcher_lib::{config::Config, ini::Ini, paths::{self, Paths}, prepare, settings};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, Instant};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|a| a == "-E") {
        std::process::exit(engine(&args));
    }
    for (name, test) in [
        ("a_setting_changed_during_the_setup_stays", a_setting_changed_during_the_setup_stays as fn(&Folder)),
        ("a_setup_the_engine_refuses_leaves_the_finished_game_ready", a_setup_the_engine_refuses_leaves_the_finished_game_ready),
    ] {
        let root = std::env::temp_dir().join(format!("aod-setup-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        test(&Folder::new(&root));
        std::fs::remove_dir_all(root).unwrap();
        println!("test {name} ... ok");
    }
}

fn wait_for(file: &Path) {
    let until = Instant::now() + Duration::from_secs(20);
    while !file.is_file() {
        assert!(Instant::now() < until, "{} never came", file.display());
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// The engine's stages, as far as the settings file and the folder's state go.
fn engine(args: &[String]) -> i32 {
    let value = |name: &str| args[args.iter().position(|a| a == name).unwrap() + 1].clone();
    let output = PathBuf::from(value("--output"));
    let state = |status: &str| {
        let state = serde_json::json!({ "status": status, "aod_prepare_version": 1000 });
        std::fs::write(output.join("hwaoi-compiler.json"), state.to_string()).unwrap();
    };
    let ini = paths::game_ini(&output);
    println!("[1/6] Checking compiler files and game identity...");
    if output.join("refuse").is_file() {
        eprintln!("ERROR: Close the compiled game before updating this output folder");
        return 1;
    }
    assert!(!output.exists() || std::fs::read_dir(&output).unwrap().next().is_none(), "the engine builds into an empty folder");
    std::fs::create_dir_all(&output).unwrap();
    state("incomplete");
    println!("[2/6] Extracting and hashing executable modules...");
    std::fs::create_dir_all(ini.parent().unwrap()).unwrap();
    println!("[5/6] Compiling and linking the native game");
    wait_for(&output.join("changed"));
    println!("[6/6] Installing the shader translator and launch settings, preparing shaders...");
    let size = value("--resolution");
    if !ini.is_file() {
        let asked = if size == "auto" { String::new() } else { format!("output_res={size}\n") };
        std::fs::write(&ini, format!("[settings]\n{asked}render_scale=100\nfps_limit=60\n")).unwrap();
    } else if size != "auto" {
        let mut file = Ini::load(&ini).unwrap();
        file.set("output_res", &size, "display");
        file.save(&ini).unwrap();
    }
    std::fs::write(paths::game_exe(&output), "a game").unwrap();
    state("complete");
    println!("BUILD COMPLETE.");
    0
}

struct Folder {
    paths: Paths,
    cfg: Config,
    output: PathBuf,
}

impl Folder {
    fn new(root: &Path) -> Folder {
        let engine = root.join("engine");
        let python = engine.join(if cfg!(windows) { "python/python.exe" } else { "python/bin/python3" });
        std::fs::create_dir_all(python.parent().unwrap()).unwrap();
        std::fs::copy(std::env::current_exe().unwrap(), python).unwrap();
        let (nup, output) = (root.join("game.nup"), root.join("game"));
        std::fs::write(&nup, "no real copy: the setup leaves its checks to the engine").unwrap();
        let text = |p: &Path| Some(p.to_string_lossy().into_owned());
        Folder {
            paths: Paths { exe_dir: root.into(), data: root.join("data"), engine: Some(engine) },
            cfg: Config { nup: text(&nup), output: text(&output), ..Config::default() },
            output,
        }
    }

    fn set(&self, key: &str, value: &str) {
        settings::write(&self.cfg, &self.paths, key, value).unwrap();
    }

    /// The setup the window's Build button starts; `at` gets each line of the engine.
    fn setup(&self, mut at: impl FnMut(&str) + Send) -> Result<(), String> {
        let job = prepare::Job::from_config(&self.cfg, &self.paths).unwrap();
        prepare::run(&self.paths, &job, Arc::new(prepare::Control::default()), |e| at(e.line.as_deref().unwrap_or("")))
    }
}

fn a_setting_changed_during_the_setup_stays(folder: &Folder) {
    folder.set("temporal", "fsr");
    folder.set("output_res", "2560x1440");
    folder.set("volume", "50");
    folder.setup(|line| {
        if line.starts_with("[5/6]") {
            folder.set("temporal", "dlss");
            folder.set("output_res", "3840x2160");
            std::fs::write(folder.output.join("changed"), "").unwrap();
        }
    }).unwrap();
    let file = Ini::load(&paths::game_ini(&folder.output)).unwrap().values();
    for (key, value) in [("temporal", "dlss"), ("output_res", "3840x2160"), ("volume", "50"), ("render_scale", "100")] {
        assert_eq!(file.get(key).map(String::as_str), Some(value), "{key}");
    }
    assert!(!folder.paths.pending_ini().exists());
    assert!(ready(folder));
}

fn ready(folder: &Folder) -> bool {
    std::fs::read_dir(&folder.output).unwrap().flatten().any(|e| e.file_name().to_string_lossy().starts_with("aod-ready-v"))
}

/// RecompLauncher sets a game up again when the marker is gone, and the engine refuses while the game runs.
fn a_setup_the_engine_refuses_leaves_the_finished_game_ready(folder: &Folder) {
    folder.setup(|line| if line.starts_with("[5/6]") { std::fs::write(folder.output.join("changed"), "").unwrap() }).unwrap();
    std::fs::write(folder.output.join("refuse"), "").unwrap();
    assert!(folder.setup(|_| {}).unwrap_err().starts_with("Close the compiled game"));
    assert!(ready(folder), "the build is as it was");
    std::fs::write(folder.output.join("hwaoi-compiler.json"), r#"{"status": "incomplete"}"#).unwrap();
    assert!(folder.setup(|_| {}).is_err());
    assert!(!ready(folder), "a build that was begun is not ready");
}
