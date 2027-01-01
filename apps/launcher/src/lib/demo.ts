// Sample answers of the backend for the browser preview (`pnpm dev`, see api.ts). api.ts imports this module only outside
// Tauri, so it is a chunk of its own that the desktop program never loads or parses.

import { PREPARE_STAGES } from './api';
import type {
  DiskInfo,
  DlssStatus,
  Folders,
  GameEnd,
  LauncherState,
  MovePlan,
  NupReport,
  Pad,
  PadState,
  PlayState,
  PrepareEvent,
  SettingValues,
  SystemInfo,
  UiLanguage,
} from './types';

const demoListeners: Record<string, (payload: unknown) => void> = {};
// In the browser preview a backend event can be sent by hand: `__aodDemo.emit('pad-active', 2)`.
if (typeof window !== 'undefined') {
  (window as unknown as { __aodDemo: unknown }).__aodDemo = { emit: (event: string, payload: unknown) => demoListeners[event]?.(payload) };
}

/** The listener of one backend event in the preview; the answer takes it away again. */
export function demoListen(event: string, cb: (payload: unknown) => void): () => void {
  demoListeners[event] = cb;
  return () => delete demoListeners[event];
}
const params = typeof location !== 'undefined' ? new URLSearchParams(location.search) : new URLSearchParams();
const demoBuilt = !['0', 'stale', 'part'].includes(params.get('built') ?? '');

const demoState: LauncherState = {
  version: '0.4.2',
  engine_dir: 'C:\\Games\\AgeOfDecomp\\engine',
  data_dir: 'C:\\Users\\Player\\AppData\\Local\\AgeOfDecomp',
  game: {
    nup: demoBuilt ? 'D:\\Games\\Hyrule_Warriors_Age_of_Imprisonment.nup' : null,
    update_nup: null,
    dlc_nup: null,
    output: 'D:\\Games\\Age of Decomp',
    // `?built=0` not set up yet, `?built=stale` a rebuild is needed, `?built=part` the build was stopped.
    status: params.get('built') === 'stale' ? 'stale' : params.get('built') === 'part' ? 'incomplete' : demoBuilt ? 'complete' : 'none',
    // `?nup=gone`: the game file is not where it was; `?engine=new`: the engine was updated since the build (0.4.5's).
    nup_present: params.get('nup') !== 'gone',
    engine_changed: demoBuilt && params.get('engine') === 'new',
    unknown_settings: demoBuilt && params.get('engine') === 'new' ? ['exclusive_fullscreen', 'coop_60', 'coop_enemies', 'cheat_materials', 'cheat_exp', 'battle_a'] : [],
  },
  ui: { language: (params.get('lang') as UiLanguage | null) ?? 'auto', close_on_play: false, check_updates: true, jobs: 0 },
  system_locale: { language: 'it', country: 'IT' },
  recomplauncher: params.has('rl'),   // ?rl: opened by RecompLauncher
  portable: params.get('portable') === 'on',
  steam_deck: params.has('deck'),   // ?deck: on a Steam Deck
  deck_defaults: { fullscreen: '1', window_size: '1280x800', output_res: '1280x720', render_scale: 'game', vk_present: 'fifo' },
  diagnostics_available: false,
  diagnostics: null,
  hdr_screen: params.get('hdr') !== '0',   // ?hdr=0: a PC with no HDR screen turned on
  controllers: false,   // the browser preview reads pads through the WebView's Gamepad API
  // ?update=failed: the update this start comes from was not installed
  update_failed: params.get('update') === 'failed' ? 'Windows kept a file of Age of Decomp open, so the update was not installed. Nothing has changed. Close the game and any other window of Age of Decomp, then try again.' : null,
  play: { running: false, fetching: null, note: null, opened: false, settings: null, end: null },
};

/** `?end=` for a game that ends another way than by being closed: crash, fatal, refused; `?end=never`: it never opens a
 *  window; `?fsr`: AMD's files are fetched first. */
