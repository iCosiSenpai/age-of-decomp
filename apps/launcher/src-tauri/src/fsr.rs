//! AMD FSR (`temporal = fsr`) on Windows: the two signed libraries of AMD's FidelityFX SDK (MIT), which the game loads
//! from its own folder. The Windows release carries them in its engine bundle (`<engine>/fsr`, tools/engine.py stage),
//! and they are copied next to the game before every start, whatever the settings say: the in-game menu can turn FSR on,
//! and the game downloads them itself when they are missing (runtime/vk_ffx_fetch_win.c, the same files). RecompLauncher's
//! guide (after 55d92d5) lets a release download only what it may not ship, and AMD's licence lets us ship these. Only a
//! bundle staged without them (a developer's, from before 0.4.7) still has them downloaded here, when FSR is chosen, before
//! the game starts, where the player sees it: with GitHub out of reach the game's own download was up to two minutes of
//! nothing at every start.

use crate::dlss::{self, Fetch};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::Read;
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

/// Puts what FSR needs into the game's folder `game`: from the engine bundle `engine`, or, from a bundle without them and
/// when the settings ask for FSR, from AMD. `progress` gets 0..1 while downloading; `stop` ends that early. Err: why the
/// game starts without FSR.
pub fn fetch(settings: &BTreeMap<String, String>, engine: Option<&Path>, game: &Path, stop: &AtomicBool,
             progress: impl FnMut(f64)) -> Result<(), String> {
    if !cfg!(windows) {
        return Ok(());
    }
    let wanted = settings.get("temporal").map(String::as_str) == Some("fsr");
    put(&FILES, engine.map(|e| e.join("fsr")).as_deref(), game, wanted, || fetch_from(SDK, game, (QUIET, LIMIT), stop, progress))
}

/// `files` from the release's folder `bundle` into `game`; `download` only when the bundle lacks them and FSR is `wanted`.
fn put(files: &[(&str, u64, &str)], bundle: Option<&Path>, game: &Path, wanted: bool,
       download: impl FnOnce() -> Result<(), String>) -> Result<(), String> {
    match bundle.map(|b| copy_from(files, b, game)) {
        Some(Ok(true)) => Ok(()),
        // a copy FSR does not need now: the game starts as it would without the files
        Some(Err(_)) if !wanted => Ok(()),
        Some(Err(e)) => Err(format!("AMD's FSR files could not be put next to the game ({e}): the game starts without FSR.")),
        Some(Ok(false)) | None if wanted => download(),
        Some(Ok(false)) | None => Ok(()),
    }
}

/// Copies `files` from `bundle` into `game` where they are missing or not AMD's (the pinned size and SHA-256), through a
/// name of this process's own. `Ok(false)`: the bundle lacks one of them, and nothing was copied.
fn copy_from(files: &[(&str, u64, &str)], bundle: &Path, game: &Path) -> Result<bool, String> {
    if files.iter().any(|(name, ..)| !bundle.join(name).is_file()) {
        return Ok(false);
    }
    for (name, size, sha256) in files {
        let dest = game.join(name);
        if pinned(&dest, *size, sha256) {
            continue;
        }
        let part = dest.with_extension(format!("dll.{}.part", std::process::id()));
        let copied = std::fs::copy(bundle.join(name), &part).map_err(|e| e.to_string()).and_then(|_| {
            if pinned(&part, *size, sha256) { Ok(()) } else { Err(format!("{name} in the release is not AMD's file")) }
        });
        if let Err(e) = copied.and_then(|()| std::fs::rename(&part, &dest).map_err(|e| e.to_string())) {
            let _ = std::fs::remove_file(&part);
            return Err(e);
        }
    }
    Ok(true)
}

