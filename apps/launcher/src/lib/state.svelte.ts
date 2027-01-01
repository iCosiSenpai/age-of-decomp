// Application state shared by the pages (Svelte 5 runes).

import { api, PREPARE_STAGES } from './api';
import { padFamily, type PadFamily } from './controller-glyphs';
import catalogJson from './settings/catalog.json';
import { resolveLocale, said, setLocale, tr } from './i18n.svelte';
import type { Catalog, CatalogSetting, DlssStatus, LauncherState, MovePlan, NvidiaFile, PageId, Pad, PlayState, PrepareEvent, SettingValues, SystemInfo, UiPrefs, UpdateInfo } from './types';

export const catalog = catalogJson as unknown as Catalog;

const NO_GAME: PlayState = { running: false, fetching: null, note: null, opened: false, settings: null, end: null };

class AppState {
  /** `failed`: why the update this start comes from was not installed; it stays until the next try. */
  update = $state<{ checking: boolean; installing: boolean; progress: number; info: UpdateInfo | null; error: string | null; failed: string | null }>({
    checking: false, installing: false, progress: 0, info: null, error: null, failed: null,
  });
  page = $state<PageId>('home');
  launcher = $state<LauncherState | null>(null);
  system = $state<SystemInfo | null>(null);
  settings = $state<SettingValues>({});
  pads = $state<Pad[]>([]);
  /** The sound outputs connected now, as the game names them; null until the Audio page has asked, or when nobody can say. */
  outputs = $state<string[] | null>(null);
  /** What the player used last: a pad's id, 'keyboard' (a key or a mouse button), or null before any input. */
  lastUsed = $state<number | 'keyboard' | null>(null);
  showAdvanced = $state(false);
  toasts = $state<{ id: number; text: string; tone: 'ok' | 'warn' | 'err' | 'info' }[]>([]);
  // The stage's own text is shown from PREPARE_STAGES, in the window's language: the events carry the backend's English.
  prepare = $state<{ running: boolean; stage: number; fraction: number; elapsed: number; eta: number | null; log: string[]; result: 'done' | 'error' | 'cancelled' | null; error: string | null; code: string | null }>({
    running: false, stage: 0, fraction: 0, elapsed: 0, eta: null, log: [], result: null, error: null, code: null,
  });
  game = $state<PlayState>(NO_GAME);
  /** The game has run for a minute and has no window yet: it may never open one. */
  late = $state(false);
  private lateTimer: ReturnType<typeof setTimeout> | undefined;
  /** What was changed in this window while the game runs: its own menu applies most settings at once, this one none. */
  private changedHere = $state<SettingValues>({});
  /** NVIDIA's DLSS file for Upscaling = NVIDIA DLSS (src-tauri/src/dlss.rs): its status, the download or the check of a file the player
   *  chose, the download's progress and the error. Kept here so the Display page shows them again after a page
   *  change. */
  dlss = $state<{ status: DlssStatus | null; downloading: boolean; checking: boolean; progress: number; error: string | null }>({
    status: null, downloading: false, checking: false, progress: 0, error: null,
  });
  /** The same for NVIDIA's frame generation file (Frame generation): its own download, check, progress and error. The
   *  status is `dlss.status`, which says of both files whether they are there. */
  fg = $state<{ downloading: boolean; checking: boolean; progress: number; error: string | null }>({
    downloading: false, checking: false, progress: 0, error: null,
  });

  /** The game on its way to another folder (src-tauri/src/folders.rs): what the player is asked first, how far the copy
   *  is, why it did not work, and the old folder when something of it is left. Kept here so the System page shows it again
   *  after a page change. */
  move = $state<{ plan: MovePlan | null; running: boolean; progress: number; error: string | null; left: string | null }>({
    plan: null, running: false, progress: 0, error: null, left: null,
  });

  /** The pad in use: the one used last, or the first one before any input. Null with the keyboard and mouse. */
  get usedPad(): Pad | null {
    if (this.lastUsed === 'keyboard') return null;
    return this.pads.find((p) => p.id === this.lastUsed) ?? this.pads[0] ?? null;
  }
  /** The controller family that drives the button hints: the device in use. */
  get hintPad(): PadFamily {
    const pad = this.usedPad;
    return pad ? padFamily(pad.type) : 'keyboard';
  }

