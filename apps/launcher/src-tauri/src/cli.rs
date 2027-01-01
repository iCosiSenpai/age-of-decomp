//! The command line: `AgeOfDecomp cli …` and `aod-cli …` run this (no window). RecompLauncher's setup step is
//! `AgeOfDecomp cli prepare …`, the program players start (its guide: "Ship one program"); aod-cli.exe stays for a
//! console and for the launcher's own updates (`--apply-update`).
//!
//!   cli verify  --game <file.nup> [--update <file.nup>]
//!   cli prepare --game <file.nup> --out <dir> [--update <nup>] [--dlc <nup>] [--jobs N] [--resolution auto|WxH]
//!               [--fetch-frame-gen --accept-nvidia-license]
//!   cli play    [--out <dir>] [--game <nup>] [--dlss <nvngx_dlss.dll>]
//!   cli info
//!
//! `prepare` prints `progress <0..1> <text>` lines on stdout (RecompLauncher protocol) and the engine's own output on
//! stderr; exit 0 = built. Exit codes: 2 bad arguments, 3 wrong game or DLC file, 4 build failed, 5 cancelled. A wrong
//! file is also named on stdout as `wrong-input nup|dlc <reason>` (RecompLauncher's Easy Setup sends that row back).
//! `--fetch-frame-gen` (RecompLauncher's setup option "NVIDIA frame generation") also downloads NVIDIA's
//! `nvngx_dlssg.dll` from NVIDIA's DLSS repository into `<data>/ngx`, and only together with
//! `--accept-nvidia-license`: ticking the option is the player accepting NVIDIA's licence. A download that fails does
//! not stop the setup: the game then plays without frame generation and its log says why.
//!
//! On Windows the launcher is a program without a console: its output reaches the pipes of whoever started it
//! (RecompLauncher reads them), not a console window; aod-cli.exe is the one to run in a console.

use crate::{config::Config, dlss, paths::Paths, prepare, settings};
use std::io::Write;
use std::path::PathBuf;
use std::sync::Arc;

fn arg(args: &[String], name: &str) -> Option<String> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).cloned()
        .or_else(|| args.iter().find_map(|a| a.strip_prefix(&format!("{name}=")).map(str::to_string)))
}

fn parse_jobs(args: &[String]) -> Result<u32, String> {
    let value = arg(args, "--jobs");
    if value.is_none() && !args.iter().any(|a| a == "--jobs") {
        return Ok(0);
    }
    value.and_then(|s| s.parse::<u32>().ok()).filter(|n| *n <= 8)
        .ok_or_else(|| "--jobs must be an integer from 0 to 8".into())
}

fn usage() -> i32 {
    eprintln!("usage: aod-cli|AgeOfDecomp cli verify --game <nup> [--update <nup>] | prepare --game <nup> --out <dir> [--update <nup>] [--dlc <nup>] [--jobs N] [--resolution auto|WxH] [--fetch-frame-gen --accept-nvidia-license] | play [--out <dir>] [--game <nup>] [--dlss <nvngx_dlss.dll>] | info");
    2
}

fn verify(game: &str, update: Option<&str>) -> Result<aod_nup::profile::Report, String> {
    let nup = aod_nup::Nup::open(game).map_err(|e| e.to_string())?;
    let upd = update.map(aod_nup::Nup::open).transpose().map_err(|e| e.to_string())?;
    aod_nup::profile::check(&nup, upd.as_ref(), &aod_nup::profile::GameProfile::hwaoi()).map_err(|e| e.to_string())
}

/// RecompLauncher's Easy Setup sends a file the player picked back to them, marked wrong with the reason, when the
/// setup step prints `wrong-input <id> <reason>` and then fails (its docs/SETUP-INPUTS.md, "Saying which file is
/// wrong"; `<id>` is the manifest input's). Printed before the lines that say why, so that the reason stays the last
/// line launchers without it show.
fn say_wrong_input(id: &str, reason: &str) {
    println!("wrong-input {id} {reason}");
    let _ = std::io::stdout().flush();
}

