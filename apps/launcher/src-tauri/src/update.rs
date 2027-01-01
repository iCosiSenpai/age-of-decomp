//! GitHub release updates. Downloads are staged beside the installed compiler; a separate copy of aod-cli
//! waits for the UI to exit, swaps only release-owned paths, rolls back failures, and restarts the compiler.
use crate::folders::CANCELLED;
use crate::paths::under_recomplauncher;
use reqwest::blocking::Client;
use semver::Version;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

const API: &str = "https://api.github.com/repos/iCosiSenpai/age-of-decomp";
const OWNED: &[&str] = &["AgeOfDecomp.exe", "aod-cli.exe", "engine", "licenses", "LICENSE.txt", "README.txt",
    "recomplauncher.json", "build-info.json"];

#[derive(Clone, Deserialize)]
struct Asset { name: String, url: String, size: u64, digest: Option<String> }

#[derive(Deserialize)]
struct Release { tag_name: String, draft: bool, #[serde(default)] prerelease: bool, assets: Vec<Asset> }

#[derive(Serialize)]
pub struct UpdateInfo {
    current: String,
    latest: Option<String>,
    /// `latest` is newer than this version.
    newer: bool,
    /// ... and this launcher can install it: the window offers "Update and restart". On Linux it shows where the new
    /// version is.
    available: bool,
}

impl UpdateInfo {
    fn of(latest: Option<(String, Version)>, installs: bool) -> Result<UpdateInfo, String> {
        let current = Version::parse(crate::VERSION).map_err(|e| e.to_string())?;
        let newer = latest.as_ref().is_some_and(|(_, version)| *version > current);
        Ok(UpdateInfo { current: crate::VERSION.into(), latest: latest.map(|(tag, _)| tag), newer, available: newer && installs })
    }
}

#[derive(Serialize, Deserialize)]
struct Plan { destination: PathBuf, parent: u32 }

fn hidden(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    { use std::os::windows::process::CommandExt; cmd.creation_flags(0x0800_0000); }
    cmd
}

/// The repository and its releases are public, so the check and the download ask GitHub without a login, and no
/// credential of the player's (`GH_TOKEN`, `GITHUB_TOKEN`, the GitHub CLI's) is looked for or sent.
fn client() -> Result<Client, String> {
    let mut headers = reqwest::header::HeaderMap::new();
    headers.insert(reqwest::header::ACCEPT, "application/vnd.github+json".parse().unwrap());
    Client::builder().user_agent(concat!("AgeOfDecomp/", env!("CARGO_PKG_VERSION")))
        .default_headers(headers).connect_timeout(Duration::from_secs(10)).timeout(Duration::from_secs(600))
        .build().map_err(|e| e.to_string())
}

fn release_response(client: &Client) -> Result<reqwest::blocking::Response, String> {
    // The newest 20 (GitHub lists the newest first): a hundred releases of about 21 KB each would pass the 2 MiB
    // parse_releases reads, and the list would stop parsing.
    client.get(format!("{API}/releases?per_page=20")).timeout(Duration::from_secs(20))
        .send().map_err(|_| "Could not reach GitHub. Check your connection and try again.".into())
}

fn parse_releases(response: reqwest::blocking::Response) -> Result<Vec<Release>, String> {
    // Without a login GitHub allows 60 requests an hour from one network address, and says 403 or 429 past them.
    if matches!(response.status().as_u16(), 403 | 429) {
        return Err("GitHub has had too many requests from this network. Try again in an hour.".into());
    }
    let response = response.error_for_status().map_err(|e| format!("GitHub update check failed ({})", e.status().map(|s| s.as_u16()).unwrap_or(0)))?;
    let mut bytes = Vec::new();
    response.take(2 * 1024 * 1024).read_to_end(&mut bytes).map_err(|e| e.to_string())?;
    serde_json::from_slice(&bytes).map_err(|_| "GitHub returned an invalid release list".into())
}

fn release_feed() -> Result<(Client, Vec<Release>), String> {
    let client = client()?;
    let list = parse_releases(release_response(&client)?)?;
    Ok((client, list))
}

fn newest(releases: &[Release]) -> Option<(&Release, Version)> {
    // Published full releases only: every release since 0.2.0 is one, and a pre-release (a test) is not offered.
    releases.iter().filter(|r| !r.draft && !r.prerelease && r.assets.iter().any(|a| a.name == asset_name(&r.tag_name)))
        .filter_map(|r| Version::parse(r.tag_name.trim_start_matches('v')).ok().map(|v| (r, v)))
        .max_by(|a, b| a.1.cmp(&b.1))
}

/// What a release has for this system: a version whose files for it are not there yet is not offered.
fn asset_name(tag: &str) -> String {
    format!("AgeOfDecomp-{tag}-{}", if cfg!(windows) { "Windows-x64.zip" } else { "Linux-x64.AppImage" })
}

pub fn check() -> Result<UpdateInfo, String> {
    // RecompLauncher installs its games' updates, and a program's own updater and update check stay off there (its
    // developer guide, "Not allowed"; RecompLauncher's issue #653): there is no check at all, not only no offer.
    if under_recomplauncher() {
        return UpdateInfo::of(None, false);
    }
    let (_, list) = release_feed()?;
    UpdateInfo::of(newest(&list).map(|(r, v)| (r.tag_name.clone(), v)), cfg!(windows))
}

/// Why the update that has just been tried did not go in: `apply` starts the launcher again with it. Not with the check
/// for updates, which can be turned off or find no GitHub.
pub fn failed() -> Option<String> {
    std::env::var("AOD_UPDATE_ERROR").ok().filter(|e| !e.is_empty())
}

const NO_RELEASE: &str = "No compatible release is available";
const NOT_WHOLE: &str = "The update did not arrive whole, so it was not installed. Try again.";

/// `progress` says whether to go on.
fn download(client: &Client, asset: &Asset, path: &Path, mut progress: impl FnMut(f64) -> bool) -> Result<(), String> {
    if !asset.url.starts_with(&format!("{API}/releases/assets/")) || asset.size > 2 * 1024 * 1024 * 1024 {
        return Err(NO_RELEASE.into());
    }
    let mut response = client.get(&asset.url).header(reqwest::header::ACCEPT, "application/octet-stream")
        .send().and_then(|r| r.error_for_status())
        .map_err(|_| "Could not download the update from GitHub. Check your connection and try again.")?;
    let mut file = fs::File::create(path).map_err(|e| e.to_string())?;
    let mut hasher = Sha256::new();
    let mut count = 0u64;
    let mut buffer = [0u8; 65536];
    loop {
        let n = response.read(&mut buffer).map_err(|_| NOT_WHOLE)?;
        if n == 0 { break; }
        count += n as u64;
        if count > asset.size { return Err(NOT_WHOLE.into()); }
        file.write_all(&buffer[..n]).map_err(|e| e.to_string())?;
        hasher.update(&buffer[..n]);
        if !progress(count as f64 / asset.size.max(1) as f64) { return Err(CANCELLED.into()); }
    }
    file.sync_all().map_err(|e| e.to_string())?;
    let digest = format!("sha256:{}", hasher.finalize().iter().map(|b| format!("{b:02x}")).collect::<String>());
    if count != asset.size || asset.digest.as_deref() != Some(digest.as_str()) {
        return Err(NOT_WHOLE.into());
    }
    Ok(())
}

/// Err: what is wrong with the package, for the sentence `stage` makes of it.
fn extract(zip_path: &Path, dest: &Path, tag: &str, stop: &AtomicBool) -> Result<(), String> {
    let mut archive = zip::ZipArchive::new(fs::File::open(zip_path).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    let root = format!("AgeOfDecomp-{tag}-Windows-x64");
    let mut total = 0u64;
    for i in 0..archive.len() {
        if stop.load(Ordering::SeqCst) { return Err(CANCELLED.into()); }
        let mut file = archive.by_index(i).map_err(|e| e.to_string())?;
        let path = file.enclosed_name().ok_or("an unsafe path")?;
        let mut parts = path.components();
        if parts.next().and_then(|c| c.as_os_str().to_str()) != Some(root.as_str()) {
            return Err("an unexpected layout".into());
        }
        let rel = parts.as_path();
        if rel.as_os_str().is_empty() { continue; }
        let top = rel.components().next().and_then(|c| c.as_os_str().to_str()).ok_or("an invalid path")?;
        // A name the archive library cannot read as text is refused like one with a drive or a backslash in it.
        let plain_name = file.name().is_ok_and(|n| !n.contains([':', '\\']));
        if !OWNED.contains(&top) || !plain_name || file.unix_mode().is_some_and(|m| m & 0o170000 == 0o120000) {
            return Err(format!("an unexpected file, {}", rel.display()));
        }
        total = total.checked_add(file.size()).filter(|t| *t <= 4 * 1024 * 1024 * 1024).ok_or("too large")?;
        let target = dest.join(rel);
        if file.is_dir() { fs::create_dir_all(&target).map_err(|e| e.to_string())?; }
        else {
            fs::create_dir_all(target.parent().unwrap()).map_err(|e| e.to_string())?;
            let mut out = fs::File::create(&target).map_err(|e| e.to_string())?;
            std::io::copy(&mut file, &mut out).map_err(|e| e.to_string())?;
        }
    }
    for required in ["AgeOfDecomp.exe", "aod-cli.exe", "engine/bundle.json", "recomplauncher.json", "build-info.json"] {
        if !dest.join(required).is_file() { return Err(format!("no {required}")); }
    }
    Ok(())
}

/// `stop`: the player closed the window. What was downloaded goes, and nothing is installed.
pub fn stage(stop: &AtomicBool, mut progress: impl FnMut(f64)) -> Result<(), String> {
    // `check` offers nothing in either case
    if !cfg!(windows) || under_recomplauncher() { return Err("updates are not installed from here".into()); }
    let destination = std::env::current_exe().map_err(|e| e.to_string())?.parent().unwrap().to_path_buf();
    if !destination.join("build-info.json").is_file() || !destination.join("engine/bundle.json").is_file() {
        return Err("Run the compiler from the downloaded release folder to install updates.".into());
    }
    let (client, list) = release_feed()?;
    let (release, version) = newest(&list).ok_or(NO_RELEASE)?;
    if version <= Version::parse(crate::VERSION).map_err(|e| e.to_string())? { return Err("The compiler is already up to date.".into()); }
    let asset = release.assets.iter().find(|a| a.name == asset_name(&release.tag_name)).unwrap();
    remove_finished_stages(&destination);
    let stage = destination.join(format!(".aod-update-{}-{}", crate::paths::stamp(), std::process::id()));
    fs::create_dir(&stage).map_err(|e| format!("Cannot write the update beside the compiler ({e})"))?;
    let started = (|| -> Result<(), String> {
        let package = stage.join("package.zip");
        download(&client, asset, &package, |fraction| {
            progress(fraction);
            !stop.load(Ordering::SeqCst)
        })?;
        extract(&package, &stage.join("new"), &release.tag_name, stop)
            .and_then(|_| installed_version(&stage.join("new")))
            .and_then(|v| if v == version { Ok(()) } else { Err(format!("it is version {v}")) })
            .map_err(|e| if e == CANCELLED { e } else { format!("The update could not be unpacked ({e}). Nothing has changed.") })?;
        fs::remove_file(package).map_err(|e| e.to_string())?;
        fs::copy(destination.join("aod-cli.exe"), stage.join("update-helper.exe")).map_err(|e| e.to_string())?;
        fs::write(stage.join("plan.json"), serde_json::to_vec(&Plan { destination: destination.clone(), parent: std::process::id() }).unwrap())
            .map_err(|e| e.to_string())?;
        hidden(Command::new(stage.join("update-helper.exe")).arg("--apply-update").arg(&stage))
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().map_err(|e| e.to_string())?;
        Ok(())
    })();
    if started.is_err() {
        let _ = fs::remove_dir_all(&stage);   // the download and whatever was unpacked, not left beside the launcher
    }
    started
}

/// What `apply` writes into a staging folder's `result.log` when nothing in it is needed any more: the update went in
/// (its `backup` holds the release before it), or another start had already installed it (only `new` was left).
const INSTALLED: &str = "Update installed";
const ALREADY_INSTALLED: &str = "Already installed";
/// A download has ten minutes (`client`): a staging folder of this age without a `backup` is no update at work any more.
const CUT_SHORT: u64 = 3600;

/// Removes the staging folders of earlier updates that ended well. Each one keeps the whole release it replaced in
/// `backup` (0.3.5's Windows release is 807 MiB unpacked), and nothing else ever removed them, so every update left one
/// more beside the launcher. Called when the next update starts: the last one stays until then, for a manual rollback.
/// A folder whose update failed goes too when its backup is empty (everything is back in its place), and so does what a
/// launcher that ended during the download left (no `result.log` and no `backup`, an hour old by its name). One whose
/// backup holds files a rollback could not put back, one still at work and anything that is not a plain folder named
/// `.aod-update-…` are left alone.
fn remove_finished_stages(destination: &Path) {
    let nothing_in = |dir: &Path| match fs::read_dir(dir) {
        Ok(mut entries) => entries.next().is_none(),
        Err(e) => e.kind() == std::io::ErrorKind::NotFound,
    };
    let now: u64 = crate::paths::stamp().parse().unwrap_or(0);
    for entry in fs::read_dir(destination).into_iter().flatten().flatten() {
        let (name, backup) = (entry.file_name(), entry.path().join("backup"));
        let Some(name) = name.to_str().and_then(|n| n.strip_prefix(".aod-update-")) else { continue };
        let old = name.split('-').next().and_then(|stamp| stamp.parse::<u64>().ok()).is_some_and(|made| made + CUT_SHORT < now);
        let done = entry.file_type().is_ok_and(|t| t.is_dir() && !t.is_symlink())
            && match fs::read_to_string(entry.path().join("result.log")) {
                Ok(result) => result == INSTALLED || result == ALREADY_INSTALLED || nothing_in(&backup),
                Err(_) => old && !backup.exists(),
            };
        if done {
            let _ = fs::remove_dir_all(entry.path());
        }
    }
}

#[cfg(windows)]
fn wait_for_parent(pid: u32) -> Result<(), String> {
    use windows_sys::Win32::{Foundation::CloseHandle, System::Threading::{OpenProcess, WaitForSingleObject, PROCESS_SYNCHRONIZE}};
    unsafe {
        let handle = OpenProcess(PROCESS_SYNCHRONIZE, 0, pid);
        if handle.is_null() { return Ok(()); }
        let result = WaitForSingleObject(handle, 120_000);
        CloseHandle(handle);
        if result == 0 { Ok(()) } else { Err("the launcher did not exit; the update was left staged".into()) }
    }
}

/// How long a rename that Windows refuses is tried again, on the way in and on the way back.
const PATIENCE: Duration = Duration::from_secs(10);

/// Windows' words for "a program has it open": 5 (access denied) for a folder with a running program in it, 32 (sharing
/// violation) for an open file. It passes: a program that has just been closed is still ending, an antivirus is still
/// reading the files unpacked a moment ago.
fn held_open(e: &std::io::Error) -> bool {
    cfg!(windows) && matches!(e.raw_os_error(), Some(5 | 32))
}

pub(crate) fn rename(from: &Path, to: &Path, until: Instant) -> std::io::Result<()> {
    loop {
        match fs::rename(from, to) {
            Err(e) if held_open(&e) && Instant::now() < until => std::thread::sleep(Duration::from_millis(100)),
            result => return result,
        }
    }
}

/// The new release in the place of the old one, which goes into `backup`; or everything back where it was, and the
/// unpacked release (800 MB) gone, with the sentence the window shows.
fn swap(stage: &Path, destination: &Path, patience: Duration) -> Result<(), String> {
    let (new, backup) = (stage.join("new"), stage.join("backup"));
    let mut moved = Vec::new();
    let mut installed = Vec::new();
    let until = Instant::now() + patience;
    let result = (|| -> std::io::Result<()> {
        fs::create_dir(&backup)?;
        for name in OWNED {
            if !new.join(name).exists() { continue; }
            if destination.join(name).exists() {
                rename(&destination.join(name), &backup.join(name), until)?;
                moved.push(*name);
            }
            rename(&new.join(name), &destination.join(name), until)?;
            installed.push(*name);
        }
        Ok(())
    })();
    let Err(error) = result else { return Ok(()) };
    let until = Instant::now() + patience;
    let back = installed.iter().rev().map(|name| (destination.join(name), new.join(name)))
        .chain(moved.iter().rev().map(|name| (backup.join(name), destination.join(name))));
    // every one of them is tried, also after one that failed
    let stuck = back.filter(|(from, to)| rename(from, to, until).is_err()).count();
    if stuck > 0 {
        return Err(format!("The update stopped half way ({error}). Download Age of Decomp again and extract it over this folder: \
                            your game, settings and saves stay. The version you had is in {}.", crate::paths::plain(backup).display()));
    }
    let _ = fs::remove_dir_all(new);
    let _ = fs::remove_dir(backup);
    Err(if held_open(&error) {
        "Windows kept a file of Age of Decomp open, so the update was not installed. Nothing has changed. Close the game and \
         any other window of Age of Decomp, then try again.".into()
    } else {
        format!("The update was not installed ({error}). Nothing has changed: try again.")
    })
}

fn installed_version(dir: &Path) -> Result<Version, String> {
    let info: serde_json::Value = serde_json::from_slice(&fs::read(dir.join("build-info.json")).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    Version::parse(info["compiler_version"].as_str().ok_or("it names no version")?).map_err(|e| e.to_string())
}

#[cfg(windows)]
fn install_lock(destination: &Path) -> Result<fs::File, String> {
    use std::os::windows::fs::OpenOptionsExt;
    for _ in 0..1200 {
        match fs::OpenOptions::new().read(true).write(true).create(true).truncate(false).share_mode(0)
            .open(destination.join(".aod-update.lock")) {
            Ok(file) => return Ok(file),
            Err(e) if e.raw_os_error() == Some(32) => std::thread::sleep(Duration::from_millis(100)),
            Err(e) => return Err(e.to_string()),
        }
    }
    Err("another update is still being installed".into())
}

/// Internal helper entry point. The helper and plan live on the installation's filesystem.
pub fn apply(stage: &Path) -> Result<(), String> {
    let stage = stage.canonicalize().map_err(|e| e.to_string())?;
    let plan: Plan = serde_json::from_slice(&fs::read(stage.join("plan.json")).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    let destination = plan.destination.canonicalize().map_err(|e| e.to_string())?;
    if stage.parent() != Some(destination.as_path()) || !stage.file_name().unwrap().to_string_lossy().starts_with(".aod-update-") {
        return Err("not an update's staging folder".into());
    }
    #[cfg(windows)]
    wait_for_parent(plan.parent)?;
    #[cfg(windows)]
    let _lock = install_lock(&destination)?;
    let candidate = installed_version(&stage.join("new"))?;
    if installed_version(&destination).is_ok_and(|current| current >= candidate) {
        // Another instance already installed this release or a newer one while this package downloaded: the unpacked
        // package goes, and the next update removes the rest of the folder (remove_finished_stages).
        let _ = fs::remove_dir_all(stage.join("new"));
        let _ = fs::write(stage.join("result.log"), ALREADY_INSTALLED);
        Command::new(destination.join("AgeOfDecomp.exe")).current_dir(&destination).env_remove("AOD_UPDATE_ERROR")
            .spawn().map_err(|e| e.to_string())?;
        return Ok(());
    }
    let result = swap(&stage, &destination, PATIENCE);
    // Only a record: the launcher must start again whether or not it can be written (a full drive).
    let _ = fs::write(stage.join("result.log"), match &result { Ok(()) => INSTALLED.into(), Err(e) => e.clone() });
    let mut restart = Command::new(destination.join("AgeOfDecomp.exe"));
    restart.current_dir(&destination).env_remove("AOD_UPDATE_ERROR");
    if let Err(error) = &result { restart.env("AOD_UPDATE_ERROR", error); }
    restart.spawn().map_err(|e| e.to_string())?;
    // Keep the previous compiler in backup for recovery. No player folders are traversed by this updater.
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selects_published_compatible_semver() {
        let releases: Vec<Release> = serde_json::from_str(&r#"[
            {"tag_name":"v0.9.0","draft":false,"assets":[{"name":"AgeOfDecomp-v0.9.0-THIS","url":"","size":0}]},
            {"tag_name":"v0.10.0","draft":false,"assets":[{"name":"AgeOfDecomp-v0.10.0-THIS","url":"","size":0}]},
            {"tag_name":"v0.11.0","draft":false,"assets":[{"name":"AgeOfDecomp-v0.11.0-OTHER","url":"","size":0}]},
            {"tag_name":"v2.0.0","draft":true,"assets":[]},
            {"tag_name":"v3.0.0","draft":false,"assets":[]},
            {"tag_name":"v4.0.0","draft":false,"prerelease":true,"assets":[{"name":"AgeOfDecomp-v4.0.0-THIS","url":"","size":0}]}]"#
            .replace("THIS", if cfg!(windows) { "Windows-x64.zip" } else { "Linux-x64.AppImage" })
            .replace("OTHER", if cfg!(windows) { "Linux-x64.AppImage" } else { "Windows-x64.zip" })).unwrap();
        assert_eq!(newest(&releases).unwrap().0.tag_name, "v0.10.0");
    }

    /// On Linux, where the launcher installs no update, the page said "The compiler is up to date" with a newer version out.
    #[test]
    fn a_newer_version_is_told_also_where_it_is_not_installed_from_here() {
        let of = |tag: &str, installs: bool| {
            let info = UpdateInfo::of(Some((tag.into(), Version::parse(tag.trim_start_matches('v')).unwrap())), installs).unwrap();
            (info.latest.unwrap(), info.newer, info.available)
        };
        assert_eq!(of("v999.0.0", true), ("v999.0.0".into(), true, true));
        assert_eq!(of("v999.0.0", false), ("v999.0.0".into(), true, false));
        assert_eq!(of("v0.0.1", true), ("v0.0.1".into(), false, false));
        assert_eq!(of(&format!("v{}", crate::VERSION), true), (format!("v{}", crate::VERSION), false, false));
        let none = UpdateInfo::of(None, true).unwrap();
        assert_eq!((none.latest, none.newer, none.available), (None, false, false));
    }

    #[test]
    fn swaps_only_release_files_and_keeps_a_backup() {
        let stage = std::env::temp_dir().join(format!("aod-update-test-{}", std::process::id()));
        let dest = stage.join("dest");
        fs::create_dir_all(&dest).unwrap();
        fs::create_dir_all(stage.join("new")).unwrap();
        fs::write(dest.join("AgeOfDecomp.exe"), "old").unwrap();
        fs::write(stage.join("new/AgeOfDecomp.exe"), "new").unwrap();
        fs::write(dest.join("game.nup"), "player data").unwrap();
        fs::write(dest.join("aod-cli.exe"), "old cli").unwrap();
        fs::write(stage.join("new/aod-cli.exe"), "new cli").unwrap();
        assert!(swap(&stage, &dest, Duration::ZERO).is_ok());
        assert_eq!(fs::read_to_string(dest.join("AgeOfDecomp.exe")).unwrap(), "new");
        assert_eq!(fs::read_to_string(stage.join("backup/AgeOfDecomp.exe")).unwrap(), "old");
        assert_eq!(fs::read_to_string(dest.join("game.nup")).unwrap(), "player data");
        fs::remove_dir_all(stage).unwrap();
    }

    #[test]
    fn a_new_update_removes_only_the_staging_folders_of_updates_that_ended_well() {
        let dest = std::env::temp_dir().join(format!("aod-stages-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dest);
        let stage = |name: &str, result: Option<&str>| {
            let dir = dest.join(name);
            fs::create_dir_all(dir.join("backup/engine")).unwrap();
            fs::write(dir.join("backup/engine/bundle.json"), "{}").unwrap();
            if let Some(r) = result { fs::write(dir.join("result.log"), r).unwrap(); }
            dir
        };
        let installed = stage(".aod-update-100-1", Some(INSTALLED));
        let already = stage(".aod-update-101-2", Some(ALREADY_INSTALLED));
        let failed = stage(".aod-update-102-3", Some("Update failed (access denied). Rollback errors: []. Backup: x"));
        // what 0.4.5 and older left after a rollback that put everything back: the unpacked release and an empty backup
        let undone = stage(".aod-update-104-5", Some("Update failed (Access is denied. (os error 5)). Rollback errors: []. Backup: x"));
        fs::remove_dir_all(undone.join("backup/engine")).unwrap();
        fs::create_dir_all(undone.join("new/engine")).unwrap();
        let running = stage(".aod-update-103-4", None);
        // the launcher was closed, or the power went, while the package was on its way
        let cut = |made: &str| {
            let dir = dest.join(format!(".aod-update-{made}-5"));
            fs::create_dir_all(dir.join("new/engine")).unwrap();
            fs::write(dir.join("package.zip"), "half").unwrap();
            dir
        };
        let (left, downloading) = (cut("1700000000"), cut(&crate::paths::stamp()));
        let player = stage("saves", Some(INSTALLED));
        fs::write(dest.join(".aod-update.lock"), "").unwrap();
        remove_finished_stages(&dest);
        assert!(!installed.exists() && !already.exists());
        assert!(!undone.exists(), "nothing of the version before is missing");
        assert!(failed.join("backup/engine/bundle.json").is_file(), "a failed update keeps its backup");
        assert!(running.join("backup").is_dir(), "an update still at work is left alone");
        assert!(!left.exists() && downloading.join("package.zip").is_file(), "a download cut short, and one that goes on");
        assert!(player.join("result.log").is_file() && dest.join(".aod-update.lock").is_file());
        fs::remove_dir_all(dest).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn rolls_back_after_a_locked_file() {
        use std::os::windows::fs::OpenOptionsExt;
        let stage = std::env::temp_dir().join(format!("aod-rollback-test-{}", std::process::id()));
        let dest = stage.join("dest");
        fs::create_dir_all(&dest).unwrap();
        fs::create_dir_all(stage.join("new")).unwrap();
        for name in ["AgeOfDecomp.exe", "aod-cli.exe"] {
            fs::write(dest.join(name), "old").unwrap();
            fs::write(stage.join("new").join(name), "new").unwrap();
        }
        let lock = fs::OpenOptions::new().read(true).share_mode(0).open(dest.join("aod-cli.exe")).unwrap();
        let said = swap(&stage, &dest, Duration::from_millis(250)).unwrap_err();
        assert!(said.contains("Nothing has changed. Close the game"), "{said}");
        assert_eq!(fs::read_to_string(dest.join("AgeOfDecomp.exe")).unwrap(), "old");
        assert!(!stage.join("new").exists() && !stage.join("backup").exists(), "no release of 800 MB is left behind");
        drop(lock);
        assert_eq!(fs::read_to_string(dest.join("aod-cli.exe")).unwrap(), "old");
        fs::remove_dir_all(stage).unwrap();
    }

    /// The launcher's Bluetooth helper runs from `engine` and ends a moment after the launcher: Windows refuses the
    /// folder's rename until then.
    #[cfg(windows)]
    #[test]
    fn waits_for_a_file_that_is_open_a_moment_longer() {
        use std::os::windows::fs::OpenOptionsExt;
        let stage = std::env::temp_dir().join(format!("aod-patience-test-{}", std::process::id()));
        let dest = stage.join("dest");
        for (root, text) in [(&dest, "old"), (&stage.join("new"), "new")] {
            fs::create_dir_all(root.join("engine/nintendo")).unwrap();
            fs::write(root.join("engine/nintendo/helper.exe"), text).unwrap();
        }
        let open = fs::OpenOptions::new().read(true).share_mode(1).open(dest.join("engine/nintendo/helper.exe")).unwrap();
        let closing = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(300));
            drop(open);
        });
        swap(&stage, &dest, PATIENCE).unwrap();
        closing.join().unwrap();
        assert_eq!(fs::read_to_string(dest.join("engine/nintendo/helper.exe")).unwrap(), "new");
        assert_eq!(fs::read_to_string(stage.join("backup/engine/nintendo/helper.exe")).unwrap(), "old");
        fs::remove_dir_all(stage).unwrap();
    }

    #[test]
    fn rejects_player_files_in_an_update_archive() {
        use zip::write::SimpleFileOptions;
        let root = std::env::temp_dir().join(format!("aod-archive-test-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        let path = root.join("update.zip");
        let mut zip = zip::ZipWriter::new(fs::File::create(&path).unwrap());
        zip.start_file("AgeOfDecomp-v1.0.0-Windows-x64/game/hwaoi.ini", SimpleFileOptions::default()).unwrap();
        zip.write_all(b"player settings").unwrap();
        zip.finish().unwrap();
        assert!(extract(&path, &root.join("new"), "v1.0.0", &AtomicBool::new(false)).is_err());
        assert!(!root.join("new/game/hwaoi.ini").exists());
        assert_eq!(extract(&path, &root.join("new"), "v1.0.0", &AtomicBool::new(true)).unwrap_err(), CANCELLED, "the window was closed");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    #[ignore = "requires a published Windows release and GitHub access"]
    fn verifies_and_extracts_published_package() {
        let (client, list) = release_feed().unwrap();
        let (release, _) = newest(&list).expect("published compatible release");
        let asset = release.assets.iter().find(|a| a.name == asset_name(&release.tag_name)).unwrap();
        let root = std::env::temp_dir().join(format!("aod-live-update-test-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        download(&client, asset, &root.join("package.zip"), |_| true).unwrap();
        extract(&root.join("package.zip"), &root.join("new"), &release.tag_name, &AtomicBool::new(false)).unwrap();
        assert!(root.join("new/engine/source/runtime/ui/menu.cpp").is_file());
        let info: serde_json::Value = serde_json::from_slice(&fs::read(root.join("new/build-info.json")).unwrap()).unwrap();
        assert_eq!(info["dirty"], false);
        fs::remove_dir_all(root).unwrap();
    }
}
