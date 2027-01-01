//! Controllers through SDL 3 — the same library and HIDAPI drivers the game uses, so the launcher sees exactly the
//! pads the game will: Xbox, DualShock 4, DualSense, Switch Pro, Joy-Con (paired), Switch 2 Pro Controller, Joy-Con 2,
//! GameCube. SDL3 is loaded at run time from the engine bundle (no build-time dependency). All SDL calls happen on one
//! thread; the rest of the launcher talks to it through a channel. While the game runs, SDL is shut down so the game
//! gets the controllers to itself. The sound outputs of the Audio page come from the same SDL, by the names the game
//! finds them by (runtime/audio_device.h).

use libloading::Library;
use serde::Serialize;
use std::collections::HashMap;
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Duration, Instant};

#[repr(C)]
#[derive(Clone, Copy)]
struct SdlGuid {
    data: [u8; 16],
}

const SDL_INIT_AUDIO: u32 = 0x10;
const SDL_INIT_JOYSTICK: u32 = 0x200;
const SDL_INIT_HAPTIC: u32 = 0x1000;
const SDL_INIT_GAMEPAD: u32 = 0x2000;
const SDL_INIT_EVENTS: u32 = 0x4000;
const SDL_INIT_SENSOR: u32 = 0x8000;
const SENSOR_ACCEL: c_int = 1;
const SENSOR_GYRO: c_int = 2;
const NINTENDO_VID: u16 = 0x057e;
/// Switch 2 controllers (Joy-Con 2 R/L, Pro Controller 2, NSO GameCube).
const SWITCH2_PIDS: [u16; 4] = [0x2066, 0x2067, 0x2069, 0x2073];

macro_rules! sdl_api {
    ($($name:ident : fn($($arg:ty),*) $(-> $ret:ty)?;)*) => {
        #[allow(non_snake_case)]
        struct Api { _lib: Library, $($name: unsafe extern "C" fn($($arg),*) $(-> $ret)?,)* }
        impl Api {
            #[allow(non_snake_case)]
            unsafe fn load(lib: Library) -> Result<Api, libloading::Error> {
                unsafe {
                    $(let $name = *lib.get::<unsafe extern "C" fn($($arg),*) $(-> $ret)?>(concat!(stringify!($name), "\0").as_bytes())?;)*
                    Ok(Api { _lib: lib, $($name,)* })
                }
            }
        }
    };
}

