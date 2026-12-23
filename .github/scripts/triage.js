// Issue and pull request triage for Age of Decomp (run by .github/workflows/triage.yml through actions/github-script).
// Issues: labels from the issue form (RecompLauncher, Windows, Linux, Steam Deck), one reminder when game files, keys or
// saves are attached, and one request for the version or log a bug report needs. Pull requests: labels from the
// changed paths. It never reads or runs code of a pull request: only the GitHub API is used.

const LABELS = {
  crash: ['b60205', 'Crashes, freezes or does not start'],
  graphics: ['5319e7', 'Picture, resolution, colour or shader problems'],
  controllers: ['0e8a16', 'Controllers, rumble, motion and button layouts'],
  bug: ['d73a4a', "Something isn't working"],
  enhancement: ['a2eeef', 'New feature or request'],
  recomplauncher: ['1d76db', 'Started from or about RecompLauncher'],
  windows: ['0052cc', 'Windows'],
  linux: ['fbca04', 'Linux'],
  'steam-deck': ['c5def5', 'Steam Deck'],
  'needs-info': ['ffb547', 'Waiting for the version or a log from the reporter'],
  'game-files': ['ff5a4f', 'Game files, keys or saves were posted: remove them'],
  engine: ['3fc6ff', 'Engine: compiler and runtime'],
  launcher: ['e7b75a', 'The Age of Decomp launcher'],
  nup: ['bfdadc', 'The NUP reader crate'],
  docs: ['0075ca', 'Documentation'],
  ci: ['ededed', 'Workflows and repository tools'],
  'unsafe-command': ['b60205', 'Someone posted a command for players to run: check it'],
};