const ENDS: Record<string, GameEnd> = {
  crash: { text: 'The game crashed.', code: '0xC0000005', fatal: null, next: 'logs', stopped: false },
  fatal: { text: 'The game stopped on an error.', code: '70', fatal: 'FATAL: resolution: HWAoI display patch page unavailable', next: 'logs', stopped: false },
  refused: { text: 'Your game file cannot be read (not a NUP package (wrong header)): D:\\Games\\game (1).nup. Put it back where it was, or set up again.', code: null, fatal: null, next: 'setup', stopped: false },
};
let demoStopped = false;
async function demoPlay() {
  const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
  const tell = (play: Partial<PlayState>) => demoListeners['game']?.(Object.assign(demoState.play, play));
  const over = (end: GameEnd | null) => {
    demoListeners['pads']?.(demoPads);
    tell({ running: false, fetching: null, note: null, opened: false, settings: null, end });
  };
  const kind = params.get('end') ?? '';
  demoStopped = false;
  tell({ running: true, end: null });
  if (params.has('fsr')) for (let i = 0; i <= 10; i++) { tell({ fetching: i / 10 }); await wait(200); }
  if (kind === 'refused') return over(ENDS.refused);
  demoListeners['pads']?.([]);   // the game has them
  tell({ fetching: null, settings: { ...demoSettings }, note: params.get('fsr') === 'failed' ? "AMD's FSR files could not be downloaded: the game starts without FSR." : null });
  while (kind === 'never' && !demoStopped) await wait(100);
  if (demoStopped) return over({ text: 'You stopped the game.', code: null, fatal: null, next: 'logs', stopped: true });
  await wait(1500);
  tell({ opened: true });
  await wait(Number(params.get('playfor') ?? 4) * 1000);
  over(ENDS[kind] ?? null);
}

let demoSettings: SettingValues = { fps_limit: '60' };
if (params.get('gpu') === 'weak') demoSettings.gpu_name = 'Intel(R) UHD Graphics';
if (params.get('gpu') === 'gone') demoSettings.gpu_name = 'NVIDIA GeForce RTX 4090';
if (params.has('gpu_index')) demoSettings.gpu_index = params.get('gpu_index') ?? '';

const demoPads: Pad[] = [
  { id: 1, guid: '050000007e0500006920000001000000', name: 'Nintendo Switch 2 Pro Controller', type: 'switch_pro', gen2: true,
    has_gyro: true, has_accel: true, has_rumble: true, has_trigger_rumble: false, has_led: true, has_paddles: true,
    labels: ['b', 'a', 'y', 'x'], battery: 80, wired: false },
  { id: 2, guid: '030000004c050000e60c000000000000', name: 'DualSense Wireless Controller', type: 'ps5', gen2: false,
    has_gyro: true, has_accel: true, has_rumble: true, has_trigger_rumble: false, has_led: true, has_paddles: false,
    labels: ['cross', 'circle', 'square', 'triangle'], battery: 55, wired: true },
  { id: 3, guid: '030000005e040000120b000000000000', name: 'Xbox Series X Controller', type: 'xboxone', gen2: false,
    has_gyro: false, has_accel: false, has_rumble: true, has_trigger_rumble: true, has_led: false, has_paddles: false,
    labels: ['a', 'b', 'x', 'y'], battery: null, wired: true },
];