  private toastId = 0;
  // Not reactive on purpose: the Display page's $effect calls loadDlss, and a reactive flag would run that effect again
  // each time a failed read clears it.
  private dlssLoading = false;

  async init() {
    // SDL starts on the backend's own thread, so `controllers` can turn true just after the state below was read:
    // the listener comes first, and an answer that crossed its event takes the event's value.
    let reading: boolean | null = null;
    await api.onPadsReading((on) => {
      reading = on;
      if (this.launcher) this.launcher.controllers = on;
    });
    this.launcher = await api.state();
    this.onGame(this.launcher.play);
    this.update.failed = this.launcher.update_failed;
    if (reading !== null) this.launcher.controllers = reading;
    setLocale(resolveLocale(this.launcher.ui.language, this.launcher.system_locale));
    api.onUpdateProgress((fraction) => (this.update.progress = fraction));
    api.onDlssProgress((fraction) => (this.dlss.progress = fraction));
    api.onFgProgress((fraction) => (this.fg.progress = fraction));
    api.onMoveProgress((fraction) => (this.move.progress = fraction));
    if (this.launcher.ui.check_updates) void this.checkUpdates();
    if (this.launcher.game.status !== 'complete') this.page = 'setup';
    const params = new URLSearchParams(location.search);
    const page = params.get('page') as PageId | null;
    if (page) this.page = page;
    api.systemInfo().then((s) => (this.system = s)).catch(() => {});
    api.settings().then((s) => (this.settings = s)).catch(() => {});
    api.pads().then((p) => this.setPads(p)).catch(() => {});
    api.onPads((p) => this.setPads(p));
    api.onPadActive((id) => (this.lastUsed = id));
    // A real key or mouse button hands the hints to the keyboard. The keys the controller navigation makes up are
    // not trusted events, so they do not count.
    const keyboard = (e: Event) => {
      if (e.isTrusted) this.lastUsed = 'keyboard';
    };
    for (const type of ['keydown', 'pointerdown', 'wheel']) window.addEventListener(type, keyboard, { capture: true, passive: true });
    api.onPrepare((e) => this.onPrepare(e));
    // The build is looked at again each time the window comes back: the game file may have moved, the build may
    // have been made or removed outside this window. The settings too: the game's own menu writes the same file.
    window.addEventListener('focus', () => {
      if (!this.prepare.running) api.state().then((s) => (this.launcher = s)).catch(() => {});
      this.readSettings();
    });
    api.onGame((play) => this.onGame(play));
  }

  /** The settings as the file has them now, unless one is being changed here. */
  private readSettings() {
    const sent = this.settingsSent;
    api.settings().then((s) => { if (sent === this.settingsSent) this.settings = s; }).catch(() => {});
  }

  private onGame(play: PlayState) {
    const ended = this.game.running && !play.running;
    if (!play.running || !this.game.running) this.changedHere = {};
    this.game = play;
    clearTimeout(this.lateTimer);
    this.late = false;
    if (play.running && !play.opened && play.fetching === null) this.lateTimer = setTimeout(() => (this.late = true), 60_000);
    if (ended) this.readSettings();
  }

  /** Starts the game: Play on Home, Start or F5 anywhere. */
  async play() {
    if (this.game.running) return;
    this.game = { ...NO_GAME, running: true };
    try { await api.play(); }
    catch (e) {
      this.game = NO_GAME;
      this.toast(said(e), 'err');
    }
  }

  /** Saves the launcher's own preferences; the reason in a toast when that fails. */
  async setUi(patch: Partial<UiPrefs>) {
    try { this.launcher = await api.setUi(patch); }
    catch (e) { this.toast(said(e), 'err'); }
  }

  openFolder(kind: Parameters<typeof api.openFolder>[0]) {
    api.openFolder(kind).catch((e) => this.toast(said(e), 'err'));
  }

  openLink(which: Parameters<typeof api.openLink>[0]) {
    api.openLink(which).catch((e) => this.toast(said(e), 'err'));
  }

