// What the window decides, tried without a browser: which settings wait for the game's next start (GitHub #152), and the
// backend's sentences in the player's language. Vite compiles the modules as it does for the window; the backend is the
// browser preview's (src/lib/demo.ts). Run by `pnpm check`.
import assert from 'node:assert/strict';
import { createServer } from 'vite';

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
  console.log('state: ok');
} finally {
  await vite.close();
}
