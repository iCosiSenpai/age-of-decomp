// Backend calls. Inside Tauri they go to the Rust commands in src-tauri/src/lib.rs; in a plain browser (`pnpm dev`,
// `?demo=1`) they return sample data so the interface can be reviewed without the game or the engine.

import type {
  DiskInfo,
  DlssStatus,
  Folders,
  MovePlan,
  NvidiaFile,
  LauncherState,
  NupReport,
  Pad,
  PadState,
  PlayState,
  PrepareEvent,
  SettingValues,
  SystemInfo,
  UiPrefs,
  UpdateInfo,
} from './types';

type Unlisten = () => void;

export const isTauri = typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;

async function invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  if (!isTauri) return (await import('./demo')).demo(cmd, args) as Promise<T>;
  const { invoke } = await import('@tauri-apps/api/core');
  return invoke<T>(cmd, args);
}

async function listen<T>(event: string, cb: (payload: T) => void): Promise<Unlisten> {
  if (!isTauri) return (await import('./demo')).demoListen(event, (p) => cb(p as T));
  const { listen } = await import('@tauri-apps/api/event');
  return listen<T>(event, (e) => cb(e.payload));
}

/** The build's seven stages, in the order and numbering of prepare.rs (`stage_of`, `STAGE_TEXT`). */
export const PREPARE_STAGES = [
  { id: 'check', label: 'Check the game files' },
  { id: 'exefs', label: 'Extract the game code' },
  { id: 'romfs', label: 'Prepare the game resources' },
  { id: 'dlc', label: 'Install DLC' },
  { id: 'generate', label: 'Translate the ARM64 code to C' },
  { id: 'compile', label: 'Compile for your PC' },
  { id: 'finish', label: 'Shaders and settings' },
] as const;

export const api = {
  checkUpdates: () => invoke<UpdateInfo>('check_updates'),
  installUpdate: () => invoke<void>('install_update'),
  onUpdateProgress: (cb: (fraction: number) => void) => listen<number>('update-progress', cb),
  state: () => invoke<LauncherState>('get_state'),
  setUi: (patch: Partial<UiPrefs>) => invoke<LauncherState>('set_ui', { patch }),
  setDiagnostics: (enabled: boolean) => invoke<LauncherState>('set_diagnostics', { enabled }),
  systemInfo: () => invoke<SystemInfo>('system_info'),
  diskInfo: (path: string) => invoke<DiskInfo>('disk_info', { path }),
  findNups: () => invoke<string[]>('find_nups'),
  pickFile: async (title: string): Promise<string | null> => {
    if (!isTauri) return 'D:\\Games\\Hyrule_Warriors_Age_of_Imprisonment.nup';
    const { open } = await import('@tauri-apps/plugin-dialog');
    const r = await open({ title, multiple: false, directory: false, filters: [{ name: 'NUP', extensions: ['nup'] }] });
    return typeof r === 'string' ? r : null;
  },
  pickFolder: async (title: string): Promise<string | null> => {
    if (!isTauri) return 'D:\\Games\\Age of Decomp';
    const { open } = await import('@tauri-apps/plugin-dialog');
    const r = await open({ title, multiple: false, directory: true });
    return typeof r === 'string' ? r : null;
  },
  inspectNup: (path: string, update: string | null) => invoke<NupReport>('inspect_nup', { path, update }),
  setGame: (nup: string, update: string | null, dlc: string | null, output: string) =>
    invoke<LauncherState>('set_game', { nup, update, dlc, output }),
  startPrepare: () => invoke<void>('start_prepare'),
  cancelPrepare: () => invoke<void>('cancel_prepare'),
  onPrepare: (cb: (e: PrepareEvent) => void) => listen<PrepareEvent>('prepare', cb),
  settings: () => invoke<SettingValues>('get_settings'),
  setSetting: (key: string, value: string) => invoke<SettingValues>('set_setting', { key, value }),
  resetSettings: (keys: string[]) => invoke<SettingValues>('reset_settings', { keys }),
  pads: () => invoke<Pad[]>('list_pads'),
  audioOutputs: () => invoke<string[] | null>('audio_outputs'),
  onPads: (cb: (pads: Pad[]) => void) => listen<Pad[]>('pads', cb),
  /** The id of a pad, each time the player starts using it. */
  onPadActive: (cb: (id: number) => void) => listen<number>('pad-active', cb),
  /** Whether the backend reads the controllers now (`LauncherState.controllers`), each time it changes. */
  onPadsReading: (cb: (reading: boolean) => void) => listen<boolean>('pads-reading', cb),
  padState: (id: number) => invoke<PadState | null>('pad_state', { id }),
  rumble: (id: number, low: number, high: number, ms: number) => invoke<boolean>('pad_rumble', { id, low, high, ms }),
  play: () => invoke<void>('play'),
  stopGame: () => invoke<void>('stop_game'),
  onGame: (cb: (play: PlayState) => void) => listen<PlayState>('game', cb),
  openFolder: (kind: 'game' | 'saves' | 'logs' | 'mods' | 'data' | 'kept') => invoke<void>('open_folder', { kind }),
  licenses: () => invoke<string>('licenses'),
  dlssStatus: () => invoke<DlssStatus>('dlss_status'),
  dlssDownload: (kind: NvidiaFile = 'dlss') => invoke<DlssStatus>('dlss_download', { kind }),
  onDlssProgress: (cb: (fraction: number) => void) => listen<number>('dlss-progress', cb),
  onFgProgress: (cb: (fraction: number) => void) => listen<number>('fg-progress', cb),
  dlssPick: (path: string, kind: NvidiaFile = 'dlss') => invoke<DlssStatus>('dlss_pick', { path, kind }),
  openLink: (which: 'github' | 'discord' | 'sponsor' | 'release' | 'dlss-license') => invoke<void>('open_link', { which }),
  folders: () => invoke<Folders>('folders'),
  movePlan: (to: string) => invoke<MovePlan>('move_plan', { to }),
  /** The old folder when it could not be removed whole. */
  moveGame: (to: string) => invoke<string | null>('move_game', { to }),
  onMoveProgress: (cb: (fraction: number) => void) => listen<number>('move-progress', cb),
  setPortable: (on: boolean) => invoke<void>('set_portable', { on }),
  pickDlssFile: async (title: string, kind: NvidiaFile = 'dlss'): Promise<string | null> => {
    if (!isTauri) return kind === 'fg' ? 'D:\\Games\\Some game\\nvngx_dlssg.dll' : 'D:\\Games\\Some game\\nvngx_dlss.dll';
    const { open } = await import('@tauri-apps/plugin-dialog');
    const r = await open({ title, multiple: false, directory: false, filters: [{ name: 'NVIDIA DLSS', extensions: ['dll'] }] });
    return typeof r === 'string' ? r : null;
  },
  windowAction: async (action: 'minimize' | 'maximize' | 'close') => {
    if (!isTauri) return;
    const { getCurrentWindow } = await import('@tauri-apps/api/window');
    const w = getCurrentWindow();
    if (action === 'minimize') await w.minimize();
    else if (action === 'maximize') await w.toggleMaximize();
    else await w.close();
  },
};