sdl_api! {
    SDL_SetHint: fn(*const c_char, *const c_char) -> bool;
    SDL_Init: fn(u32) -> bool;
    SDL_InitSubSystem: fn(u32) -> bool;
    SDL_GetAudioPlaybackDevices: fn(*mut c_int) -> *mut u32;
    SDL_GetAudioDeviceName: fn(u32) -> *const c_char;
    SDL_Quit: fn();
    SDL_PumpEvents: fn();
    SDL_UpdateGamepads: fn();
    SDL_GetGamepads: fn(*mut c_int) -> *mut u32;
    SDL_free: fn(*mut c_void);
    SDL_OpenGamepad: fn(u32) -> *mut c_void;
    SDL_CloseGamepad: fn(*mut c_void);
    SDL_GetGamepadName: fn(*mut c_void) -> *const c_char;
    SDL_GetGamepadType: fn(*mut c_void) -> c_int;
    SDL_GetGamepadVendor: fn(*mut c_void) -> u16;
    SDL_GetGamepadProduct: fn(*mut c_void) -> u16;
    SDL_GetGamepadGUIDForID: fn(u32) -> SdlGuid;
    SDL_GUIDToString: fn(SdlGuid, *mut c_char, c_int);
    SDL_GetGamepadButton: fn(*mut c_void, c_int) -> bool;
    SDL_GetGamepadAxis: fn(*mut c_void, c_int) -> i16;
    SDL_GamepadHasSensor: fn(*mut c_void, c_int) -> bool;
    SDL_SetGamepadSensorEnabled: fn(*mut c_void, c_int, bool) -> bool;
    SDL_GetGamepadSensorData: fn(*mut c_void, c_int, *mut f32, c_int) -> bool;
    SDL_RumbleGamepad: fn(*mut c_void, u16, u16, u32) -> bool;
    SDL_GetGamepadProperties: fn(*mut c_void) -> u32;
    SDL_GetBooleanProperty: fn(u32, *const c_char, bool) -> bool;
    SDL_GetGamepadPowerInfo: fn(*mut c_void, *mut c_int) -> c_int;
    SDL_GetGamepadConnectionState: fn(*mut c_void) -> c_int;
    SDL_GetGamepadButtonLabel: fn(*mut c_void, c_int) -> c_int;
    SDL_GamepadHasButton: fn(*mut c_void, c_int) -> bool;
}

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct PadInfo {
    pub id: u32,
    pub guid: String,
    pub name: String,
    #[serde(rename = "type")]
    pub kind: &'static str,
    pub gen2: bool,
    pub has_gyro: bool,
    pub has_accel: bool,
    pub has_rumble: bool,
    pub has_trigger_rumble: bool,
    pub has_led: bool,
    /// Back buttons (the paddles of an Xbox Elite, a DualSense Edge, a Steam Controller).
    pub has_paddles: bool,
    /// What is printed on the south, east, west and north buttons, as SDL reports it: a b x y, cross circle square
    /// triangle, or empty when it does not know. The game's input layer reads the same labels (runtime/input.c).
    pub labels: [&'static str; 4],
    pub battery: Option<i32>,
    pub wired: Option<bool>,
}

#[derive(Clone, Debug, Serialize)]
pub struct PadState {
    pub buttons: HashMap<&'static str, bool>,
    pub axes: HashMap<&'static str, f32>,
    pub gyro: Option<[f32; 3]>,
}

const BUTTONS: [(&str, c_int); 20] = [
    ("south", 0), ("east", 1), ("west", 2), ("north", 3), ("back", 4), ("guide", 5), ("start", 6),
    ("left_stick", 7), ("right_stick", 8), ("left_shoulder", 9), ("right_shoulder", 10),
    ("dpad_up", 11), ("dpad_down", 12), ("dpad_left", 13), ("dpad_right", 14), ("misc1", 15),
    ("right_paddle1", 16), ("left_paddle1", 17), ("right_paddle2", 18), ("left_paddle2", 19),
];
const AXES: [(&str, c_int); 6] =
    [("leftx", 0), ("lefty", 1), ("rightx", 2), ("righty", 3), ("left_trigger", 4), ("right_trigger", 5)];

/// SDL_GamepadButtonLabel.
fn label_of(l: c_int) -> &'static str {
    match l {
        1 => "a",
        2 => "b",
        3 => "x",
        4 => "y",
        5 => "cross",
        6 => "circle",
        7 => "square",
        8 => "triangle",
        _ => "",
    }
}

fn kind_of(t: c_int) -> &'static str {
    match t {
        1 => "standard",
        2 => "xbox360",
        3 => "xboxone",
        4 => "ps3",
        5 => "ps4",
        6 => "ps5",
        7 => "switch_pro",
        8 => "joycon_left",
        9 => "joycon_right",
        10 => "joycon_pair",
        11 => "gamecube",
        // SDL_GAMEPAD_TYPE_STEAM: a Steam Deck's own buttons, Steam Controllers, the HORIPAD for Steam
        12 => "steam",
        _ => "unknown",
    }
}

enum Req {
    List(Sender<Vec<PadInfo>>),
    State(u32, Sender<Option<PadState>>),
    Rumble(u32, f32, f32, u32, Sender<bool>),
    Suspend(bool, Sender<Option<crate::nintendo::Handoff>>),
    Outputs(Sender<Option<Vec<String>>>),
}

#[derive(Clone)]
pub struct Gamepads {
    tx: Sender<Req>,
    /// SDL has started and reads the controllers (see `reading`).
    reading: Arc<AtomicBool>,
}

