// What the window decides, tried without a browser: which settings wait for the game's next start (GitHub #152), the
// backend's sentences in the player's language, and what the pages say in the states a player seldom sees. Vite compiles
// the modules as it does for the window; the backend is the browser preview's (src/lib/demo.ts), and the pages are drawn
// as HTML by Svelte's server side. Run by `pnpm check`.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createServer } from 'vite';

globalThis.location = { search: '?nolink' };   // demo.ts: a system that opens no web page

const vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error' });
try {
  const { app, catalog } = await vite.ssrLoadModule('/src/lib/state.svelte.ts');
  const { resolveLocale, said, setLocale } = await vite.ssrLoadModule('/src/lib/i18n.svelte.ts');

  const row = (key) => catalog.settings.find((s) => s.key === key);
  const marked = (...keys) => keys.filter((key) => app.waits(row(key), (settings) => settings[key] ?? row(key).default));
  const both = ['output_res', 'volume'];   // read when the game starts; applied at once by the game's own menu
  assert.deepEqual([row('output_res').restart, row('volume').restart], [true, undefined]);
  const play = (state) => app.onGame({ running: false, fetching: null, note: null, opened: false, settings: null, end: null, ...state });

  app.settings = { output_res: '1280x720' };
  assert.deepEqual(marked(...both), [], 'no game runs');
  play({ running: true });
  assert.deepEqual(marked(...both), [], 'a start on its way has read nothing yet');
  play({ running: true, opened: true, settings: { output_res: '1280x720' } });
  assert.deepEqual(marked(...both), [], 'the running game has these values');
  app.settings = { output_res: '1920x1080', volume: '50' };   // written by the game's menu
  assert.deepEqual(marked(...both), ['output_res'], 'the game has the volume already');
  await app.set('volume', '80');
  assert.deepEqual(marked(...both), ['output_res', 'volume'], 'changed here, nothing applies at once');
  await app.set('output_res', '1280x720');
  assert.deepEqual(marked(...both), ['volume'], 'changed back');
  play({ running: true, settings: { ...app.settings } });
  assert.deepEqual(marked(...both), [], 'the game was started again with them');
  await app.set('output_res', 'auto');
  assert.deepEqual(marked(...both), ['output_res']);
  play({});
  assert.deepEqual(marked(...both), [], 'the game has ended');

  const error = 'Your game file cannot be read (not a NUP package (wrong header)): D:\\Games\\game (1).nup. Put it back where it was, or set up again.';
  assert.equal(said(error), error);
  setLocale('it');
  assert.equal(said(error), "Il file del gioco non si può leggere (non è un file NUP (intestazione sbagliata)): D:\\Games\\game (1).nup. Rimettilo dov'era, oppure rifai la preparazione.");
  assert.equal(said('Access is denied. (os error 5)'), 'Access is denied. (os error 5)', "the system's own words stay");
  setLocale('zh');
  assert.equal(said('The game crashed.'), '游戏崩溃了。');
  setLocale('ru');
  assert.equal(said(error), 'Не удаётся прочитать файл игры (это не файл NUP (неверный заголовок)): D:\\Games\\game (1).nup. Верните его на место или выполните подготовку заново.');
  for (const [setting, language, country, want] of [['auto', 'ru', 'RU', 'ru'], ['auto', 'ru', 'KZ', 'ru'], ['auto', 'en', 'RU', 'en'], ['ru', 'en', 'US', 'ru'],
    ['en', 'ru', 'RU', 'en'], ['auto', 'de', 'IT', 'it'], ['auto', 'zh', 'CN', 'zh'], ['auto', 'zh', 'TW', 'en'], ['toString', 'de', 'DE', 'en']]) {
    assert.equal(resolveLocale(setting, { language, country }), want, `${setting}, a ${language}-${country} desktop`);
  }
  setLocale('en');

  // ── the state, read again ──
  const { api } = await vite.ssrLoadModule('/src/lib/api.ts');
  const until = async (done, what) => {
    for (let i = 0; !done(); i++) { assert.ok(i < 200, what); await new Promise((r) => setTimeout(r, 10)); }
  };
  const start = await api.state();
  const fresh = () => { app.launcher = structuredClone(start); app.launcher.game.status = 'none'; };
  for (const kind of ['done', 'error', 'cancelled']) {
    fresh();
    app.onPrepare({ kind });
    await until(() => app.launcher.game.status === 'complete', `${kind}: the build's state was not read again`);
  }

  // ── the pages ──
  const { render } = await vite.ssrLoadModule('svelte/server');
  const page = async (file) => (await vite.ssrLoadModule(`/src/lib/${file}.svelte`)).default;
  const [Setup, Updates, SettingsPage, SettingRow, Folders, Home] = await Promise.all(
    ['pages/Setup', 'components/Updates', 'pages/SettingsPage', 'components/SettingRow', 'components/Folders', 'pages/Home'].map(page));
  const Pads = await page('pages/Pads');
  // What a reader sees of a page: its text, a line for each piece between two tags.
  const cut = (html, open, close, by = '') => html.split(open).map((part, i) => i ? part.slice(part.indexOf(close) + close.length) : part).join(by);
  const text = (component, props = {}) => cut(cut(cut(render(component, { props }).body, '<!--', '-->'), '<svg', '</svg>'), '<', '>', '\n')
    .replace(/\s*\n\s*/g, '\n').replaceAll('&amp;', '&');

  // A build that ended while the player was on another page: Setup opened on its first step, without the reason.
  app.launcher = structuredClone(start);
  Object.assign(app.prepare, { running: false, result: 'error', error: 'The drive with the game folder is full. Free some space and start the setup again.', code: null });
  assert.match(text(Setup), /The drive with the game folder is full/);
  app.prepare.result = 'cancelled';
  assert.match(text(Setup), /Stopped\. Finished steps are kept/);
  app.prepare.result = null;
  assert.match(text(Setup), /Ready to play/);

  // A game built by an older engine (GitHub #201): its new settings did nothing and said nothing, and Home's "Rebuild the
  // game" led to a page whose first choice was to go back.
  const choices = (page) => [...render(page, { props: {} }).body.matchAll(/<button([^>]*data-autofocus[^>]*)>(.*?)<\/button>/gs)]
    .map((b) => [/class="[^"]*\bprimary\b/.test(b[1]), cut(cut(b[2], '<svg', '</svg>'), '<', '>').trim()]);
  const choice = () => choices(Setup)[0];
  const usable = (page) => [...render(page, { props: {} }).body.matchAll(/<button([^>]*data-autofocus[^>]*)>/g)].map((b) => !/\bdisabled\b/.test(b[1]));
  const rebuildNote = /built by an earlier version/;
  assert.deepEqual(choice(), [true, 'Go to Play']);
  assert.deepEqual(choices(Home), [[true, 'Play']]);
  assert.doesNotMatch(text(SettingsPage, { group: 'game' }), rebuildNote);
  Object.assign(app.launcher.game, { engine_changed: true, unknown_settings: ['cheat_exp', 'battle_a'] });
  assert.deepEqual(choice(), [true, 'Rebuild the game']);
  assert.deepEqual(choices(Home), [[true, 'Rebuild the game'], [false, 'Play']], 'the rebuild first, Play beside it');
  assert.deepEqual(usable(Home), [true, true]);
  app.move.running = true;   // the folder is being moved: neither can start, here or on Setup
  assert.deepEqual(usable(Home), [false, false]);
  assert.equal(usable(Setup)[0], false);
  app.move.running = false;
  assert.match(text(SettingsPage, { group: 'game' }), rebuildNote);
  assert.match(text(SettingsPage, { group: 'game' }), /More experience\s+rebuild\n/);
  assert.doesNotMatch(text(SettingsPage, { group: 'audio' }), rebuildNote, 'that game has all of these');
  assert.doesNotMatch(text(Pads), rebuildNote, 'the battle buttons are not shown');
  app.showAdvanced = true;
  assert.match(text(Pads), rebuildNote);
  app.launcher.game.unknown_settings = ['rumble_triggers'];
  assert.doesNotMatch(text(Pads), rebuildNote, 'no gamepad is shown, so its settings are not');
  app.showAdvanced = false;
  app.launcher.game.nup_present = false;
  assert.doesNotMatch(text(Setup), /Rebuild the game/, 'the game file comes first');
  assert.doesNotMatch(text(Home), /Rebuild the game/, 'here too');
  app.launcher = structuredClone(start);

  // The sound output by its name: a headset that is switched off stays chosen and says so, once the outputs are known.
  const soundRow = () => text(SettingRow, { s: row('audio_device') });
  assert.match(soundRow(), /Automatic/);
  app.settings = { ...app.settings, audio_device: 'Headset' };
  assert.match(soundRow(), /Headset(?! \(not)/);
  app.outputs = ['Speakers'];
  assert.match(soundRow(), /Headset \(not connected\)/);
  app.outputs = ['Speakers', 'Headset'];
  assert.match(soundRow(), /Headset(?! \(not)/);
  delete app.settings.audio_device;
  app.outputs = null;

  // A newer version where the launcher does not install it (Linux), and under RecompLauncher, which does.
  const newer = { current: '0.4.8', latest: 'v0.4.9', newer: true, available: false };
  app.update.info = newer;
  for (const startup of [false, true]) {
    const shown = text(Updates, { startup });
    assert.match(shown, /Age of Decomp v0\.4\.9 is available/);
    assert.match(shown, /Open the download page/);
    assert.doesNotMatch(shown, /up to date|Update and restart/);
  }
  assert.match(text(Updates), /Your game, settings and saves are kept/);
  app.launcher.portable = true;   // they are in the folder that is to be replaced
  assert.match(text(Updates), /first copy the folder “data”/);
  assert.doesNotMatch(text(Updates), /are kept/);
  app.launcher.portable = false;
  app.update.info = { ...newer, available: true };
  assert.match(text(Updates), /Update and restart/);
  app.update.info = { ...newer, latest: 'v0.4.8', newer: false };
  assert.match(text(Updates), /The compiler is up to date/);
  assert.equal(text(Updates, { startup: true }).trim(), '');
  app.update.info = { ...newer, latest: null, newer: false };
  app.launcher.recomplauncher = true;
  assert.match(text(Updates), /RecompLauncher installs the updates/);
  assert.doesNotMatch(text(Updates), /No release|up to date|Check for updates/);
  assert.doesNotMatch(text(Folders), /Move the game/);
  app.launcher.recomplauncher = false;
  assert.match(text(Folders), /Move the game…/);

  // A Steam Deck, and Device profile on Steam Deck: the values the game takes there for what is not set.
  const shows = (key, settings = {}) => { app.settings = settings; return app.valueIn(app.settings, key); };
  assert.deepEqual([shows('output_res'), shows('vk_present'), shows('volume')], ['auto', 'mailbox', row('volume').default]);
  const deck = { device_profile: 'deck' };
  assert.deepEqual([shows('output_res', deck), shows('vk_present', deck), shows('fullscreen', deck)], ['1280x720', 'fifo', '1']);
  assert.equal(shows('output_res', { ...deck, output_res: '1920x1080' }), '1920x1080', 'the player has chosen');
  app.settings = {};
  assert.match(text(SettingRow, { s: row('window_size') }), /1280 × 720/);
  app.settings = { ...deck, fullscreen: '0' };
  assert.match(text(SettingRow, { s: row('window_size') }), /1280 × 800/);
  assert.equal(app.inactive(row('dlss_quality')), true, "3D rendering is the console's there");
  app.launcher.steam_deck = true;
  assert.deepEqual([shows('output_res'), shows('output_res', { device_profile: 'desktop' })], ['1280x720', 'auto']);
  play({ running: true, opened: true, settings: { vk_present: 'mailbox' } });
  app.settings = { vk_present: 'mailbox' };
  await app.reset(['vk_present'], 'Defaults restored');
  assert.equal(app.valueIn(app.settings, 'vk_present'), 'fifo', "the Deck's default, not the catalogue's");
  assert.equal(app.waits(row('vk_present'), (settings) => app.valueIn(settings, 'vk_present')), true, 'V-Sync from the next start on');
  play({});
  app.launcher.steam_deck = false;

  // An RTX 4090 on Linux: neither the wrong card nor a Screen sync that Frame generation would set.
  app.settings = { frame_gen: '2x', temporal: 'dlss' };
  app.dlss.status = { ready: false, fg_ready: false, supported: true, rtx: true, fg_card: true };
  assert.equal(app.inactive(row('vk_present')), true);
  app.dlss.status.supported = false;
  assert.equal(app.inactive(row('vk_present')), false);
  const display = text(SettingsPage, { group: 'display' });
  assert.equal(display.split('NVIDIA DLSS is only used on Windows').length - 1, 2);
  assert.doesNotMatch(display, /^Needs an? .* card$|file is missing/m);

  // A page that cannot be opened (a system without a browser): the reason, as for a folder.
  app.toasts = [];
  for (const which of ['github', 'discord', 'sponsor', 'release', 'dlss-license']) app.openLink(which);
  await until(() => app.toasts.length === 5, 'a link that does not open says nothing');
  assert.ok(app.toasts.every((t) => t.tone === 'err' && t.text.startsWith('xdg-open:')));

  // ── the controller's way through a page (nav.ts) ──
  const { nearest, pressNav, installKeyboardNav, focusPage } = await vite.ssrLoadModule('/src/lib/nav.ts');
  // A page's rows, each with the place of its own, and the list of pages beside them: a switch between two wide controls was
  // jumped over, because the places compared were the controls'.
  const line = (i) => ({ left: 290, right: 1280, top: 200 + i * 80, bottom: 280 + i * 80 });
  const item = (i) => ({ left: 12, right: 219, top: 96 + i * 46, bottom: 139 + i * 46 });
  const places = [0, 1, 2].map(line).concat([0, 1, 2, 3, 4, 5, 6, 7].map(item));
  assert.equal(nearest(line(0), places, 'down'), 1);
  assert.equal(nearest(line(2), places, 'up'), 1);
  assert.equal(nearest(item(3), places, 'up'), 3 + 2, 'the list of pages keeps its own order');
  assert.equal(nearest(line(2), places.slice(0, 3), 'down'), -1);
  assert.equal(nearest({ left: 1225, right: 1277, top: 226, bottom: 254 }, places, 'left'), 3 + 3, 'sideways by the place of the control');

  // A mouse click, then a controller: the focus moved and nothing showed it.
  const heard = {};
  const had = (names) => ({ focused: false, hasAttribute: (n) => names.includes(n), getAttribute: (n) => names.includes(n) ? 'page' : null,
    getBoundingClientRect: () => ({ width: 9, height: 9 }), closest: () => null, focus() { this.focused = true; }, dispatchEvent() {} });
  let shown = [];
  Object.assign(globalThis, {
    document: { documentElement: { dataset: {} }, activeElement: had([]), querySelectorAll: (q) => q === '[data-nav-scope]' ? [] : shown },
    window: { addEventListener: (type, f) => (heard[type] = f) }, getComputedStyle: () => ({}), HTMLInputElement: class {}, KeyboardEvent: class {},
  });
  const nav = document.documentElement.dataset;
  installKeyboardNav({});
  pressNav('down', {});
  assert.equal(nav.nav, 'pad');
  heard.pointerdown({ isTrusted: true });
  assert.equal(nav.nav, undefined, 'the mouse needs no ring');
  for (const [file, rule] of [['styles/base.css', "[data-nav='pad'] :focus"], ['lib/components/Slider.svelte', ":global([data-nav='pad']) input:focus"]])
    assert.ok(readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8').includes(rule), `${file} shows the focus of a controller`);
  // LB and RB: the page's first choice, else its item in the list; never just the first control, which is another page's.
  for (const [names, at] of [[['', 'aria-current', '', 'data-autofocus'], 3], [['', 'aria-current', ''], 1]]) {
    shown = names.map((n) => had([n]));
    focusPage();
    assert.deepEqual(shown.map((e) => e.focused), names.map((_, i) => i === at));
  }
  for (const name of ['document', 'window', 'getComputedStyle', 'HTMLInputElement', 'KeyboardEvent']) delete globalThis[name];

  // The move of the game: a refusal, a question, a copy that is stopped, and one that ends.
  await app.planMove('E:\\Games\\Age of Decomp');
  assert.match(text(Folders), /The game goes to E:\\Games\\Age of Decomp, .* another drive: 21\.1 GB are copied/);
  const move = app.moveGame();
  await until(() => app.move.running, 'the move has not begun');
  assert.match(text(Folders), /Moving the game… \d+%\n.*Stop/s);
  assert.equal(app.busy, true);
  await api.stopGame();
  await move;
  assert.equal(app.toasts.at(-1).text, 'Stopped. The game is still in its old folder.');
  assert.deepEqual([app.move.running, app.move.error], [false, null]);
  console.log('state: ok');
} finally {
  await vite.close();
}