/// The reason Easy Setup shows on the copy's row, from the first check the player's NUP failed.
fn nup_problem(report: &aod_nup::profile::Report) -> &str {
    let first = report.steps.iter().find(|s| !s.ok);
    match first.map(|s| s.id) {
        Some("end") => first.map_or("", |s| s.detail.as_str()),   // what is wrong with the copy, and to copy it again
        Some("title") => "This .nup holds another game, not Hyrule Warriors: Age of Imprisonment.",
        Some("version") => "This .nup does not have update 1.0.3 (NCM 196608), which Age of Decomp needs.",
        Some("base") => "This .nup has no base game.",
        Some("exefs") => "The game code in this .nup is not that of update 1.0.3.",
        Some("romfs") => "The game files in this .nup are incomplete or not those of update 1.0.3.",
        _ => "This is not the supported build: the base game and update 1.0.3 (NCM 196608) are needed.",
    }
}

/// Why the file picked as DLC cannot be used, before the build starts (the engine's own `inspect_dlc_nup` checks
/// the same again): the game's own .nup, a file that is no .nup, or a .nup without the game's add-ons.
fn dlc_problem(dlc: &str, game: &str) -> Option<String> {
    let same = matches!((std::fs::canonicalize(dlc), std::fs::canonicalize(game)), (Ok(a), Ok(b)) if a == b);
    if same {
        return Some("This is the game's .nup: choose your DLC dump, or leave DLC empty (DLC inside the game's .nup is read from it).".into());
    }
    let nup = match aod_nup::Nup::open(dlc) {
        Ok(nup) => nup,
        Err(e) => return Some(format!("Age of Decomp cannot read this file as a .nup ({e}).")),
    };
    let game_id = aod_nup::profile::GameProfile::hwaoi().title_id();
    (aod_nup::profile::game_addons(nup.packages(), game_id) == 0)
        .then(|| "This .nup holds no DLC of Hyrule Warriors: Age of Imprisonment.".into())
}

/// Runs one command (`args` without the program's name; a leading `cli` is skipped) and returns the exit code.
pub fn run(mut args: Vec<String>) -> i32 {
    // `AgeOfDecomp cli …`, `aod-cli cli …` and the Linux AppImage's `cli …` take the same arguments everywhere.
    if args.first().is_some_and(|a| a == "cli") {
        args.remove(0);
    }
    match args.first().map(String::as_str) {
        Some("verify") => match arg(&args, "--game") {
            None => usage(),
            Some(g) => match verify(&g, arg(&args, "--update").as_deref()) {
                Ok(r) => {
                    println!("{}", serde_json::to_string_pretty(&r).unwrap());
                    if r.ok { 0 } else { 3 }
                }
                Err(e) => {
                    eprintln!("{e}");
                    3
                }
            },
        },
        Some("prepare") => prepare_cmd(&args),
        Some("play") => crate::play_headless(arg(&args, "--out").map(PathBuf::from),
                                                  arg(&args, "--game").filter(|g| !g.is_empty()).map(PathBuf::from),
                                                  arg(&args, "--dlss").filter(|d| !d.is_empty()).map(PathBuf::from)),
        Some("info") => {
            let p = Paths::detect();
            println!("version {}\nengine  {:?}\ndata    {}", crate::VERSION, p.engine, p.data.display());
            0
        }
        _ => usage(),
    }
}

/// `--fetch-frame-gen`: NVIDIA's frame generation file, from NVIDIA, into `<data>/ngx` (where `--play` looks for it).
/// Err: the flag came without `--accept-nvidia-license`, so nothing may be downloaded.
fn fetch_frame_gen(args: &[String], paths: &Paths) -> Result<(), String> {
    if !args.iter().any(|a| a == "--fetch-frame-gen") {
        return Ok(());
    }
    if !args.iter().any(|a| a == "--accept-nvidia-license") {
        return Err(format!("--fetch-frame-gen downloads NVIDIA's file only with --accept-nvidia-license ({})", dlss::LICENSE_URL));
    }
    if !cfg!(windows) || dlss::file(paths, dlss::Kind::FrameGen).is_file() {
        return Ok(());
    }
    println!("progress 0.00 Downloading NVIDIA's frame generation file");
    let _ = std::io::stdout().flush();
    if let Err(e) = dlss::download(paths, dlss::Kind::FrameGen, |_| {}) {
        eprintln!("{e}");
    }
    Ok(())
}