impl Gamepads {
    /// Starts the SDL thread. `on_change` gets the pad list whenever it changes; `on_nav` gets logical launcher
    /// buttons (up/down/left/right/a/b/lb/rb/start, Nintendo pads confirm with A on the right) as they go down/up;
    /// `on_active` gets the id of a pad each time the player starts using it (the button hints follow it);
    /// `on_reading` gets `reading()` each time it changes. `None` when no SDL 3 library loads.
    pub fn start(
        candidates: Vec<PathBuf>,
        engine: Option<PathBuf>,
        on_change: impl Fn(Vec<PadInfo>) + Send + 'static,
        on_nav: impl Fn(&'static str, bool) + Send + 'static,
        on_active: impl Fn(u32) + Send + 'static,
        on_reading: impl Fn(bool) + Send + 'static,
    ) -> Option<Gamepads> {
        let (tx, rx) = channel::<Req>();
        let (ready_tx, ready_rx) = channel::<bool>();
        let reading = Arc::new(AtomicBool::new(false));
        let flag = reading.clone();
        std::thread::Builder::new()
            .name("aod-sdl".into())
            .spawn(move || {
                // SDL opens libusb by name (wired Switch 2 pads on Windows), and Windows looks for it beside the
                // program, not beside SDL3.dll: load the copy next to SDL3.dll first so that name resolves to it.
                let _libusb: Vec<Library> = candidates
                    .iter()
                    .filter_map(|p| p.parent().map(|d| d.join("libusb-1.0.dll")))
                    .filter(|p| cfg!(windows) && p.is_file())
                    .take(1)
                    // SAFETY: loading the unmodified libusb DLL shipped with the engine; no symbols are called here.
                    .filter_map(|p| unsafe { Library::new(p).ok() })
                    .collect();
                let api = candidates.iter().find_map(|p| {
                    // SAFETY: loading SDL3; the symbols are the documented SDL 3 API with matching signatures.
                    unsafe { Library::new(p).ok().and_then(|l| Api::load(l).ok()) }
                });
                let Some(api) = api else {
                    let _ = ready_tx.send(false);
                    return;
                };
                let _ = ready_tx.send(true);
                let nintendo = crate::nintendo::Nintendo::load(engine.as_deref());
                let set_reading = move |on: bool| {
                    if flag.swap(on, Ordering::SeqCst) != on {
                        on_reading(on);
                    }
                };
                run(api, rx, on_change, on_nav, on_active, set_reading, nintendo);
            })
            .ok()?;
        ready_rx.recv_timeout(Duration::from_secs(5)).ok().filter(|ok| *ok).map(|_| Gamepads { tx, reading })
    }

    /// The launcher reads the controllers itself: SDL_Init has succeeded, at the start or when they came back from
    /// the game. False until SDL has started on its thread (a fraction of a second after `start`), and for good when
    /// SDL_Init fails: the window reads them through its own Gamepad API then (`LauncherState.controllers`).
    pub fn reading(&self) -> bool {
        self.reading.load(Ordering::SeqCst)
    }

    pub fn list(&self) -> Vec<PadInfo> {
        let (t, r) = channel();
        let _ = self.tx.send(Req::List(t));
        r.recv_timeout(Duration::from_secs(2)).unwrap_or_default()
    }
    pub fn state(&self, id: u32) -> Option<PadState> {
        let (t, r) = channel();
        let _ = self.tx.send(Req::State(id, t));
        r.recv_timeout(Duration::from_secs(1)).ok().flatten()
    }
    pub fn rumble(&self, id: u32, low: f32, high: f32, ms: u32) -> bool {
        let (t, r) = channel();
        let _ = self.tx.send(Req::Rumble(id, low, high, ms, t));
        r.recv_timeout(Duration::from_secs(1)).unwrap_or(false)
    }
    /// The sound outputs connected now, by the names the game knows them by; `None` when SDL has no sound here.
    pub fn outputs(&self) -> Option<Vec<String>> {
        let (t, r) = channel();
        self.tx.send(Req::Outputs(t)).ok()?;
        r.recv_timeout(Duration::from_secs(4)).ok().flatten()
    }
    /// Transfers controller input to the game (true), or takes it back (false).
    pub fn suspend(&self, on: bool) -> Option<crate::nintendo::Handoff> {
        let (tx, rx) = channel();
        self.tx.send(Req::Suspend(on, tx)).ok()?;
        rx.recv_timeout(Duration::from_secs(4)).ok().flatten()
    }
}

struct Open {
    handle: *mut c_void,
    info: PadInfo,
    nintendo: bool,
    /// Something on it was down at the last look: a button, a stick past 60 %, a trigger past half way.
    used: bool,
}

fn hint(api: &Api, k: &str, v: &str) {
    let (k, v) = (CString::new(k).unwrap(), CString::new(v).unwrap());
    // SAFETY: valid C strings for the duration of the call.
    unsafe {
        (api.SDL_SetHint)(k.as_ptr(), v.as_ptr());
    }
}

fn init(api: &Api) -> bool {
    for (k, v) in [
        ("SDL_JOYSTICK_HIDAPI", "1"),
        ("SDL_JOYSTICK_HIDAPI_PS4", "1"),
        ("SDL_JOYSTICK_HIDAPI_PS5", "1"),
        ("SDL_JOYSTICK_HIDAPI_SWITCH", "1"),
        ("SDL_JOYSTICK_HIDAPI_SWITCH2", "1"),
        ("SDL_JOYSTICK_HIDAPI_JOY_CONS", "1"),
        ("SDL_JOYSTICK_HIDAPI_COMBINE_JOY_CONS", "1"),
        ("SDL_JOYSTICK_HIDAPI_GAMECUBE", "1"),
        ("SDL_HIDAPI_LIBUSB", "1"),
        ("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "0"),
        ("SDL_JOYSTICK_HIDAPI_SWITCH_HOME_LED", "0"),
    ] {
        hint(api, k, v);
    }
    // SAFETY: plain SDL initialisation on this thread.
    unsafe { (api.SDL_Init)(SDL_INIT_JOYSTICK | SDL_INIT_GAMEPAD | SDL_INIT_EVENTS | SDL_INIT_SENSOR | SDL_INIT_HAPTIC) }
}

fn describe(api: &Api, id: u32, h: *mut c_void) -> (PadInfo, bool) {
    let prop = |props: u32, name: &str| {
        let n = CString::new(name).unwrap();
        // SAFETY: valid properties id from SDL and a C string.
        unsafe { (api.SDL_GetBooleanProperty)(props, n.as_ptr(), false) }
    };
    // SAFETY: `h` is an open gamepad handle owned by this thread.
    unsafe {
        let name = {
            let p = (api.SDL_GetGamepadName)(h);
            if p.is_null() { "Controller".to_string() } else { CStr::from_ptr(p).to_string_lossy().into_owned() }
        };
        let mut buf = [0 as c_char; 33];
        (api.SDL_GUIDToString)((api.SDL_GetGamepadGUIDForID)(id), buf.as_mut_ptr(), 33);
        let guid = CStr::from_ptr(buf.as_ptr()).to_string_lossy().into_owned();
        let kind = kind_of((api.SDL_GetGamepadType)(h));
        let vid = (api.SDL_GetGamepadVendor)(h);
        let pid = (api.SDL_GetGamepadProduct)(h);
        let gen2 = vid == NINTENDO_VID && SWITCH2_PIDS.contains(&pid);
        let props = (api.SDL_GetGamepadProperties)(h);
        let has_gyro = (api.SDL_GamepadHasSensor)(h, SENSOR_GYRO);
        let has_accel = (api.SDL_GamepadHasSensor)(h, SENSOR_ACCEL);
        if has_gyro {
            (api.SDL_SetGamepadSensorEnabled)(h, SENSOR_GYRO, true);
        }
        if has_accel {
            (api.SDL_SetGamepadSensorEnabled)(h, SENSOR_ACCEL, true);
        }
        let mut pct: c_int = -1;
        let power = (api.SDL_GetGamepadPowerInfo)(h, &mut pct);
        let wired = match (api.SDL_GetGamepadConnectionState)(h) {
            1 => Some(true),
            2 => Some(false),
            _ => None,
        };
        // South, east, west, north: SDL's buttons 0 to 3.
        let labels = [0, 1, 2, 3].map(|b| label_of((api.SDL_GetGamepadButtonLabel)(h, b)));
        // Confirm is the button marked A: the right one where SDL reads A there (Switch pads), the bottom one
        // elsewhere (Xbox A, PlayStation cross, the GameCube pad's big A). This is the launcher's own rule: the game
        // keeps every button where a Switch controller has it (runtime/input_map.c input_pad_layout_pick), so there
        // an Xbox pad confirms with B. A pad SDL knows no labels of goes by its model.
        let nintendo = if labels.iter().any(|l| !l.is_empty()) {
            labels[1] == "a"
        } else {
            matches!(kind, "switch_pro" | "joycon_left" | "joycon_right" | "joycon_pair") || vid == NINTENDO_VID
        };
        // Right and left paddle 1: SDL's buttons 16 and 17.
        let has_paddles = (api.SDL_GamepadHasButton)(h, 16) || (api.SDL_GamepadHasButton)(h, 17);
        let info = PadInfo {
            id,
            guid,
            name,
            kind,
            gen2,
            has_gyro,
            has_accel,
            has_rumble: prop(props, "SDL.joystick.cap.rumble"),
            has_trigger_rumble: prop(props, "SDL.joystick.cap.trigger_rumble"),
            has_led: prop(props, "SDL.joystick.cap.rgb_led") || prop(props, "SDL.joystick.cap.player_led"),
            has_paddles,
            labels,
            battery: (power >= 1 && pct >= 0).then_some(pct),
            wired,
        };
        (info, nintendo)
    }
}

fn run(api: Api, rx: Receiver<Req>, on_change: impl Fn(Vec<PadInfo>), on_nav: impl Fn(&'static str, bool),
       on_active: impl Fn(u32), set_reading: impl Fn(bool), nintendo: Option<crate::nintendo::Nintendo>) {
    let mut active = init(&api);
    let mut sound = false;   // SDL's sound is up: from the first look at the Audio page, until SDL_Quit
    set_reading(active);
    if active && let Some(bridge) = &nintendo { bridge.start(); }
    let mut open: Vec<Open> = Vec::new();
    let mut last_scan = Instant::now() - Duration::from_secs(10);
    let mut held: HashMap<&'static str, bool> = HashMap::new();
    let mut published: Vec<PadInfo> = Vec::new();

    loop {
        match rx.recv_timeout(Duration::from_millis(8)) {
            Ok(Req::List(t)) => {
                let _ = t.send(open.iter().map(|o| o.info.clone()).collect());
            }
            Ok(Req::State(id, t)) => {
                let st = open.iter().find(|o| o.info.id == id).map(|o| read_state(&api, o));
                let _ = t.send(st);
            }
            Ok(Req::Rumble(id, low, high, ms, t)) => {
                let ok = open.iter().find(|o| o.info.id == id).is_some_and(|o| {
                    let s = |v: f32| (v.clamp(0.0, 1.0) * 65535.0) as u16;
                    // SAFETY: open handle owned by this thread.
                    unsafe { (api.SDL_RumbleGamepad)(o.handle, s(low), s(high), ms) }
                });
                let _ = t.send(ok);
            }
            Ok(Req::Outputs(t)) => {
                // SAFETY: SDL's sound subsystem on the SDL thread; it opens no device.
                sound = sound || unsafe { (api.SDL_InitSubSystem)(SDL_INIT_AUDIO) };
                let _ = t.send(sound.then(|| outputs(&api)));
            }
            Ok(Req::Suspend(on, done)) => {
                let mut handoff = None;
                if on && active {
                    for o in open.drain(..) {
                        // SAFETY: closing handles we opened.
                        unsafe { (api.SDL_CloseGamepad)(o.handle) };
                    }
                    if let Some(bridge) = &nintendo {
                        handoff = bridge.lend();
                        if handoff.is_none() { bridge.stop(); }
                    }
                    // SAFETY: shuts SDL down on the thread that initialised it.
                    unsafe { (api.SDL_Quit)() };
                    active = false;
                    sound = false;
                    published.clear();
                    on_change(Vec::new());
                } else if !on && !active {
                    active = init(&api);
                    // While the game has them the flag stays as it was, so the window's own reading does not start then.
                    set_reading(active);
                    if active && let Some(bridge) = &nintendo { bridge.start(); }
                    last_scan = Instant::now() - Duration::from_secs(10);
                }
                let _ = done.send(handoff);
            }
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
        }
        if !active {
            continue;
        }
        if let Some(bridge) = &nintendo { bridge.tick(); }
        // SAFETY: SDL event pump and gamepad update on the SDL thread.
        unsafe {
            (api.SDL_PumpEvents)();
            (api.SDL_UpdateGamepads)();
        }
        if last_scan.elapsed() > Duration::from_millis(500) {
            last_scan = Instant::now();
            rescan(&api, &mut open);
            let now: Vec<PadInfo> = open.iter().map(|o| o.info.clone()).collect();
            if now != published {
                published = now.clone();
                on_change(now);
            }
        }
        // Logical launcher buttons: any controller can drive the interface.
        let mut pressed: HashMap<&'static str, bool> = HashMap::new();
        for o in open.iter_mut() {
            let h = o.handle;
            let b = |i: c_int| unsafe { (api.SDL_GetGamepadButton)(h, i) };
            let a = |i: c_int| unsafe { (api.SDL_GetGamepadAxis)(h, i) } as f32 / 32767.0;
            let used = (0..=20).any(&b) || (0..4).any(|i| a(i).abs() > 0.6) || a(4) > 0.5 || a(5) > 0.5;
            if used && !o.used {
                on_active(o.info.id);
            }
            o.used = used;
            let (confirm, back) = if o.nintendo { (1, 0) } else { (0, 1) };
            for (name, on) in [
                ("up", b(11) || a(1) < -0.6),
                ("down", b(12) || a(1) > 0.6),
                ("left", b(13) || a(0) < -0.6),
                ("right", b(14) || a(0) > 0.6),
                ("a", b(confirm)),
                ("b", b(back)),
                ("lb", b(9)),
                ("rb", b(10)),
                ("start", b(6)),
            ] {
                *pressed.entry(name).or_default() |= on;
            }
        }
        for name in ["up", "down", "left", "right", "a", "b", "lb", "rb", "start"] {
            let now = pressed.get(name).copied().unwrap_or(false);
            if held.get(name).copied().unwrap_or(false) != now {
                held.insert(name, now);
                on_nav(name, now);
            }
        }
    }
    if let Some(bridge) = &nintendo { bridge.stop(); }
    for o in open { unsafe { (api.SDL_CloseGamepad)(o.handle); } }
    if active || sound { unsafe { (api.SDL_Quit)(); } }
}

/// The names of the sound outputs, as the game makes them (runtime/audio_device.h audio_outputs; change both together): in
/// the order of SDL's ids, without spaces around them, the second of a name as "name (2)".
fn output_names(mut found: Vec<(u32, String)>) -> Vec<String> {
    found.sort_by_key(|(id, _)| *id);
    let mut bases: Vec<String> = Vec::new();
    let mut names = Vec::new();
    for (_, name) in found {
        let base = name.trim_matches(' ').to_string();
        if base.is_empty() {
            continue;
        }
        let nth = 1 + bases.iter().filter(|b| **b == base).count();
        names.push(if nth > 1 { format!("{base} ({nth})") } else { base.clone() });
        bases.push(base);
    }
    names
}

fn outputs(api: &Api) -> Vec<String> {
    let mut count: c_int = 0;
    // SAFETY: SDL returns an array of `count` ids that we free with SDL_free, and names that are copied at once.
    unsafe {
        let ids = (api.SDL_GetAudioPlaybackDevices)(&mut count);
        if ids.is_null() {
            return Vec::new();
        }
        let found = std::slice::from_raw_parts(ids, count.max(0) as usize).iter().filter_map(|id| {
            let name = (api.SDL_GetAudioDeviceName)(*id);
            (!name.is_null()).then(|| (*id, CStr::from_ptr(name).to_string_lossy().into_owned()))
        }).collect();
        (api.SDL_free)(ids as *mut c_void);
        output_names(found)
    }
}

fn rescan(api: &Api, open: &mut Vec<Open>) {
    let mut count: c_int = 0;
    // SAFETY: SDL returns an array of `count` ids that we free with SDL_free.
    let ids: Vec<u32> = unsafe {
        let p = (api.SDL_GetGamepads)(&mut count);
        if p.is_null() {
            Vec::new()
        } else {
            let v = std::slice::from_raw_parts(p, count.max(0) as usize).to_vec();
            (api.SDL_free)(p as *mut c_void);
            v
        }
    };
    open.retain(|o| {
        let keep = ids.contains(&o.info.id);
        if !keep {
            // SAFETY: closing a handle we opened.
            unsafe { (api.SDL_CloseGamepad)(o.handle) };
        }
        keep
    });
    for id in ids {
        if open.iter().any(|o| o.info.id == id) {
            continue;
        }
        // SAFETY: opening a gamepad SDL just listed.
        let h = unsafe { (api.SDL_OpenGamepad)(id) };
        if !h.is_null() {
            let (info, nintendo) = describe(api, id, h);
            open.push(Open { handle: h, info, nintendo, used: false });
        }
    }
    // Battery levels change slowly; refresh them with each scan.
    for o in open.iter_mut() {
        let mut pct: c_int = -1;
        // SAFETY: open handle.
        let power = unsafe { (api.SDL_GetGamepadPowerInfo)(o.handle, &mut pct) };
        o.info.battery = (power >= 1 && pct >= 0).then_some(pct);
    }
}

fn read_state(api: &Api, o: &Open) -> PadState {
    let h = o.handle;
    // SAFETY: open handle; sensor reads fill exactly 3 floats.
    unsafe {
        let buttons = BUTTONS.iter().map(|(n, i)| (*n, (api.SDL_GetGamepadButton)(h, *i))).collect();
        let axes = AXES.iter().map(|(n, i)| (*n, (api.SDL_GetGamepadAxis)(h, *i) as f32 / 32767.0)).collect();
        let mut v = [0f32; 3];
        let gyro = (o.info.has_gyro && (api.SDL_GetGamepadSensorData)(h, SENSOR_GYRO, v.as_mut_ptr(), 3)).then_some(v);
        PadState { buttons, axes, gyro }
    }
}

/// Where SDL3 can be found: the engine bundle's deps, next to the program, then the system.
pub fn sdl_candidates(engine: Option<&std::path::Path>, exe_dir: &std::path::Path) -> Vec<PathBuf> {
    let name = if cfg!(windows) { "SDL3.dll" } else { "libSDL3.so.0" };
    let mut v = Vec::new();
    if let Some(e) = engine {
        v.push(e.join("deps").join("bin").join(name));
        v.push(e.join("deps").join("lib").join(name));
    }
    v.push(exe_dir.join(name));
    if cfg!(unix) {
        v.push(PathBuf::from(name));
    }
    v
}

#[cfg(test)]
mod tests {
    use super::{kind_of, output_names};

    /// The cases of tests/hwaoi/audout_fixture.c test_chosen_device: both sides have one name for an output.
    #[test]
    fn sound_outputs_have_the_names_the_game_gives_them() {
        let found = [(18, " Headset "), (10, "Speakers"), (14, "Headset"), (22, "  ")];
        assert_eq!(output_names(found.map(|(id, n)| (id, n.to_string())).to_vec()), ["Speakers", "Headset", "Headset (2)"]);
    }

    /// With AOD_TEST_ENGINE=<a staged engine bundle>: what the Audio page shows on this PC, also while the game has the
    /// controllers and after they came back.
    #[test]
    #[ignore]
    fn the_sound_outputs_of_this_pc() {
        let engine = std::path::PathBuf::from(std::env::var("AOD_TEST_ENGINE").expect("AOD_TEST_ENGINE"));
        let pads = super::Gamepads::start(super::sdl_candidates(Some(&engine), &engine), None, |_| (), |_, _| (), |_| (), |_| ()).expect("SDL");
        let first = pads.outputs().expect("SDL's sound");
        println!("{first:#?}");
        pads.suspend(true);
        assert_eq!(pads.outputs().as_ref(), Some(&first), "while the game runs");
        pads.suspend(false);
        assert_eq!(pads.outputs(), Some(first), "after it");
    }

    /// SDL's types 7 to 11 are Nintendo's; 12 is Steam's, neither one of those nor unknown
    /// (engine/source/tests/hwaoi/test_controls_mirror.py compares the kinds with the game's).
    #[test]
    fn every_sdl_type_has_its_kind() {
        let kinds: Vec<_> = (0..=13).map(kind_of).collect();
        assert_eq!(kinds, [
            "unknown", "standard", "xbox360", "xboxone", "ps3", "ps4", "ps5", "switch_pro",
            "joycon_left", "joycon_right", "joycon_pair", "gamecube", "steam", "unknown",
        ]);
    }
}