export async function demo(cmd: string, args?: Record<string, unknown>): Promise<unknown> {
  if (cmd === 'check_updates') return { current: '0.4.2', latest: params.has('rl') ? null : params.has('update') ? 'v0.4.3' : 'v0.4.2',
    newer: params.has('update') && !params.has('rl'), available: params.has('update') && !params.has('rl') && params.get('update') !== 'linux' };   // ?update=linux: it is not installed from here
  if (cmd === 'install_update') throw new Error('Update installation is available in the desktop compiler.');
  await new Promise((r) => setTimeout(r, 120));
  switch (cmd) {
    case 'get_state':
      // ?startfail: the launcher's first read fails, as when its settings folder cannot be read
      if (params.has('startfail')) throw new Error('Access is denied. (os error 5)');
      return structuredClone(demoState);
    case 'set_ui':
      Object.assign(demoState.ui, args?.patch);
      return structuredClone(demoState);
    case 'system_info':
      return {
        cpu: 'Intel Core Ultra 7 265K', threads: 20, avx2: true, ram_gb: 63.3,
        // ?gpu=weak: the chosen card cannot run the game; ?gpu=gone: it is not in the PC now; ?gpu=none: none can
        gpus: [
          { index: 0, name: 'Intel(R) UHD Graphics', label: 'Intel(R) UHD Graphics', vendor: 'Intel', rank: 2, missing: 'shaderStorageImageReadWithoutFormat' },
          { index: 1, name: 'NVIDIA GeForce RTX 3050 Ti Laptop GPU', label: 'NVIDIA GeForce RTX 3050 Ti Laptop GPU', vendor: 'NVIDIA', rank: 3, missing: null },
          { index: 2, name: 'Intel(R) Arc(TM) A370M Graphics', label: 'Intel(R) Arc(TM) A370M Graphics', vendor: 'Intel', rank: 3, missing: null },
        ].slice(0, params.get('gpu') === 'none' ? 1 : 3),
      } satisfies SystemInfo;
    case 'disk_info':
      // ?free=10: that many GB; ?free=unknown: the system does not say; ?taken: other things are in the folder
      return {
        path: String(args?.path ?? ''), total_gb: params.get('free') === 'unknown' ? null : 239, need_gb: demoState.game.status === 'none' ? 20 : 2,
        free_gb: params.get('free') === 'unknown' ? null : Number(params.get('free') ?? 106.2), taken: params.has('taken'),
      } satisfies DiskInfo;
    case 'find_nups':
      return ['D:\\Games\\Hyrule_Warriors_Age_of_Imprisonment.nup'];
    case 'inspect_nup':
      return {
        ok: true, title_id: '04003F40232DE000', versions: [0, 196608], has_base: true, has_update: true, addons: 0,
        build_id: '659cb288b5c5b2b49853add616c0d5bf4ea4e1ba', romfs_files: 2153, romfs_bytes: 46030886148,
        steps: [
          { id: 'title', ok: true, detail: 'Hyrule Warriors: Age of Imprisonment (04003F40232DE000)' },
          { id: 'version', ok: true, detail: 'update NCM 196608' },
          { id: 'base', ok: true, detail: 'base game present' },
          { id: 'exefs', ok: true, detail: '5 modules match' },
          { id: 'romfs', ok: true, detail: '2153 files, 42.9 GiB' },
          { id: 'end', ok: true, detail: 'the last file of the copy is right (377 MB)' },
        ],
      } satisfies NupReport;
    case 'set_game':
      // ?savefail: the launcher cannot write its settings
      if (params.has('savefail')) throw new Error('Access is denied. (os error 5)');
      demoState.game.nup = String(args?.nup);
      demoState.game.output = String(args?.output);
      return structuredClone(demoState);
    case 'start_prepare':
      demoPrepare();
      return;
    case 'cancel_prepare':
      demoCancelled = true;
      return;
    case 'get_settings':
      return { ...demoSettings };
    case 'set_setting':
      demoSettings = { ...demoSettings, [String(args?.key)]: String(args?.value) };
      return { ...demoSettings };
    case 'reset_settings':
      for (const k of (args?.keys as string[]) ?? []) delete demoSettings[k];
      return { ...demoSettings };
    case 'list_pads':
      return demoPads;
    case 'audio_outputs':   // ?sound=none: SDL cannot say
      return params.get('sound') === 'none' ? null : ['Speakers (Realtek(R) Audio)', 'Headphones (Wireless Headset)', 'LG ULTRAGEAR (NVIDIA High Definition Audio)'];
    case 'pad_state': {
      const t = Date.now() / 600;
      return {
        buttons: { south: Math.sin(t) > 0.6, east: false, west: false, north: Math.cos(t) > 0.8, left_shoulder: false,
          right_shoulder: false, back: false, start: false, guide: false, left_stick: false, right_stick: false,
          dpad_up: false, dpad_down: false, dpad_left: false, dpad_right: false },
        axes: { leftx: Math.sin(t) * 0.7, lefty: Math.cos(t) * 0.7, rightx: 0, righty: 0, left_trigger: 0.2, right_trigger: 0.8 },
        gyro: [Math.sin(t) * 0.5, 0, 0],
      } satisfies PadState;
    }
    case 'pad_rumble':
      return true;
    case 'play':
      void demoPlay();
      return;
    case 'stop_game':
      demoStopped = true;
      return;
    case 'licenses':
      return 'Age of Decomp — GPL-3.0-or-later (demo)';
    case 'dlss_status':
      return { ...demoDlss };
    case 'dlss_download':
      for (let i = 1; i <= 10; i++) {
        await new Promise((r) => setTimeout(r, 150));
        demoListeners[args?.kind === 'fg' ? 'fg-progress' : 'dlss-progress']?.(i / 10);
      }
      if (args?.kind === 'fg') demoDlss.fg_ready = true;
      else demoDlss.ready = true;
      return { ...demoDlss };
    case 'dlss_pick':
      if (args?.kind === 'fg') demoDlss.fg_ready = true;
      else demoDlss.ready = true;
      return { ...demoDlss };
    case 'open_link':
      if (params.has('nolink')) throw new Error('xdg-open: No such file or directory (os error 2)');   // ?nolink: no browser
      return;
    case 'folders':
      await new Promise((r) => setTimeout(r, 600));
      return structuredClone(demoFolders());
    case 'move_plan': {
      // ?move=same: on the same drive; ?move=full: too little room; ?move=fail: the copy stops half way
      if (params.get('move') === 'full') throw 'The game needs 21.4 GB on that drive, and only 9.8 GB are free there';
      return { to: String(args?.to), copy: params.get('move') !== 'same', bytes: 21.1 * 2 ** 30 } satisfies MovePlan;
    }
    case 'move_game':
      demoStopped = false;
      for (let i = 0; i <= 100 && params.get('move') !== 'same'; i++) {
        await new Promise((r) => setTimeout(r, 60));
        demoListeners['move-progress']?.(i / 100);
        if (demoStopped) throw 'cancelled';
        if (i === 40 && params.get('move') === 'fail') throw 'The game could not be copied to that folder (There is not enough space on the disk. (os error 112)). It is still in its old one and plays from there.';
      }
      const old = demoState.game.output;
      demoState.game.output = String(args?.to);
      return params.get('move') === 'left' ? old : null;   // ?move=left: something keeps the old folder
    case 'set_portable':
      demoPortable = !!args?.on;
      return;
    default:
      return null;
  }
}