/// The file at `path` has this size and SHA-256.
fn pinned(path: &Path, size: u64, sha256: &str) -> bool {
    if !std::fs::metadata(path).is_ok_and(|m| m.is_file() && m.len() == size) {
        return false;
    }
    let Ok(mut file) = std::fs::File::open(path) else { return false };
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; 1 << 20];
    loop {
        match file.read(&mut buffer) {
            Ok(0) => break,
            Ok(n) => hasher.update(&buffer[..n]),
            Err(_) => return false,
        }
    }
    hasher.finalize().iter().map(|b| format!("{b:02x}")).collect::<String>() == sha256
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
        assert_eq!(fetch(&fsr, None, &dir, &AtomicBool::new(false), never), Ok(()));
        assert_eq!(fetch(&BTreeMap::new(), None, &dir.join("none"), &AtomicBool::new(false), never), Ok(()));
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn the_release_carries_the_same_files() {
        let stage = include_str!("../../../../tools/engine.py");
        let dlls = stage.split_once("FSR_DLLS = {").expect("FSR_DLLS").1.split_once('}').unwrap().0;
        for (name, _, sha256) in FILES {
            assert!(dlls.contains(&format!("\"{name}\"")), "{name} is not staged");
            assert!(stage.contains(&format!("\"{sha256}\"")), "{name}: engine.py pins another file");
        }
    }

    /// Two made-up files with their sizes and sums, as FILES has AMD's.
    fn made_up() -> [(&'static str, u64, String); 2] {
        let sum = |bytes: &[u8]| Sha256::digest(bytes).iter().map(|b| format!("{b:02x}")).collect::<String>();
        [("a.dll", 3, sum(b"abc")), ("b.dll", 2, sum(b"de"))]
    }

    fn release(name: &str, a: &[u8]) -> (std::path::PathBuf, std::path::PathBuf) {
        let root = folder(name);
        let (bundle, game) = (root.join("engine/fsr"), root.join("game"));
        std::fs::create_dir_all(&bundle).unwrap();
        std::fs::create_dir_all(&game).unwrap();
        std::fs::write(bundle.join("a.dll"), a).unwrap();
        std::fs::write(bundle.join("b.dll"), b"de").unwrap();
        (bundle, game)
    }

    fn names(dir: &Path) -> Vec<String> {
        let mut names: Vec<_> = std::fs::read_dir(dir).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
        names.sort();
        names
    }

    #[test]
    fn the_releases_own_files_go_next_to_the_game_and_nothing_is_downloaded() {
        let files = made_up();
        let files: Vec<_> = files.iter().map(|(n, s, h)| (*n, *s, h.as_str())).collect();
        let never = || -> Result<(), String> { panic!("downloaded") };
        for wanted in [true, false] {
            let (bundle, game) = release(&format!("copy-{wanted}"), b"abc");
            std::fs::write(game.join("b.dll"), b"xx").unwrap();   // a wrong one is replaced
            assert_eq!(put(&files, Some(&bundle), &game, wanted, never), Ok(()));
            assert_eq!((std::fs::read(game.join("a.dll")).unwrap(), std::fs::read(game.join("b.dll")).unwrap()),
                       (b"abc".to_vec(), b"de".to_vec()));
            assert_eq!(names(&game), ["a.dll", "b.dll"]);
            // a right one stays as it is: the bundle's is not read again
            std::fs::write(bundle.join("a.dll"), b"zzz").unwrap();
            assert_eq!(put(&files, Some(&bundle), &game, wanted, never), Ok(()));
            assert_eq!(std::fs::read(game.join("a.dll")).unwrap(), b"abc");
            std::fs::remove_dir_all(bundle.parent().unwrap().parent().unwrap()).unwrap();
        }
    }

    #[test]
    fn a_file_of_the_release_that_is_not_amds_is_not_kept() {
        let files = made_up();
        let files: Vec<_> = files.iter().map(|(n, s, h)| (*n, *s, h.as_str())).collect();
        let never = || -> Result<(), String> { panic!("downloaded") };
        let (bundle, game) = release("damaged", b"abd");
        let said = put(&files, Some(&bundle), &game, true, never).unwrap_err();
        assert!(said.starts_with("AMD's FSR files could not be put next to the game (a.dll in the release"), "{said}");
        assert!(names(&game).is_empty(), "{:?}", names(&game));
        assert_eq!(put(&files, Some(&bundle), &game, false, never), Ok(()), "FSR is not chosen: nothing to say");
        std::fs::remove_dir_all(bundle.parent().unwrap().parent().unwrap()).unwrap();
    }

    #[test]
    fn only_a_bundle_without_them_has_them_downloaded_and_only_for_fsr() {
        let files = made_up();
        let files: Vec<_> = files.iter().map(|(n, s, h)| (*n, *s, h.as_str())).collect();
        let (bundle, game) = release("older", b"abc");
        std::fs::remove_file(bundle.join("b.dll")).unwrap();
        let mut asked = 0;
        assert_eq!(put(&files, Some(&bundle), &game, true, || { asked += 1; Ok(()) }), Ok(()));
        assert_eq!(put(&files, None, &game, true, || { asked += 1; Ok(()) }), Ok(()));
        assert_eq!(asked, 2);
        assert!(names(&game).is_empty(), "half a pair is not copied");
        let never = || -> Result<(), String> { panic!("downloaded") };
        assert_eq!(put(&files, Some(&bundle), &game, false, never), Ok(()));
        assert_eq!(put(&files, None, &game, false, never), Ok(()));
        std::fs::remove_dir_all(bundle.parent().unwrap().parent().unwrap()).unwrap();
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