// Paths of a pull request → labels (first match per file; several files can add several labels).
const PATH_LABELS = [
  [/^engine\//, 'engine'],
  [/^apps\/launcher\/src\/lib\/settings\/catalog\.json$/, 'recomplauncher'],
  [/^packaging\//, 'recomplauncher'],
  [/^apps\/launcher\//, 'launcher'],
  [/^apps\/nintendo-bridge\//, 'controllers'],
  [/^crates\/aod-nup\//, 'nup'],
  [/^(docs\/|README\.md$|THIRD_PARTY_NOTICES\.md$)/, 'docs'],
  [/^(\.github\/|tools\/)/, 'ci'],
];

const NO_RESPONSE = '_No response_';
const MARK = (kind) => `<!-- aod-triage:${kind} -->`;

// "### Label\n\nvalue" sections of an issue form, by label.
function sections(body) {
  const out = {};
  const parts = String(body || '').split(/^### /m).slice(1);
  for (const part of parts) {
    const nl = part.indexOf('\n');
    const label = (nl < 0 ? part : part.slice(0, nl)).trim();
    const value = (nl < 0 ? '' : part.slice(nl + 1)).trim();
    // An empty code block is what a form field with `render` gave when nothing was written in it.
    out[label] = value === NO_RESPONSE || /^```[\w-]*\s*```$/.test(value) ? '' : value;
  }
  return out;
}

function field(s, ...names) {
  for (const [label, value] of Object.entries(s)) {
    if (names.some((n) => label.toLowerCase().startsWith(n.toLowerCase()))) return value;
  }
  return undefined;
}

// The reports whose form asks for a log, by a question only that form has: the forms' own labels (crash, graphics,
// controllers) are applied by GitHub only when the repository already has them, and it did not.
const FORMS = [['crash', 'When does it happen'], ['graphics', 'What looks wrong'], ['controllers', 'Controller']];

// What an issue body says, as labels and notes (pure: unit-tested by .github/scripts/triage.test.js).
function readIssue(body, labels) {
  const s = sections(body);
  const text = String(body || '');
  const add = new Set();
  for (const [label, question] of FORMS) {
    if (field(s, question) !== undefined) add.add(label);
  }
  const started = field(s, 'Started from') || '';
  if (/recomplauncher/i.test(started) || /recomplauncher/i.test(text)) add.add('recomplauncher');
  const system = [field(s, 'System', 'Operating system', 'OS', 'GPU and driver') || '', started].join(' ');
  if (/steam ?(deck|os)/i.test(system)) add.add('steam-deck');
  if (/linux|steam ?(deck|os)|ubuntu|fedora|arch|mint|bazzite|nobara/i.test(system)) add.add('linux');
  if (/windows|win ?1[01]/i.test(system)) add.add('windows');

  // Links or attachments of game files, keys or saves (never needed; the templates ask not to post them). Only a link
  // or a pasted key counts: players name their .nup and prod.keys when they describe what they did (GitHub #74).
  const files = [];
  const link = (ext) => new RegExp(`https?://[^\\s)\\]>"']*\\.(${ext})\\b`, 'i');
  if (link('nup|nsp|nsz|xci|xcz|nca|nso|nro').test(text)) files.push('game files');
  if (link('keys').test(text) || /\b(header_key|master_key_[0-9a-f]{2}|titlekek_[0-9a-f]{2})\s*=\s*[0-9a-f]{32}/i.test(text)) {
    files.push('keys');
  }
  if (/user-attachments\/files\/[^\s)]*sav[^\s)]*\.(zip|7z|rar)/i.test(text) || /\bsave[^\s)]*\.(zip|7z|rar)\b/i.test(text)) {
    files.push('saves');
  }

  // A bug report with neither a version nor a log can't be followed up.
  const isReport = ['crash', 'graphics', 'controllers', 'bug'].some((l) => labels.includes(l) || add.has(l));
  const missing = [];
  if (isReport) {
    const version = field(s, 'Age of Decomp version');
    if (version !== undefined && !/v?\d+\.\d+\.\d+/.test(version)) missing.push('the Age of Decomp version (for example v0.1.2)');
    // a controller problem seen in the launcher alone has no game log
    const logs = /^launcher/i.test(field(s, 'Where') || '') ? undefined : field(s, 'Logs', 'Game log');
    const attached = /github\.com\/user-attachments\/(files|assets)\//.test(text);
    if (logs !== undefined && !logs && !attached) missing.push('the newest log (`game-*.log` from the game folder\'s `logs`, or `prepare-*.log` for setup)');
  }
  return { add: [...add], files, missing };
}

async function ensureLabels(github, owner, repo, names) {
  for (const name of names) {
    const [color, description] = LABELS[name] || ['ededed', ''];
    try {
      await github.rest.issues.getLabel({ owner, repo, name });
    } catch (e) {
      if (e.status !== 404) throw e;
      try {
        await github.rest.issues.createLabel({ owner, repo, name, color, description });
      } catch (e2) {
        if (e2.status !== 422) throw e2;   // made by a run at the same time
      }
    }
  }
}

async function commentOnce(github, owner, repo, number, kind, text) {
  const comments = await github.paginate(github.rest.issues.listComments, { owner, repo, issue_number: number, per_page: 100 });
  // only a workflow's own comments count: anyone can type the mark into theirs
  if (comments.some((c) => c.user && c.user.type === 'Bot' && (c.body || '').includes(MARK(kind)))) return false;
  await github.rest.issues.createComment({ owner, repo, issue_number: number, body: `${MARK(kind)}\n${text}` });
  return true;
}

async function infoCame(github, owner, repo, number) {
  try {
    await github.rest.issues.removeLabel({ owner, repo, issue_number: number, name: 'needs-info' });
  } catch (e) {
    if (e.status !== 404) throw e;
  }
}

// The reporter answered in a comment: the issue waits for us again, so stale.yml must not close it. Only who wrote the
// comment is read, never what it says; needs-info goes back by hand when the answer was not what is needed.
async function triageComment({ github, context, core }) {
  const { owner, repo } = context.repo;
  const { issue, comment } = context.payload;
  if (!issue || !comment || issue.pull_request) return;
  const labels = (issue.labels || []).map((l) => (typeof l === 'string' ? l : l.name));
  if (!labels.includes('needs-info') || !issue.user || !comment.user || comment.user.id !== issue.user.id) return;
  await infoCame(github, owner, repo, issue.number);
  core.info(`issue #${issue.number}: the reporter answered, needs-info removed`);
}

async function triageIssue({ github, context, core }) {
  const { owner, repo } = context.repo;
  const issue = context.payload.issue;
  if (!issue || issue.pull_request) return;
  const labels = (issue.labels || []).map((l) => (typeof l === 'string' ? l : l.name));
  const r = readIssue(issue.body, labels);
  const add = [...r.add];
  if (r.files.length) add.push('game-files');
  if (r.missing.length) add.push('needs-info');
  const fresh = add.filter((l) => !labels.includes(l));
  if (fresh.length) {
    await ensureLabels(github, owner, repo, fresh);
    await github.rest.issues.addLabels({ owner, repo, issue_number: issue.number, labels: fresh });
  }
  if (r.files.length) {
    await commentOnce(github, owner, repo, issue.number, 'files',
      `Thanks for the report. Please remove the ${r.files.join(', ')} from this issue (edit it and delete the links): ` +
      'Age of Decomp never needs them, and game files, keys and saves must not be shared here. Logs are fine.');
  }
  if (r.missing.length) {
    await commentOnce(github, owner, repo, issue.number, 'needs-info',
      `Thanks for the report. To look into it, please add ${r.missing.join(' and ')}: edit the issue and drag the file in.`);
  } else if (labels.includes('needs-info') && context.payload.action === 'edited') {
    await infoCame(github, owner, repo, issue.number);
  }
  core.info(`issue #${issue.number}: added ${fresh.join(', ') || 'no labels'}`);
}

function pathLabels(files) {
  const out = new Set();
  for (const f of files) {
    for (const [re, label] of PATH_LABELS) {
      if (re.test(f)) { out.add(label); break; }
    }
  }
  return [...out];
}

async function triagePull({ github, context, core }) {
  const { owner, repo } = context.repo;
  const pr = context.payload.pull_request;
  if (!pr) return;
  const files = await github.paginate(github.rest.pulls.listFiles, { owner, repo, pull_number: pr.number, per_page: 100 });
  const have = (pr.labels || []).map((l) => l.name);
  const fresh = pathLabels(files.map((f) => f.filename)).filter((l) => !have.includes(l));
  if (fresh.length) {
    // A pull request from a fork or from Dependabot gets a read-only token under `pull_request`: no label then.
    try {
      await ensureLabels(github, owner, repo, fresh);
      await github.rest.issues.addLabels({ owner, repo, issue_number: pr.number, labels: fresh });
    } catch (e) {
      if (e.status !== 403) throw e;
      core.notice(`pull request #${pr.number}: read-only token, labels left out: ${fresh.join(', ')}`);
      return;
    }
  }
  core.info(`pull request #${pr.number}: added ${fresh.join(', ') || 'no labels'}`);
}

async function run(args) {
  if (args.context.eventName === 'issues') return triageIssue(args);
  if (args.context.eventName === 'issue_comment') return triageComment(args);
  if (args.context.eventName === 'pull_request') return triagePull(args);
}

module.exports = run;
module.exports.readIssue = readIssue;
module.exports.pathLabels = pathLabels;
module.exports.sections = sections;
module.exports.ensureLabels = ensureLabels;
module.exports.commentOnce = commentOnce;
module.exports.LABELS = LABELS;
