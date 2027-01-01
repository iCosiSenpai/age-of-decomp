export type PageId =
  | 'home'
  | 'setup'
  | 'display'
  | 'picture'
  | 'game'
  | 'audio'
  | 'controls'
  | 'performance'
  | 'diagnostics'
  | 'system';

export type UiLanguage = 'auto' | 'en' | 'it' | 'ru' | 'zh';
export type BuildStatus = 'none' | 'incomplete' | 'stale' | 'complete';

export interface CheckStep {
  id: string;
  ok: boolean;
  detail: string;
}

/** aod-nup profile::Report */
export interface NupReport {
  ok: boolean;
  title_id: string;
  versions: number[];
  has_base: boolean;
  has_update: boolean;
  addons: number;
  build_id: string | null;
  romfs_files: number;
  romfs_bytes: number;
  steps: CheckStep[];
}

export interface GpuInfo {
  index: number; // its place in the launcher's own Vulkan list: only for a gpu_index an older version saved
  name: string;
  label: string; // the name the settings keep (gpu_name): the second card of the same name is "name (2)"
  vendor: string;
  rank: number; // 3 a dedicated card, 2 an integrated one, 1 anything else
  missing: string | null; // what the game needs and the card's driver lacks; null when it can run the game
}

export interface SystemInfo {
  cpu: string;
  threads: number;
  avx2: boolean;
  ram_gb: number;
  gpus: GpuInfo[];
}

export interface DiskInfo {
  path: string;
  free_gb: number | null; // null: the system does not say
  total_gb: number | null;
  need_gb: number; // what a setup in this folder needs: little where the game is built already
  taken: boolean; // other things are in it: no game can be built there
}

export interface GameState {
  nup: string | null;
  update_nup: string | null;
  dlc_nup: string | null;
  output: string;
  status: BuildStatus;
  nup_present: boolean;
  /** The engine in this launcher is not the one the game was built with: a rebuild is offered, the build still plays. */
  engine_changed: boolean;
  /** With engine_changed: the settings that game does not know yet (config.rs unknown_settings). */
  unknown_settings: string[];
}

export interface UiPrefs {
  language: UiLanguage;
  close_on_play: boolean;
  check_updates: boolean;
  jobs: number;
}

/** NVIDIA's own files in the standalone compiler (src-tauri/src/dlss.rs): the DLSS file for NVIDIA DLSS (`ready`) and
 *  the frame generation file (`fg_ready`). */
export interface DlssStatus {
  ready: boolean;
  fg_ready: boolean;
  /** The game uses DLSS and frame generation on this system: only on Windows. */
  supported: boolean;
  rtx: boolean;
  /** One of this PC's cards is of a series frame generation runs on (RTX 40 and later). */
  fg_card: boolean;
}

/** Which of NVIDIA's two files: DLSS itself, or frame generation. */
export type NvidiaFile = 'dlss' | 'fg';

export interface UpdateInfo {
  current: string;
  latest: string | null;
  /** `latest` is newer than this version. */
  newer: boolean;
  /** ... and this launcher can install it. */
  available: boolean;
}

export interface Folder {
  path: string;
  bytes: number | null; // null: there is no such folder yet
}

/** The System page's folders (src-tauri/src/folders.rs). */
export interface Folders {
  game: Folder;
  saves: Folder;
  data: Folder;
  /** null: something else says where the launcher's data is (RecompLauncher). */
  portable: { on: boolean; possible: boolean } | null;
}

/** What moving the game to `to` takes. */
export interface MovePlan {
  to: string;
  copy: boolean; // another drive: every file is copied
  bytes: number;
}

