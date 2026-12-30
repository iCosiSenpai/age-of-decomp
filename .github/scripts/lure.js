// Comments that try to get players to run a command ("open PowerShell and paste this", GitHub #148 and #149): run by
// the `lure` job of .github/workflows/triage.yml. Such a comment from someone outside the project is hidden as spam (a
// maintainer can show it again; nothing is deleted) and the issue gets one fixed warning and a label. The text comes
// from the event's payload only and is never written to the log, quoted in a comment or followed.

const { ensureLabels, commentOnce } = require('./triage.js');

const STRANGERS = ['NONE', 'FIRST_TIMER', 'FIRST_TIME_CONTRIBUTOR'];

// Asks to open or use a shell.
const SHELL = /\b(powershell|pwsh|cmd|command prompt|terminal|konsole|mshta|certutil|bitsadmin)\b|\bwin(dows)?( key)?\s*\+\s*[rx]\b/;

// Downloads something or runs a text as a command. The shape of a command, not its name alone: a player who warns
// others ("that one uses iex") is not the one who pastes it.
const SIGNS = [
  /\|\s*(iex|invoke-expression)\b/,
  /\b(iex|invoke-expression)\s*[($&]/,
  /\b(iwr|irm|invoke-webrequest|invoke-restmethod)\b[^\n]{0,30}?(https?:|\$|\(|['"]|\s-ur|\b[a-z0-9-]+\.[a-z]{2,}\/)/,
  /\b(downloadstring|downloadfile|downloaddata|frombase64string)['"]?\s*\)?\s*\(/,
  /\[scriptblock\]::|\bnet\.webclient\b|\[char\]\s*\(?\d/,
  /\s-(e|ec|enc|encodedcommand)\s+[a-z0-9+/]{20,}/,
  /[a-z0-9+]{120,}/,
  /\b(curl|wget)\b[^\n]*\|\s*(sudo\s+)?(sh|bash)\b/,
  /\bmshta\s+['"]?https?:|\bcertutil\b[^\n]*-urlcache|\bbitsadmin\b[^\n]*\/transfer/,
  /\bhttps?:\/\/(bit\.ly|tinyurl\.com|is\.gd|cutt\.ly|rb\.gy|shorturl\.at|goo\.su|t\.ly)\//,
  // A program to run from elsewhere. Archives are left out: players attach their logs as zips.
  /\bhttps?:\/\/(?!github\.com\/icosisenpai\/age-of-decomp\/)[^\s)\]>"']+\.(exe|msi|ps1|bat|cmd|scr|vbs|hta)\b/,
];

// The text as a shell would read it: look-alike letters, invisible characters, escapes and split strings hide a
// command from a plain search.
function plain(text) {
  return text
    .normalize('NFKC')
    .replace(/[\u00ad\u180e\u200b-\u200f\u2060-\u2064\ufeff]/g, '')
    .replace(/[`^]/g, '')
    .replace(/(['"])\s*\+\s*\1/g, '')
    .replace(/''|""/g, '')
    .toLowerCase();
}

// Letters and digits alone: a quote made with GitHub's own button can lose or change Markdown's signs.
const letters = (text) => plain(String(text || '')).replace(/[^\p{L}\p{N}]+/gu, '');

// Players quote the trap to warn others, so a quoted line that is in one of the `earlier` texts is left out. Any other
// one is the writer's own: a command can be posted as a quote too.
function own(body, earlier) {
  const known = earlier.map(letters);
  return String(body || '').split(/\r?\n/)
    .filter((line) => !/^\s*>/.test(line) || !known.some((text) => text.includes(letters(line))))
    .map((line) => line.replace(/^\s*(>\s*)+/, '')).join('\n');
}

function lure(body, earlier = []) {
  const text = plain(own(body, earlier));
  return SHELL.test(text) && SIGNS.some((re) => re.test(text));
}

// What others wrote in the issue before this comment. Its own author's texts do not count: the same trap posted a
// second time, as a quote of the first, is no warning.
async function textsBefore(github, owner, repo, issue, comment) {
  const comments = await github.paginate(github.rest.issues.listComments, { owner, repo, issue_number: issue.number, per_page: 100 });
  const others = (post) => !post.user || !comment.user || post.user.id !== comment.user.id;
  return [issue, ...comments.filter((c) => c.id < comment.id)].filter(others).map((post) => post.body);
}

const WARNING = '**Do not run commands posted here by others.** Something in this issue asks you to paste a command into ' +
  'PowerShell or a terminal. Age of Decomp never needs that: its setup does everything by itself. If you already ran ' +
  'it, disconnect the PC from the internet, run a full antivirus scan and change your passwords from another device.';

async function run({ github, context, core }) {
  const { owner, repo } = context.repo;
  const { issue, comment } = context.payload;
  if (!issue || issue.pull_request) return;
  const post = context.eventName === 'issue_comment' ? comment : issue;
  if (!post || !STRANGERS.includes(post.author_association) || !lure(post.body)) return;
  // An issue's own text cannot be hidden: the warning and the label bring a maintainer there.
  const hidden = context.eventName === 'issue_comment';
  if (hidden && /^[^\S\n]*>/m.test(post.body) && !lure(post.body, await textsBefore(github, owner, repo, issue, comment))) return;
  await ensureLabels(github, owner, repo, ['unsafe-command']);
  await github.rest.issues.addLabels({ owner, repo, issue_number: issue.number, labels: ['unsafe-command'] });
  await commentOnce(github, owner, repo, issue.number, 'lure', WARNING);
  if (hidden) {
    await github.graphql('mutation($id: ID!) { minimizeComment(input: { subjectId: $id, classifier: SPAM }) ' +
      '{ clientMutationId } }', { id: comment.node_id });
  }
  core.info(`issue #${issue.number}: warned about a command to run${hidden ? ', comment hidden' : ''}`);
}

module.exports = run;
module.exports.lure = lure;
module.exports.WARNING = WARNING;
