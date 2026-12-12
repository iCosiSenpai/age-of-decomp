// node --test .github/scripts/triage.test.js — the pure parts of the triage and guide scripts, no GitHub access.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const triage = require('./triage.js');
const { readIssue, pathLabels, sections } = triage;
const { issueBody, reviewedSha } = require('./recomplauncher-guide.js');

const crash = (fields) => Object.entries(fields).map(([k, v]) => `### ${k}\n\n${v}`).join('\n\n');

test('issue form sections, "No response" as empty', () => {
  const s = sections(crash({ 'Age of Decomp version': 'v0.1.1', Logs: '_No response_' }));
  assert.deepStrictEqual(s, { 'Age of Decomp version': 'v0.1.1', Logs: '' });
});

test('an empty code block counts as no answer', () => {
  const s = sections(crash({ 'Age of Decomp version': 'v0.3.8', Logs: '```text\n\n```' }));
  assert.deepStrictEqual(s, { 'Age of Decomp version': 'v0.3.8', Logs: '' });
});

// GitHub takes no file in a form field with `render` (it becomes a code block), and the forms ask for the log file.
test('the forms\' log fields take files', () => {
  const dir = path.join(__dirname, '..', 'ISSUE_TEMPLATE');
  for (const name of fs.readdirSync(dir).filter((n) => n.endsWith('.yml') && n !== 'config.yml')) {
    const text = fs.readFileSync(path.join(dir, name), 'utf8');
    for (const block of text.split(/^  - type: /m).filter((b) => /^textarea\b/.test(b) && /\bid: logs\b/.test(b))) {
      assert.ok(!/\brender:/.test(block), `${name}: the log field has render, so no file can be dropped into it`);
      assert.ok(/Drag the file/.test(block), `${name}: the log field says to drag the file`);
    }
  }
});

test('RecompLauncher and Windows from the form', () => {
  const r = readIssue(crash({
    'Age of Decomp version': 'v0.1.1', 'Started from': 'RecompLauncher',
    'System: OS, CPU, GPU and driver, RAM': 'Windows 11 Pro, Ryzen 7 7700, RX 9070 XT, 31 GB',
    Logs: 'game log here',
  }), ['crash']);
  assert.deepStrictEqual(r.add.sort(), ['recomplauncher', 'windows']);
  assert.deepStrictEqual(r.files, []);
  assert.deepStrictEqual(r.missing, []);
});

test('Steam Deck counts as Linux too', () => {
  const r = readIssue(crash({ 'Age of Decomp version': 'v0.1.2', 'System: OS, CPU, GPU and driver, RAM': 'Steam Deck OLED', Logs: 'x' }), ['bug']);
  assert.deepStrictEqual(r.add.sort(), ['linux', 'steam-deck']);
});

test('a crash report without version or log asks for both', () => {
  const r = readIssue(crash({ 'Age of Decomp version': 'latest', Logs: '_No response_', 'What happened': 'It closes.' }), ['crash']);
  assert.strictEqual(r.missing.length, 2);
});

test('an attached file counts as a log', () => {
  const r = readIssue(crash({ 'Age of Decomp version': 'v0.1.2', Logs: '_No response_',
    'What happened': 'see [game-1.log](https://github.com/user-attachments/files/123/game-1.log)' }), ['crash']);
  assert.deepStrictEqual(r.missing, []);
});

test('feature requests are never asked for logs', () => {
  const r = readIssue(crash({ 'What would you like': 'More options' }), ['enhancement']);
  assert.deepStrictEqual(r.missing, []);
});

test('game files, keys and save archives are noticed', () => {
  const r = readIssue('Here: [game.nsp](https://x/game.nsp), [keys](https://x/prod.keys) and ' +
    '[Hyrule.save.zip](https://github.com/user-attachments/files/35083954/Hyrule.Warriors.Age.of.Calamity.save.zip)', ['enhancement']);
  assert.deepStrictEqual(r.files, ['game files', 'keys', 'saves']);
});

test('a pasted key is noticed', () => {
  const r = readIssue('header_key = ' + '0'.repeat(32), ['bug']);
  assert.deepStrictEqual(r.files, ['keys']);
});

test('naming the .nup or prod.keys is not posting them', () => {
  const r = readIssue('Built locally from my own .nup (update NCM 196608); I never needed prod.keys or a .xci.', ['bug']);
  assert.deepStrictEqual(r.files, []);
});

test('a log file name is not a game file', () => {
  const r = readIssue('[game-1795.log](https://github.com/user-attachments/files/1/game-1795.log) and the nup reader', ['bug']);
  assert.deepStrictEqual(r.files, []);
});

test('pull request labels from paths', () => {
  assert.deepStrictEqual(pathLabels([
    'engine/source/runtime/input.c', 'apps/launcher/src-tauri/src/game.rs', 'apps/launcher/src/lib/settings/catalog.json',
    'packaging/recomplauncher.json', 'docs/SETTINGS.md', '.github/workflows/ci.yml', 'crates/aod-nup/src/lib.rs',
  ]).sort(), ['ci', 'docs', 'engine', 'launcher', 'nup', 'recomplauncher']);
});