export interface LauncherState {
  version: string;
  engine_dir: string | null;
  data_dir: string;
  game: GameState;
  ui: UiPrefs;
  system_locale: { language: string; country: string };
  recomplauncher: boolean;
  /** The launcher's data is in the program's own folder (System, Portable). */
  portable: boolean;
  /** This PC is a Steam Deck, and what the game takes there, or with Device profile on Steam Deck, for a setting that is
   *  not set (settings.rs DECK). */
  steam_deck: boolean;
  deck_defaults: SettingValues;
  diagnostics_available: boolean;
  diagnostics: boolean | null;
  /** A screen of this PC shows HDR now; null when the system does not say (system.rs hdr_screen). */
  hdr_screen: boolean | null;
  /** The backend reads the controllers through SDL 3 and sends `pad-nav` events (lib.rs `controllers`): the WebView's
   *  own gamepad reading stays off then, so a press does not count twice. It changes with a `pads-reading` event. */
  controllers: boolean;
  /** Why the update this start comes from was not installed. */
  update_failed: string | null;
  play: PlayState;
}

export type PrepareKind = 'progress' | 'log' | 'done' | 'error' | 'cancelled';

export interface PrepareEvent {
  kind: PrepareKind;
  stage?: number; // 1-based index into PREPARE_STAGES
  fraction?: number; // 0..1 overall
  text?: string;
  line?: string;
  elapsed_s?: number;
  eta_s?: number | null;
  code?: 'saves-not-back' | 'copy-damaged'; // an error the launcher words itself (text: the backend's English)
  path?: string;
  missing_mb?: number; // copy-damaged: the end of the .nup that was never copied
}

export type PadType =
  | 'xbox360'
  | 'xboxone'
  | 'ps3'
  | 'ps4'
  | 'ps5'
  | 'switch_pro'
  | 'joycon_left'
  | 'joycon_right'
  | 'joycon_pair'
  | 'gamecube'
  | 'steam'
  | 'standard'
  | 'unknown';

export interface Pad {
  id: number;
  guid: string;
  name: string;
  type: PadType;
  /** Switch 2 controllers report the Switch Pro / Joy-Con type in SDL; `gen2` tells them apart. */
  gen2: boolean;
  has_gyro: boolean;
  has_accel: boolean;
  has_rumble: boolean;
  has_trigger_rumble: boolean;
  has_led: boolean;
  /** Back buttons (paddles). */
  has_paddles: boolean;
  /** What is printed on the south, east, west and north buttons, as SDL reports it: a b x y, cross circle square
   *  triangle, or '' when it does not know. */
  labels: string[];
  battery: number | null;
  wired: boolean | null;
}

export interface PadState {
  buttons: Record<string, boolean>;
  axes: Record<string, number>;
  gyro: [number, number, number] | null;
}

/** The game now, and how it ended (lib.rs `Play`): the `game` event carries all of it each time something changes. */
export interface PlayState {
  /** From the press on Play until the game has ended and the controllers are back. */
  running: boolean;
  /** AMD's FSR files on their way before the start: 0..1. */
  fetching: number | null;
  /** Something to know of this start; the game runs. */
  note: string | null;
  /** The game's window is there. */
  opened: boolean;
  /** The settings the running game was started with; null before it is. */
  settings: SettingValues | null;
  end: GameEnd | null;
}

/** An end the player did not choose, or a start that was refused (game.rs `End`). */
export interface GameEnd {
  text: string;
  code: string | null;
  /** The last FATAL line of the game's log. */
  fatal: string | null;
  /** Where to go on, if anywhere. */
  next: 'logs' | 'setup' | null;
  /** By the player, with Stop: no error. */
  stopped: boolean;
}

export type SettingValues = Record<string, string>;

export interface CatalogChoice {
  value: string;
  label: string;
}

export interface CatalogSetting {
  key: string;
  section: string;
  group: string;
  kind: 'choice' | 'toggle' | 'slider' | 'dynamic';
  label: string;
  default: string;
  help: string;
  /** How to set it best, shown under the help. */
  tip?: string;
  restart?: boolean;
  advanced?: boolean;
  when?: Record<string, string>;
  choices?: CatalogChoice[];
  min?: number;
  max?: number;
  step?: number;
  format?: string;
  unit?: string;
  source?: 'gpus' | 'pads' | 'outputs';
}

export interface Catalog {
  file: string;
  groups: { id: string; label: string; advanced?: boolean }[];
  settings: CatalogSetting[];
}