let demoCancelled = false;
// ?portable=on: switched on; ?portable=no: the program's folder cannot be written to
let demoPortable = demoState.portable;
function demoFolders(): Folders {
  const { output, status } = demoState.game;
  const built = status !== 'none';
  return {
    game: { path: output, bytes: built ? 21.1 * 2 ** 30 : null },
    saves: { path: `${output}\\work\\saves\\hwaoi196608`, bytes: built ? 38.4 * 2 ** 20 : null },
    data: { path: demoPortable ? 'C:\\Games\\AgeOfDecomp\\data' : demoState.data_dir, bytes: 61 * 2 ** 20 },
    portable: demoState.recomplauncher ? null : { on: demoPortable, possible: params.get('portable') !== 'no' },
  };
}
// `?dlss=none` previews a PC without an RTX card, `?dlss=old` one whose RTX card is too old for frame generation,
// `?dlss=ready` one with the files already there.
const demoDlss: DlssStatus = {
  ready: params.get('dlss') === 'ready',
  fg_ready: params.get('dlss') === 'ready',
  supported: params.get('dlss') !== 'linux',   // ?dlss=linux
  rtx: params.get('dlss') !== 'none',
  fg_card: params.get('dlss') !== 'none' && params.get('dlss') !== 'old',
};
function demoPrepare() {
  demoCancelled = false;
  const emit = (e: PrepareEvent) => demoListeners['prepare']?.(e);
  const total = 140;
  let i = 0;
  const tick = () => {
    if (demoCancelled) {
      emit({ kind: 'cancelled' });
      return;
    }
    const fraction = i / total;
    const stage = Math.min(PREPARE_STAGES.length, 1 + Math.floor(fraction * PREPARE_STAGES.length));
    emit({ kind: 'progress', stage, fraction, text: PREPARE_STAGES[stage - 1].label, elapsed_s: i * 8, eta_s: (total - i) * 8 });
    if (i % 7 === 0) emit({ kind: 'log', line: `[demo] step ${i}: ${PREPARE_STAGES[stage - 1].label}` });
    if (i++ >= total) {
      if (params.get('prepare') === 'saves') {   // ?prepare=saves: built, the saves set aside could not go back
        emit({ kind: 'error', code: 'saves-not-back', path: 'D:\\Games\\Age of Decomp\\game.kept', text: 'saves-not-back' });
        return;
      }
      if (params.get('prepare') === 'copy') {   // ?prepare=copy: the .nup's end is missing
        emit({ kind: 'error', code: 'copy-damaged', missing_mb: 214, text: 'copy-damaged' });
        return;
      }
      emit({ kind: 'done', fraction: 1 });
      demoState.game.status = 'complete';
      return;
    }
    setTimeout(tick, 90);
  };
  tick();
}