test('the guide file names a full commit id', () => {
  const sha = reviewedSha(path.join(__dirname, '..', '..', 'packaging', 'recomplauncher-guide.txt'));
  assert.match(sha, /^[0-9a-f]{40}$/);
  const bad = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'aod-guide-')), 'guide.txt');
  fs.writeFileSync(bad, '# no id\n');
  assert.throws(() => reviewedSha(bad));
});

test('the guide issue lists each change once', () => {
  const body = issueBody('a'.repeat(40), [
    { sha: 'b'.repeat(40), date: '2026-11-20T10:00:00Z', title: 'Saves: say where', url: 'https://example.invalid/b', files: ['docs/DEVELOPERS.md'] },
  ]);
  assert.match(body, /2026-11-20 \[bbbbbbb\]\(https:\/\/example\.invalid\/b\) Saves: say where \(docs\/DEVELOPERS\.md\)/);
  assert.match(body, /packaging\/recomplauncher-guide\.txt/);
});

// A fake of the parts of github-script's `github` and `core` the pull request path uses.
function fakeGithub({ readOnly = false } = {}) {
  const calls = [];
  const denied = () => { const e = new Error('Resource not accessible by integration'); e.status = 403; throw e; };
  const github = {
    calls,
    paginate: async (fn, args) => fn(args),
    rest: {
      pulls: { listFiles: (args) => { calls.push(['listFiles', args.pull_number]); return [{ filename: 'engine/source/runtime/vk.h' }]; } },
      issues: {
        getLabel: async (args) => { calls.push(['getLabel', args.name]); if (readOnly) denied(); return {}; },
        createLabel: async () => denied(),
        addLabels: async (args) => { calls.push(['addLabels', args.labels]); if (readOnly) denied(); return {}; },
        removeLabel: async (args) => { calls.push(['removeLabel', args.issue_number, args.name]); return {}; },
      },
    },
  };
  const notes = [];
  const core = { info: (m) => notes.push(['info', m]), notice: (m) => notes.push(['notice', m]) };
  return { github, core, notes };
}
const pullContext = (eventName) => ({
  eventName, repo: { owner: 'o', repo: 'r' }, payload: { action: 'synchronize', pull_request: { number: 75, labels: [] } },
});

// GitHub's default policy blocks pull_request_target in public repositories since 2026-12-02 (the run does not start),
// so triage.yml runs on pull_request and the script must label from that event.
test('a pull_request event labels the pull request from its paths', async () => {
  const { github, core } = fakeGithub();
  await triage({ github, context: pullContext('pull_request'), core });
  assert.deepStrictEqual(github.calls.find((c) => c[0] === 'addLabels'), ['addLabels', ['engine']]);
});

test('a read-only token (fork or Dependabot) leaves the labels out without failing', async () => {
  const { github, core, notes } = fakeGithub({ readOnly: true });
  await triage({ github, context: pullContext('pull_request'), core });
  assert.ok(notes.some(([kind, m]) => kind === 'notice' && /read-only token/.test(m)));
});

test('the workflow does not use pull_request_target', () => {
  const text = fs.readFileSync(path.join(__dirname, '..', 'workflows', 'triage.yml'), 'utf8');
  const on = text.slice(text.indexOf('\non:'), text.indexOf('\npermissions:'));
  assert.ok(!/pull_request_target/.test(on), 'pull_request_target does not start in a public repository');
  assert.match(on, /\n  pull_request:/);
});

// stale.yml closes what keeps needs-info: an issue whose reporter answered in a comment must lose the label.
const commentContext = (userId, labels, pull) => ({
  eventName: 'issue_comment', repo: { owner: 'o', repo: 'r' },
  payload: { action: 'created', comment: { user: { id: userId }, body: 'Here is the log' },
    issue: { number: 105, user: { id: 7 }, labels: labels.map((name) => ({ name })), ...(pull ? { pull_request: {} } : {}) } },
});
async function callsFor(context) {
  const { github, core } = fakeGithub();
  await triage({ github, context, core });
  return github.calls;
}

test('a comment by the reporter takes needs-info away', async () => {
  assert.deepStrictEqual(await callsFor(commentContext(7, ['windows', 'needs-info'])), [['removeLabel', 105, 'needs-info']]);
});

test('a comment by someone else, or without the label, or on a pull request changes nothing', async () => {
  assert.deepStrictEqual(await callsFor(commentContext(8, ['needs-info'])), []);
  assert.deepStrictEqual(await callsFor(commentContext(7, ['windows'])), []);
  assert.deepStrictEqual(await callsFor(commentContext(7, ['needs-info'], true)), []);
});

test('the workflow runs on comments, only for issues that wait for an answer', () => {
  const text = fs.readFileSync(path.join(__dirname, '..', 'workflows', 'triage.yml'), 'utf8');
  assert.match(text, /\n  issue_comment:\n    types: \[created\]/);
  assert.match(text, /if: github\.event_name != 'issue_comment' \|\| contains\(github\.event\.issue\.labels\.\*\.name, 'needs-info'\)/);
});