  /** Something has the game's folder to itself: the game, a build, an update or a move. */
  get busy(): boolean {
    return this.game.running || this.prepare.running || this.update.installing || this.move.running;
  }

  /** The player chose a folder for the game: what the move takes, for the question that comes first, or why not there. */
  async planMove(to: string) {
    this.move.error = this.move.left = this.move.plan = null;
    try { this.move.plan = await api.movePlan(to); }
    catch (e) { this.move.error = String(e); }
  }

  async moveGame() {
    const to = this.move.plan?.to;
    if (!to || this.busy) return;
    Object.assign(this.move, { plan: null, running: true, progress: 0, error: null, left: null });
    try {
      this.move.left = await api.moveGame(to);
      this.toast(tr('The game is in its new folder'), 'ok');
    } catch (e) {
      if (String(e) === 'cancelled') this.toast(tr('Stopped. The game is still in its old folder.'), 'info');
      else this.move.error = String(e);
    }
    this.move.running = false;
    this.readBuild();
  }

  /** The build's state and the settings, as the backend has them now. */
  private readBuild() {
    api.state().then((s) => (this.launcher = s)).catch(() => {});
    api.settings().then((s) => (this.settings = s)).catch(() => {});
  }

  setPads(p: Pad[]) {
    this.pads = p;
    // The pad in use was unplugged: back to the first one left, or to the keyboard.
    if (typeof this.lastUsed === 'number' && !p.some((x) => x.id === this.lastUsed)) this.lastUsed = null;
  }

  async checkUpdates() {
    if (this.update.checking || this.update.installing) return;
    this.update.checking = true;
    this.update.error = null;
    try {
      this.update.info = await api.checkUpdates();
    } catch (e) {
      this.update.info = null;
      this.update.error = String(e);
    } finally { this.update.checking = false; }
  }

  async setDiagnostics(enabled: boolean) {
    try {
      this.launcher = await api.setDiagnostics(enabled);
    } catch (e) {
      this.toast(said(e), 'err');
    }
  }

  async installUpdate() {
    if (this.busy) return;
    this.update.installing = true;
    this.update.progress = 0;
    this.update.error = this.update.failed = null;
    try { await api.installUpdate(); }
    catch (e) { this.update.error = String(e); this.update.installing = false; }
  }

  /** Reads the DLSS file's status the first time the Display page needs it; a download or a file check replaces it. */
  async loadDlss() {
    if (this.dlss.status || this.dlss.downloading || this.dlss.checking || this.dlssLoading) return;
    this.dlssLoading = true;
    try { this.dlss.status = await api.dlssStatus(); }
    catch { /* no status: the page shows no DLSS block */ }
    finally { this.dlssLoading = false; }
  }

  /** Downloads one of NVIDIA's files (the DLSS file, or the frame generation one); the Display page calls it once the
   *  player has accepted NVIDIA's licence. */
  async downloadDlss(kind: NvidiaFile = 'dlss') {
    const job = this[kind];
    if (job.downloading || job.checking) return;
    job.downloading = true;
    job.progress = 0;
    job.error = null;
    try { this.dlss.status = await api.dlssDownload(kind); }
    catch (e) { job.error = String(e); }
    finally { job.downloading = false; }
  }

  /** Checks a copy of one of NVIDIA's files the player chose and keeps it when it is NVIDIA's. */
  async pickDlss(file: string, kind: NvidiaFile = 'dlss') {
    const job = this[kind];
    if (job.downloading || job.checking) return;
    job.checking = true;
    job.error = null;
    try { this.dlss.status = await api.dlssPick(file, kind); }
    catch (e) { job.error = String(e); }
    finally { job.checking = false; }
  }

