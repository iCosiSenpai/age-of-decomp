// Checks the Italian, Russian and Simplified Chinese dictionaries against the UI: every literal tr('...') in src, every English
// label/help/tip in src/lib/settings/catalog.json and every error of the backend's written for a player must have a
// translation in each, an English key must not get two different translations, the dictionaries hold the same keys,
// every {placeholder} of a key is in its translations, and what said() translates is still what the backend says.
// Run by `pnpm check`. Adapted from the maintainer's Deluxe8 launcher.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

const root = new URL('..', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1');
const src = join(root, 'src');
const words = join(src, 'lib', 'i18n');

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });
}

// A dictionary: one `"english": "translation",` entry per line (JSON strings).
const problems = [];
function dictionary(file, name) {
  const map = new Map();
  for (const line of readFileSync(file, 'utf8').split('\n')) {
    const m = line.match(/^\s*("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*"),?\s*$/);
    if (!m) continue;
    const [en, tl] = [JSON.parse(m[1]), JSON.parse(m[2])];
    const seen = map.get(en);
    if (seen !== undefined && seen !== tl) problems.push(`${name}: "${en}" has two translations: "${seen}" and "${tl}"`);
    map.set(en, tl);
  }
  return map;
}
const italian = dictionary(join(words, 'it.ts'), 'Italian');   // the one the others are compared with
const languages = [['Italian', italian], ['Russian', dictionary(join(words, 'ru.ts'), 'Russian')], ['Chinese', dictionary(join(words, 'zh.ts'), 'Chinese')]];
const needs = (en, where) => {
  for (const [name, map] of languages) if (!map.has(en)) problems.push(`${where}: no ${name} for "${en}"`);
};
const placeholders = (t) => [...t.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join(',');
for (const [name, map] of languages) {
  for (const [en, tl] of map) {
    for (const [other, theirs] of languages) if (!theirs.has(en)) problems.push(`${name} has "${en}", ${other} does not`);
    if (placeholders(en) !== placeholders(tl)) problems.push(`${name}: "${en}" and "${tl}" have different {placeholders}`);
  }
}

const call = /\btr\(\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)"|(`))/g;
let used = 0;
const usedTexts = new Set();   // every English string the UI shows, for --unused
for (const file of walk(src).filter((f) => /\.(svelte|ts)$/.test(f) && !f.startsWith(words + sep))) {
  const text = readFileSync(file, 'utf8');
  for (const m of text.matchAll(call)) {
    const where = `${relative(root, file)}:${text.slice(0, m.index).split('\n').length}`;
    if (m[3]) {
      problems.push(`${where}: tr() with a template literal; use tr('... {name} ...', { name })`);
      continue;
    }
    const en = (m[1] ?? m[2]).replace(/\\(['"\\])/g, '$1');
    used++;
    usedTexts.add(en);
    needs(en, where);
  }
}

// Catalogue labels, help texts and tips, group labels and choice labels (shown through trc()).
const catalog = JSON.parse(readFileSync(join(src, 'lib', 'settings', 'catalog.json'), 'utf8'));
const texts = new Set();
for (const g of catalog.groups) texts.add(g.label);
for (const s of catalog.settings) {
  texts.add(s.label);
  texts.add(s.help);
  if (s.tip) texts.add(s.tip);
  for (const c of s.choices ?? []) if (/[a-z]{3,}/.test(c.label) || !/^[\d×x .]+(p|FPS|%)?$/i.test(c.label)) texts.add(c.label);
}
// Page intros in SettingsPage.svelte go through trc() too.
const pageSrc = readFileSync(join(src, 'lib', 'pages', 'SettingsPage.svelte'), 'utf8');
for (const m of pageSrc.matchAll(/^\s+\w+: '((?:[^'\\]|\\.)*)',$/gm)) texts.add(m[1].replace(/\\'/g, "'"));
// Labels passed to tr() through a variable: NAV (state.svelte.ts) and PREPARE_STAGES (api.ts).
for (const f of ['state.svelte.ts', 'api.ts']) {
  const t = readFileSync(join(src, 'lib', f), 'utf8');
  for (const m of t.matchAll(/label: '((?:[^'\\]|\\.)*)'/g)) texts.add(m[1]);
}
// Native language names are shown as they are.
const native = new Set(['Italiano', 'Français', 'Français (Canada)', 'Deutsch', 'Español', 'Español (Latinoamérica)', 'Nederlands',
  'Português', 'Português (Brasil)', 'Русский', '日本語', '한국어', '简体中文', '繁體中文', 'English (US)', 'English (UK)', 'English']);
for (const t of texts) {
  used++;
  usedTexts.add(t);
  if (!native.has(t)) needs(t, 'catalog');
}

// What the backend says goes through said(), with its values as {1}, {2}… in the dictionaries. An error in the Rust
// sources that starts with a capital letter is a sentence for the player and needs every language; one in lower case is a
// detail inside such a sentence, or answers a call the window never makes.
const repo = join(root, '..', '..');
const plain = (literal) => literal.replace(/\\\r?\n\s*/g, '').replace(/\\(["\\])/g, '$1').replace(/\{[^{}]*\}/g, '{}');
const LITERAL = /'(?:[^'\\]|\\.)'|"((?:[^"\\]|\\[^])*)"/g;   // a character, which can be a quote itself, or a text
let backend = '';   // every text in the sources of the launcher's backend, of the .nup reader and of the setup
for (const file of [join(root, 'src-tauri', 'src'), join(repo, 'crates', 'aod-nup', 'src')].flatMap(walk)) {
  const source = readFileSync(file, 'utf8').split(/\r?\n#\[cfg\(test\)\]\r?\nmod /)[0].replace(/^\s*\/\/.*$/gm, '');
  for (const m of source.matchAll(LITERAL)) backend += plain(m[1] ?? '') + '\n';
  if (/(?:cli|main)\.rs$/.test(file)) continue;   // the command line's own words
  for (const m of source.matchAll(/\b(?:Err|ok_or|NotBuilt|GameFile|Other)\(\s*(?:format!\(\s*)?"([A-Z](?:[^"\\]|\\[^])*)"/g)) {
    let n = 0;
    const en = plain(m[1]).replace(/\{\}/g, () => `{${++n}}`);
    used++;
    usedTexts.add(en);
    needs(en, relative(repo, file));
  }
}
for (const file of ['compiler/backend.py', 'compiler/cache.py', 'tools/hwaoi_romfs.py']) {
  const source = readFileSync(join(repo, 'engine', 'source', file), 'utf8').replace(/"\s*\n\s*f?"/g, '');   // one text on several lines
  for (const m of source.matchAll(LITERAL)) backend += plain(m[1] ?? '') + '\n';
}
for (const en of italian.keys()) {
  if (usedTexts.has(en)) continue;
  if (en.replace(/\{\d\}/g, '{}').split(/(?<=[.:]) (?=[A-Z{])/).every((sentence) => backend.includes(sentence))) usedTexts.add(en);
  else if (en.includes('{1}')) problems.push(`"${en}" is not what the backend says any more`);
}

// `node scripts/check-i18n.mjs --unused`: the dictionary entries nothing uses any more, one per line.
if (process.argv.includes('--unused')) {
  for (const en of italian.keys()) if (!usedTexts.has(en)) console.log(JSON.stringify(en));
  process.exit(0);
}

if (problems.length) {
  console.error(problems.join('\n'));
  console.error(`\ni18n: ${problems.length} problem(s)`);
  process.exit(1);
}
console.log(`i18n: ${used} strings in the UI, ${languages.map(([name, map]) => `${map.size} ${name}`).join(', ')} translations, all covered`);
