// What the window decides, tried without a browser: which settings wait for the game's next start (GitHub #152), the
// backend's sentences in the player's language, and what the pages say in the states a player seldom sees. Vite compiles
// the modules as it does for the window; the backend is the browser preview's (src/lib/demo.ts), and the pages are drawn
// as HTML by Svelte's server side. Run by `pnpm check`.
import assert from 'node:assert/strict';
import { createServer } from 'vite';

globalThis.location = { search: '?nolink' };   // demo.ts: a system that opens no web page

const vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error' });
try {
  const { app, catalog } = await vite.ssrLoadModule('/src/lib/state.svelte.ts');
  const { said, setLocale } = await vite.ssrLoadModule('/src/lib/i18n.svelte.ts');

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
  const [Setup, Updates, SettingsPage, SettingRow, Folders] = await Promise.all(
    ['pages/Setup', 'components/Updates', 'pages/SettingsPage', 'components/SettingRow', 'components/Folders'].map(page));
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

  // A newer version where the launcher does not install it (Linux), and under RecompLauncher, which does.
  const newer = { current: '0.4.8', latest: 'v0.4.9', newer: true, available: false };
  app.update.info = newer;
  for (const startup of [false, true]) {
    const shown = text(Updates, { startup });
    assert.match(shown, /Age of Decomp v0\.4\.9 is available/);
    assert.match(shown, /Open the download page/);
    assert.doesNotMatch(shown, /up to date|Update and restart/);
  }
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
  app.dlss.status = { ready: false, fg_ready: false, supported: true, rtx: true, fg_card: true, version: '', license_url: '' };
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