/// The `progress` lines. RecompLauncher runs this step after every update and knows a check from a build by them: a check
/// stays on one number, and two different ones between 0 and 1 open its build window (docs/DEVELOPERS.md, "How the
/// launcher tells a check from a build"). So for a finished game the numbers wait until the engine really works on it.
struct Progress {
    finished: bool,
    working: bool,
    last: f64,
}

impl Progress {
    fn new(finished: bool) -> Self {
        Progress { finished, working: false, last: -1.0 }
    }

    fn first(&self) -> &'static str {
        if self.finished { "progress 0.01 Checking your copy" } else { "progress 0.00 Checking your game file" }
    }

    fn engine_said(&mut self, line: &str) {
        self.working |= prepare::is_work(line);
    }

    fn step(&mut self, fraction: f64, starts: bool, text: &str) -> Option<String> {
        if self.finished && !self.working || fraction - self.last < 0.005 && !starts {
            return None;
        }
        self.last = fraction;
        Some(format!("progress {fraction:.3} {text}"))
    }

    fn done(&self) -> &'static str {
        if self.finished && !self.working { "progress 1 Already built" } else { "progress 1.000 Ready to play" }
    }
}

fn prepare_cmd(args: &[String]) -> i32 {
    let (Some(game), Some(out)) = (arg(args, "--game"), arg(args, "--out")) else { return usage() };
    let jobs = match parse_jobs(args) {
        Ok(jobs) => jobs,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let absolute = |value: &str| std::path::absolute(value).map(|p| p.to_string_lossy().into_owned());
    let (game, out) = match (absolute(&game), absolute(&out)) {
        (Ok(game), Ok(out)) => (game, out),
        _ => { eprintln!("Could not resolve the game or output path"); return 2; }
    };
    let paths = Paths::detect();
    let update = arg(args, "--update").filter(|s| !s.is_empty()).map(|v| absolute(&v)).transpose();
    let dlc = arg(args, "--dlc").filter(|s| !s.is_empty()).map(|v| absolute(&v)).transpose();
    let (update, dlc) = match (update, dlc) {
        (Ok(update), Ok(dlc)) => (update, dlc),
        _ => { eprintln!("Could not resolve the update or DLC path"); return 2; }
    };
    // A size the engine does not build for is a wrong argument (2), not a failed build (4).
    let resolution = arg(args, "--resolution").unwrap_or_else(|| "auto".into());
    if let Err(e) = settings::validate("output_res", &resolution) {
        eprintln!("--resolution: {e}");
        return 2;
    }
    if let Err(e) = fetch_frame_gen(args, &paths) {
        eprintln!("{e}");
        return 2;
    }
    let mut progress = Progress::new(prepare::ready_marker(std::path::Path::new(&out)).is_file());
    println!("{}", progress.first());
    let _ = std::io::stdout().flush();
    match verify(&game, update.as_deref()) {
        Ok(r) if r.ok => {}
        Ok(r) => {
            say_wrong_input("nup", nup_problem(&r));
            for s in r.steps.iter().filter(|s| !s.ok) {
                eprintln!("check {}: {}", s.id, s.detail);
            }
            // The right game in a damaged copy has only its last check failed: the line above says all there is to say.
            if r.steps.iter().any(|s| !s.ok && s.id != "end") {
                eprintln!("This is not the supported build: the base game and update 1.0.3 (NCM 196608) are needed.");
            }
            return 3;
        }
        Err(e) => {
            say_wrong_input("nup", &format!("Age of Decomp cannot read this file as a .nup ({e})."));
            eprintln!("{e}");
            return 3;
        }
    }
    if let Some(reason) = dlc.as_deref().and_then(|d| dlc_problem(d, &game)) {
        say_wrong_input("dlc", &reason);
        eprintln!("DLC: {reason}");
        return 3;
    }
    let job = prepare::Job {
        nup: PathBuf::from(&game),
        update: update.as_ref().map(PathBuf::from),
        dlc: dlc.as_ref().map(PathBuf::from),
        output: PathBuf::from(&out),
        jobs,
        resolution,
    };
    let control = Arc::new(prepare::Control::default());
    let damaged = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let told = damaged.clone();
    let result = prepare::run(&paths, &job, control, move |e| match e.kind {
        "progress" => {
            let f = e.fraction.unwrap_or(0.0);
            if let Some(line) = progress.step(f, e.stage.is_some() && f == 0.0, &e.text.unwrap_or_default()) {
                println!("{line}");
                let _ = std::io::stdout().flush();
            }
        }
        "log" => {
            let line = e.line.unwrap_or_default();
            progress.engine_said(&line);
            eprintln!("{line}");
        }
        "done" => println!("{}", progress.done()),
        "error" => told.store(e.code == Some("copy-damaged"), std::sync::atomic::Ordering::SeqCst),
        _ => {}
    });
    match result {
        Ok(()) => {
            // Remember the build, so the Age of Decomp window shows it as ready too.
            let told = Config::load(&paths).change(&paths, |cfg| {
                cfg.nup = Some(game);
                cfg.update_nup = update;
                cfg.dlc_nup = dlc;
                cfg.set_output(out, &paths);
            });
            // The build itself is done and plays: this is said and not counted as a failed setup.
            if let Err(e) = told {
                eprintln!("The game is built, but the Age of Decomp window could not be told where it is ({e}).");
            }
            0
        }
        Err(e) if e == "cancelled" => 5,
        Err(e) if damaged.load(std::sync::atomic::Ordering::SeqCst) => {
            say_wrong_input("nup", &e);
            eprintln!("{e}");
            3
        }
        Err(e) => {
            eprintln!("{e}");
            4
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_check_of_a_finished_game_stays_on_one_number() {
        // The headers the engine prints on a finished build, then what it prints when an update brought a new engine.
        let headers = ["[1/6] Checking the bundle and your copy...", "[2/6] Code modules", "[5/6] Compiling and linking..."];
        let mut check = Progress::new(true);
        assert_eq!(check.first(), "progress 0.01 Checking your copy");
        for (i, line) in headers.iter().enumerate() {
            assert_eq!(check.step(i as f64 * 0.2, i == 0, "Compiling"), None);
            check.engine_said(line);
        }
        assert_eq!(check.done(), "progress 1 Already built");
        let mut build = Progress::new(true);
        for line in ["[5/6] Compiling and linking...", "ninja: no work to do.", "[1/7] CC runtime/loader.c"] {
            build.engine_said(line);
        }
        assert_eq!(build.step(0.4, false, "Compiling").as_deref(), Some("progress 0.400 Compiling"));
        assert_eq!(build.step(0.402, false, "Compiling"), None);
        assert_eq!(build.done(), "progress 1.000 Ready to play");
        let mut first = Progress::new(false);
        assert_eq!(first.first(), "progress 0.00 Checking your game file");
        assert_eq!(first.step(0.0, true, "Checking").as_deref(), Some("progress 0.000 Checking"));
        assert_eq!(first.done(), "progress 1.000 Ready to play");
    }

    #[test]
    fn nvidias_file_is_fetched_only_with_the_licence_accepted() {
        let args = |values: &[&str]| values.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let dir = std::env::temp_dir().join(format!("aod-cli-fg-{}", std::process::id()));
        let paths = Paths { exe_dir: dir.clone(), data: dir.join("data"), engine: None };
        // without the option nothing happens; with it alone nothing is downloaded and the step stops
        assert_eq!(fetch_frame_gen(&args(&["prepare"]), &paths), Ok(()));
        assert!(fetch_frame_gen(&args(&["prepare", "--fetch-frame-gen"]), &paths).is_err());
        assert!(!dlss::file(&paths, dlss::Kind::FrameGen).exists());
        // a file that is already there is kept as it is (no download)
        let file = dlss::file(&paths, dlss::Kind::FrameGen);
        std::fs::create_dir_all(file.parent().unwrap()).unwrap();
        std::fs::write(&file, b"kept").unwrap();
        assert_eq!(fetch_frame_gen(&args(&["prepare", "--fetch-frame-gen", "--accept-nvidia-license"]), &paths), Ok(()));
        assert_eq!(std::fs::read(&file).unwrap(), b"kept");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn resolutions_are_the_engines() {
        // The catalogue's game resolutions are the sizes the engine's builder takes (compiler/backend.py RESOLUTIONS).
        let backend = include_str!("../../../../engine/source/compiler/backend.py");
        let line = backend.lines().find(|l| l.starts_with("RESOLUTIONS = (")).expect("RESOLUTIONS in backend.py");
        let engine: Vec<&str> = line.split('"').skip(1).step_by(2).collect();
        let output = settings::catalog().iter().find(|s| s.key == "output_res").expect("output_res");
        let catalogue: Vec<&str> = output.choices.iter().map(|c| c.value.as_str()).collect();
        assert_eq!(catalogue, engine);
        let args = |values: &[&str]| values.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(prepare_cmd(&args(&["prepare", "--game", "a.nup", "--out", "out", "--resolution", "1366x768"])), 2);
    }

    #[test]
    fn a_wrong_copy_gets_the_reason_of_its_first_failed_check() {
        let report = |failed: &[&'static str]| aod_nup::profile::Report {
            ok: failed.is_empty(),
            title_id: String::new(),
            versions: vec![],
            has_base: true,
            has_update: true,
            addons: 0,
            build_id: None,
            romfs_files: 0,
            romfs_bytes: 0,
            steps: ["title", "version", "base", "exefs", "romfs"]
                .iter()
                .map(|id| aod_nup::profile::Step { id, ok: !failed.contains(id), detail: String::new() })
                .collect(),
        };
        assert!(nup_problem(&report(&["title", "version"])).contains("another game"));
        assert!(nup_problem(&report(&["version", "exefs"])).contains("update 1.0.3"));
        assert!(nup_problem(&report(&["base"])).contains("no base game"));
        assert!(nup_problem(&report(&["exefs"])).contains("game code"));
        assert!(nup_problem(&report(&["romfs"])).contains("game files"));
        for id in ["title", "version", "base", "exefs", "romfs"] {
            assert!(!nup_problem(&report(&[id])).contains('\n'), "one line for Easy Setup's row");
        }
    }

    #[test]
    fn a_wrong_dlc_file_is_refused_before_the_build() {
        let dir = std::env::temp_dir().join(format!("aod-cli-dlc-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let game = dir.join("game.nup");
        let other = dir.join("notes.nup");
        std::fs::write(&game, b"not read here").unwrap();
        std::fs::write(&other, b"this is no NUP").unwrap();
        let (game, other) = (game.to_string_lossy().into_owned(), other.to_string_lossy().into_owned());
        assert!(dlc_problem(&game, &game).is_some_and(|r| r.contains("the game's .nup")));
        assert!(dlc_problem(&other, &game).is_some_and(|r| r.contains("cannot read this file")));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn jobs_must_be_in_range() {
        let args = |values: &[&str]| values.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(parse_jobs(&args(&[])), Ok(0));
        assert_eq!(parse_jobs(&args(&["--jobs", "0"])), Ok(0));
        assert_eq!(parse_jobs(&args(&["--jobs=8"])), Ok(8));
        for values in [&["--jobs", "9"][..], &["--jobs", "-1"], &["--jobs", "x"], &["--jobs"], &["--jobs="]] {
            assert!(parse_jobs(&args(values)).is_err(), "{values:?}");
        }
    }
}