  onPrepare(e: PrepareEvent) {
    const p = this.prepare;
    if (e.kind === 'progress') {
      p.running = true;
      if (e.stage) p.stage = e.stage;
      if (e.fraction !== undefined) p.fraction = e.fraction;
      if (e.elapsed_s !== undefined) p.elapsed = e.elapsed_s;
      p.eta = e.eta_s ?? null;
    } else if (e.kind === 'log' && e.line) {
      p.log = [...p.log.slice(-199), e.line];
    } else if (e.kind === 'done') {
      p.running = false;
      p.fraction = 1;
      p.result = 'done';
      this.readBuild();
    } else if (e.kind === 'error') {
      p.running = false;
      p.result = 'error';
      p.error = e.text ?? null;
      p.code = e.code ?? null;
      this.readBuild();   // the folder has half a game now, or none any more
      if (e.code === 'copy-damaged') {
        p.stage = 1; // "Checking the game files", whatever the engine was doing meanwhile
        p.error = e.missing_mb
          ? tr('Your .nup was not copied to its end: its last {mb} MB are empty. Copy it again from your dump, then press Continue the build.', { mb: String(e.missing_mb) })
          : tr('Your .nup is damaged. Copy it again from your dump, then press Continue the build.');
      }
      if (e.code === 'saves-not-back') {
        // The game is built: every stage is done, only the saves wait beside the folder (prepare.rs put_back_before_ready)
        p.stage = PREPARE_STAGES.length + 1;
        p.fraction = 1;
        p.eta = null;
        p.error = tr('The game is built, but the saves set aside during the build could not go back. They are safe in {path}. Close any program that may have them open (a cloud sync or backup tool, the game), then press Put the saves back.', { path: e.path ?? '' });
      }
    } else if (e.kind === 'cancelled') {
      p.running = false;
      p.result = 'cancelled';
      this.readBuild();
    }
  }

  /** What the game takes for a setting that `settings` does not have: the catalogue's default, or the Steam Deck's own on
   *  a Deck and with Device profile on Steam Deck (runtime/cfg.c profile_of). "Restore defaults" leaves settings unset. */
  defaultOf(s: CatalogSetting, settings: SettingValues = this.settings): string {
    const profile = settings.device_profile ?? 'auto';
    const deck = profile === 'deck' || (profile === 'auto' && !!this.launcher?.steam_deck);
    return (deck ? this.launcher?.deck_defaults[s.key] : undefined) ?? s.default;
  }

  valueIn(settings: SettingValues, key: string): string {
    const s = catalog.settings.find((x) => x.key === key);
    return settings[key] ?? (s ? this.defaultOf(s, settings) : '');
  }

  /** The running game was started with another value of this setting and uses the new one only when it starts again.
   *  `of`: the value a row shows for a settings file. A setting the game's own menu applies at once counts only when it
   *  was changed here. */
  waits(s: CatalogSetting, of: (settings: SettingValues) => string): boolean {
    const [now, started] = [of(this.settings), this.game.settings];
    return !!started && now !== of(started) && (!!s.restart || this.changedHere[s.key] === now);
  }

  /** The Audio page, while it is open: outputs come and go (a headset switched on). */
  async loadOutputs() {
    const now = await api.audioOutputs().catch(() => null);
    if (now && JSON.stringify(now) !== JSON.stringify(this.outputs)) this.outputs = now;
  }

  /** The built game is of an engine that does not know this setting yet: it does nothing until the game is rebuilt. */
  unknown(key: string): boolean {
    return !!this.launcher?.game.unknown_settings.includes(key);
  }

  /** A setting greyed out because its `when` condition does not hold, or, for HDR output and its brightness values,
   *  because no screen of this PC shows HDR now (the game would draw its usual picture). */
  inactive(s: CatalogSetting): boolean {
    if (this.launcher?.hdr_screen === false && (s.key === 'hdr' || s.when?.hdr !== undefined)) return true;
    if (!s.when) return false;
    return Object.entries(s.when).some(([k, v]) => {
      // Frame generation sets how frames reach the screen only where the game has it: not on Linux.
      if (k === 'frame_gen' && this.dlss.status?.supported === false) return false;
      return this.valueIn(this.settings, k) !== v;
    });
  }

  /** Settings changes go to the file one after another, in the order they were made (a dragged slider sends several),
   *  and only the answer to the newest one replaces what the screen shows: an older answer would put back a value the
   *  player has already changed again. */
  private settingsQueue: Promise<unknown> = Promise.resolve();
  private settingsSent = 0;

