//! AMD FSR (`temporal = fsr`) on Windows: the two signed libraries of AMD's FidelityFX SDK (MIT), which the game loads
//! from its own folder. They are fetched before the game starts, where the player sees it. The game used to fetch them
//! itself before it had a window: with GitHub out of reach that was up to two minutes of nothing at every start. What the
//! game still fetches, once its window is open, are the same files (runtime/vk_ffx_fetch_win.c).

use crate::dlss::{self, Fetch};
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

const SDK: &str =
    "https://raw.githubusercontent.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK/v2.4.0/Kits/FidelityFX/signedbin/";
/// Name, size and SHA-256.
const FILES: [(&str, u64, &str); 2] = [
    ("amd_fidelityfx_loader_vk.dll", 39_184, "38a56a01fb3565c0757d9f5c1e4e69de4b65e5f2e5769b323b200dc1f142bab9"),
    ("amd_fidelityfx_upscaler_vk.dll", 36_135_696, "4a7e895af6e0b615d40a84d59eb8c2b1054ad91cdd0c739567940270d51bdab7"),
];
/// A start waits this long at most. On a line too slow for it the game goes on fetching while it runs.
const LIMIT: Duration = Duration::from_secs(90);
/// And this long for an answer, or for more of a file.
const QUIET: Duration = Duration::from_secs(10);

const FAILED: &str = "AMD's FSR files could not be downloaded: the game starts without FSR.";
const MISMATCH: &str = "AMD's FSR files did not match the expected ones, so they were not kept: the game starts without FSR.";

/// Fetches what FSR needs and the game's folder does not have, when the settings ask for FSR. `progress` gets 0..1; `stop`
/// ends it early. Err: why the game starts without FSR.
pub fn fetch(settings: &BTreeMap<String, String>, game: &Path, stop: &AtomicBool, progress: impl FnMut(f64)) -> Result<(), String> {
    if !cfg!(windows) || settings.get("temporal").map(String::as_str) != Some("fsr") {
        return Ok(());
    }
    fetch_from(SDK, game, (QUIET, LIMIT), stop, progress)
}

fn fetch_from(from: &str, game: &Path, (quiet, limit): (Duration, Duration), stop: &AtomicBool, mut progress: impl FnMut(f64))
              -> Result<(), String> {
    let missing: Vec<_> = FILES.iter().filter(|(name, ..)| !game.join(name).is_file()).collect();
    let total: u64 = missing.iter().map(|(_, size, _)| size).sum();
    let until = Instant::now() + limit;
    let mut before = 0;
    for (name, size, sha256) in missing {
        let file = Fetch { url: &format!("{from}{name}"), size: *size, sha256, quiet, failed: FAILED, mismatch: MISMATCH };
        dlss::fetch_verified(&file, &game.join(name), |part| {
            progress((before as f64 + part * *size as f64) / total as f64);
            !stop.load(Ordering::SeqCst) && Instant::now() < until
        })?;
        before += size;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};

    #[test]
    fn the_game_fetches_the_same_files() {
        let game = include_str!("../../../../engine/source/runtime/vk_ffx_fetch_win.c");
        let quoted = |s: &str| s.split('"').skip(1).step_by(2).map(str::to_string).collect::<Vec<_>>();
        let sdk = game.lines().find(|l| l.starts_with("#define SDK_RAW ")).expect("SDK_RAW");
        assert_eq!(quoted(sdk), [SDK]);
        let table = game.split_once("} FILES[] = {").expect("FILES").1.split_once("};").unwrap().0;
        let ours: Vec<&str> = FILES.iter().flat_map(|(name, _, sha256)| [*name, *sha256]).collect();
        assert_eq!(quoted(table), ours);
    }

    fn folder(name: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("aod-fsr-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    /// A server that takes the connection, says `answer` and then nothing more.
    fn silent(answer: &'static str) -> String {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            let mut held = Vec::new();
            while let Ok((mut s, _)) = listener.accept() {
                let _ = s.read(&mut [0u8; 2048]);
                let _ = s.write_all(answer.as_bytes());
                held.push(s);
            }
        });
        format!("http://127.0.0.1:{port}/")
    }

    #[test]
    fn a_server_that_says_nothing_holds_the_start_only_for_a_moment() {
        let dir = folder("silent");
        let limits = (Duration::from_millis(400), Duration::from_secs(30));
        for answer in ["", "HTTP/1.1 200 OK\r\nContent-Length: 39184\r\n\r\nMZ"] {
            let began = Instant::now();
            assert_eq!(fetch_from(&silent(answer), &dir, limits, &AtomicBool::new(false), |_| {}), Err(FAILED.to_string()));
            assert!(began.elapsed() < Duration::from_secs(5), "{answer:?}: {:?}", began.elapsed());
        }
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 0, "nothing half downloaded stays");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_slow_line_and_the_stop_button_end_the_wait() {
        let dir = folder("limits");
        let part = "HTTP/1.1 200 OK\r\nContent-Length: 39184\r\n\r\nMZ";
        let quiet = Duration::from_secs(30);
        for (limit, stopped) in [(Duration::ZERO, false), (Duration::from_secs(30), true)] {
            let began = Instant::now();
            assert!(fetch_from(&silent(part), &dir, (quiet, limit), &AtomicBool::new(stopped), |_| {}).is_err());
            assert!(began.elapsed() < Duration::from_secs(5), "{:?}", began.elapsed());
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn nothing_is_asked_for_without_fsr_or_with_the_files_there() {
        let dir = folder("there");
        let fsr = [("temporal".to_string(), "fsr".to_string())].into();
        for (name, ..) in FILES {
            std::fs::write(dir.join(name), "there").unwrap();
        }
        let never = |_: f64| panic!("nothing to fetch");
        assert_eq!(fetch(&fsr, &dir, &AtomicBool::new(false), never), Ok(()));
        assert_eq!(fetch(&BTreeMap::new(), &dir.join("none"), &AtomicBool::new(false), never), Ok(()));
        std::fs::remove_dir_all(dir).unwrap();
    }

    /// Network: AMD's real files, kept only with the pinned sizes and SHA-256.
    #[test]
    #[ignore]
    fn real_download_from_amd() {
        let dir = folder("real");
        let mut last = 0.0;
        fetch_from(SDK, &dir, (QUIET, LIMIT), &AtomicBool::new(false), |p| last = p).unwrap();
        assert_eq!(last, 1.0);
        for (name, size, _) in FILES {
            assert_eq!(std::fs::metadata(dir.join(name)).unwrap().len(), size);
        }
        std::fs::remove_dir_all(dir).unwrap();
    }
}
