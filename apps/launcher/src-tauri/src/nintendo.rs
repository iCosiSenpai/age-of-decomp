//! Windows BLE transport bundled with Age of Decomp; virtual pads live only in our SDL instance.
use std::path::Path;
use std::sync::{Condvar, Mutex};
use std::time::Duration;

/// This process's helper runs: from `start` until `stop` has seen it end (`aod_nintendo_stop` waits up to 2 s for it).
static RUNNING: Mutex<bool> = Mutex::new(false);
static ENDED: Condvar = Condvar::new();

#[cfg(windows)]
fn set_running(on: bool) {
    *RUNNING.lock().unwrap() = on;
    ENDED.notify_all();
}

/// Waits until the pad thread has stopped the helper; false when it still runs after `limit`.
pub fn wait_ended(limit: Duration) -> bool {
    !*ENDED.wait_timeout_while(RUNNING.lock().unwrap(), limit, |running| *running).unwrap().0
}

pub struct Handoff {
    #[cfg(windows)]
    data: String,
}

impl Handoff {
    pub fn pass_to(&self, command: &mut std::process::Command) {
        #[cfg(windows)]
        command.env("AOD_NINTENDO_HANDOFF", &self.data);
        #[cfg(not(windows))]
        let _ = command;
    }
}

#[cfg(windows)]
pub struct Nintendo {
    _lib: libloading::Library,
    helper: std::ffi::CString,
    start: unsafe extern "C" fn(*const std::ffi::c_char, bool) -> bool,
    tick: unsafe extern "C" fn(),
    stop: unsafe extern "C" fn(),
    lend: unsafe extern "C" fn(*mut usize) -> bool,
}
#[cfg(not(windows))]
pub struct Nintendo;

impl Nintendo {
    /// The bridge of the selected engine bundle only (`<engine>/nintendo`, the folder `game::launch` hands to the
    /// game), never a DLL from a folder around the installation.
    #[cfg(windows)]
    pub fn load(engine: Option<&Path>) -> Option<Self> {
        let folder = engine?.join("nintendo");
        let helper = folder.join("AgeOfDecomp.Nintendo.exe");
        let library = folder.join("aod_nintendo.dll");
        if !helper.is_file() || !library.is_file() { return None; }
        // SAFETY: our bundled adapter and its fixed C ABI; the SDL DLL is already loaded.
        unsafe {
            (|| -> Option<Self> {
                let lib = libloading::Library::new(&library).ok()?;
                Some(Self {
                    helper: std::ffi::CString::new(helper.to_str()?).ok()?,
                    start: *lib.get(b"aod_nintendo_start\0").ok()?,
                    tick: *lib.get(b"aod_nintendo_tick\0").ok()?,
                    stop: *lib.get(b"aod_nintendo_stop\0").ok()?,
                    lend: *lib.get(b"aod_nintendo_lend\0").ok()?,
                    _lib: lib,
                })
            })()
        }
    }
    #[cfg(not(windows))]
    pub fn load(_engine: Option<&Path>) -> Option<Self> { None }

    #[cfg(windows)]
    pub fn start(&self) { set_running(unsafe { (self.start)(self.helper.as_ptr(), false) }); }
    #[cfg(not(windows))]
    pub fn start(&self) {}
    #[cfg(windows)]
    pub fn tick(&self) { unsafe { (self.tick)(); } }
    #[cfg(not(windows))]
    pub fn tick(&self) {}
    #[cfg(windows)]
    pub fn lend(&self) -> Option<Handoff> {
        let mut handles = [0; 3];
        // SAFETY: the adapter writes three machine-word handles. The SDL worker keeps them open until the game has ended.
        unsafe { (self.lend)(handles.as_mut_ptr()) }
            .then(|| Handoff { data: format!("{}:{:x}:{:x}:{:x}", std::process::id(), handles[0], handles[1], handles[2]) })
    }
    #[cfg(not(windows))]
    pub fn lend(&self) -> Option<Handoff> { None }
    #[cfg(windows)]
    pub fn stop(&self) {
        unsafe { (self.stop)(); }
        set_running(false);
    }
    #[cfg(not(windows))]
    pub fn stop(&self) {}
}
impl Drop for Nintendo { fn drop(&mut self) { self.stop(); } }