  /** Saves one setting; false (and the reason in a toast) when the file could not take it. takeFromOther: a player
   *  device given on purpose (the Controls page's "Use as player" buttons) is taken from the other player. */
  async set(key: string, value: string, opts: { takeFromOther?: boolean } = {}): Promise<boolean> {
    const before = this.settings;
    this.settings = { ...this.settings, [key]: value };
    if (this.game.running) this.changedHere[key] = value;
    const sent = ++this.settingsSent;
    const write = this.settingsQueue.then(() => api.setSetting(key, value));
    this.settingsQueue = write.catch(() => {});
    try {
      const saved = await write;
      if (sent === this.settingsSent) this.settings = saved;
      if (key === 'rumble_strength' || key === 'rumble_curve') this.rumblePreview();
      // One device, one player: the game gives a device both players name to player 1 alone (runtime/input.c), so a
      // device given on purpose ("Use as player") sends the other player back to Automatic when it had it. Not from the
      // rows: they save every step, and stepping player 2 past Keyboard took the keyboard from player 1 for good (the
      // ninth audit, 2026-12-12); the rows' help says who gets a device both name.
      const other = key === 'player1_device' ? 'player2_device' : key === 'player2_device' ? 'player1_device' : '';
      if (opts.takeFromOther && other && value !== 'auto' && value !== 'none' && this.settings[other] === value)
        return this.set(other, 'auto');
      return true;
    } catch (err) {
      // What the file holds is what the game reads: show that again, not the value that was not saved.
      this.settings = await api.settings().catch(() => before);
      this.toast(said(err), 'err');
      return false;
    }
  }

  /** A short rumble on every connected controller that has one, with the rumble settings as they are now, so a change
   *  is felt at once: a game rumble of middle strength on each motor, through the curve and the strength as the game
   *  applies them (runtime/input.c input_rumble_preview, ov_input.c). */
  rumblePreview() {
    const num = (key: string, fallback: number) => {
      const v = Number(this.valueIn(this.settings, key));
      return Number.isFinite(v) ? v : fallback;
    };
    const strength = Math.min(3, Math.max(0, num('rumble_strength', 130) / 100));
    const curve = Math.min(1.5, Math.max(0.2, num('rumble_curve', 0.6)));
    const motor = (a: number) => Math.min(1, Math.pow(a, curve) * strength);
    for (const p of this.pads) if (p.has_rumble) api.rumble(p.id, motor(0.35), motor(0.6), 300).catch(() => {});
  }

  /** These settings back to their defaults; `done` is said when it worked, the reason when it did not. */
  async reset(keys: string[], done: string) {
    // In the same queue as the changes: one still waiting would otherwise reach the file after the defaults.
    const sent = ++this.settingsSent;
    const write = this.settingsQueue.then(() => api.resetSettings(keys));
    this.settingsQueue = write.catch(() => {});
    try {
      const saved = await write;
      if (sent === this.settingsSent) this.settings = saved;
      if (this.game.running) for (const k of keys) this.changedHere[k] = this.valueIn({}, k);
      this.toast(done, 'ok');
    } catch (err) {
      this.settings = await api.settings().catch(() => this.settings);
      this.toast(said(err), 'err');
    }
  }

  toast(text: string, tone: 'ok' | 'warn' | 'err' | 'info' = 'info') {
    const id = ++this.toastId;
    this.toasts = [...this.toasts, { id, text, tone }];
    setTimeout(() => (this.toasts = this.toasts.filter((t) => t.id !== id)), 4200);
  }
}

export const app = new AppState();

export const NAV: { id: PageId; label: string; icon: string; advanced?: boolean }[] = [
  { id: 'home', label: 'Play', icon: 'play' },
  { id: 'setup', label: 'Setup', icon: 'setup' },
  { id: 'display', label: 'Display', icon: 'display' },
  { id: 'picture', label: 'Picture', icon: 'picture' },
  { id: 'game', label: 'Game', icon: 'game' },
  { id: 'audio', label: 'Audio', icon: 'audio' },
  { id: 'controls', label: 'Controls', icon: 'controls' },
  { id: 'performance', label: 'Performance', icon: 'performance', advanced: true },
  { id: 'diagnostics', label: 'Diagnostics', icon: 'diagnostics', advanced: true },
  { id: 'system', label: 'System', icon: 'system' },
];
