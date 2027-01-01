<script lang="ts">
  // Setup wizard: Welcome → Game file → Checks → Location → Build → Done, with a step bar on top and an overall
  // progress bar while building. Every step works with a controller.
  import { api, PREPARE_STAGES } from '../api';
  import { bestGpu, gpuInUse } from '../gpus';
  import { said, tr } from '../i18n.svelte';
  import { app } from '../state.svelte';
  import Icon from '../components/Icon.svelte';
  import ProgressBar from '../components/ProgressBar.svelte';
  import Segmented from '../components/Segmented.svelte';
  import type { DiskInfo, NupReport } from '../types';

  let STEPS = $derived([tr('Welcome'), tr('Game file'), tr('Checks'), tr('Location'), tr('Build'), tr('Done')]);
  const NEW_GAME_GB = 25;   // a first setup, with room to play; what a folder needs at least comes with its free space

  // A build that failed or was stopped while the player was on another page opens on its step, which says why. A finished
  // one opens on the last step; one whose game file is no longer where it was opens on the file step.
  let step = $state(app.prepare.running || app.prepare.result === 'error' || app.prepare.result === 'cancelled' ? 4 : app.launcher?.game.status !== 'complete' ? 0 : app.launcher.game.nup_present ? 5 : 1);
  let nup = $state<string | null>(app.launcher?.game.nup ?? null);
  let stale = $derived(app.launcher?.game.status === 'stale');
  // The game is built and plays, by another engine than this version's: the last step offers the rebuild.
  let engineChanged = $derived(app.launcher?.game.status === 'complete' && (app.launcher?.game.engine_changed ?? false));
  let updateNup = $state<string | null>(app.launcher?.game.update_nup ?? null);
  let dlcNup = $state<string | null>(app.launcher?.game.dlc_nup ?? null);
  let output = $state(app.launcher?.game.output ?? '');
  let found = $state<string[]>([]);
  let report = $state<NupReport | null>(null);
  let checking = $state(false);
  let checkError = $state<string | null>(null);
  let disk = $state<DiskInfo | null>(null);
  let showExtra = $state(false);
  let showLog = $state(false);

  let sys = $derived(app.system);
  let gpu = $derived(gpuInUse(sys?.gpus ?? [], app.settings));
  let short = $derived(gpu ? null : bestGpu(sys?.gpus ?? []));   // none can run the game: the one to say why of
  let reqs = $derived(
    sys
      ? [
          { ok: sys.avx2, label: tr('Processor with AVX2'), detail: `${sys.cpu} · ${tr('{n} threads', { n: sys.threads })}` },
          // A card must have Vulkan 1.3 and what the game needs of it (src-tauri/src/system.rs missing): a Vulkan loader
          // alone, or a card that stops at 1.2, does not pass.
          { ok: gpu !== null, label: tr('Vulkan 1.3 graphics'), detail: gpu?.label ?? (short ? tr('{card}: its driver lacks {what}', { card: short.label, what: short.missing ?? '' }) : tr('No GPU found')) },
          { ok: sys.ram_gb >= 15, warn: sys.ram_gb < 31, label: tr('Memory'), detail: `${sys.ram_gb.toFixed(0)} GB (${tr('32 GB recommended')})` },
        ]
      : [],
  );

  // The PC is searched once per visit: with no .nup on it the search would otherwise start again each time it ends.
  let searched = false;
  $effect(() => {
    if (step === 1 && !searched) {
      searched = true;
      api.findNups().then((f) => (found = f)).catch(() => {});
    }
    if (step === 3 && output) {
      // the answer of a folder chosen before cannot stand for the one chosen now (chooseOutput reads it too)
      const dir = output;
      api.diskInfo(dir).then((d) => { if (output === dir) disk = d; }).catch(() => { if (output === dir) disk = null; });
    }
  });

  async function pick(kind: 'game' | 'update' | 'dlc') {
    const path = await api.pickFile(kind === 'game' ? tr('Choose your game file (.nup)') : kind === 'update' ? tr('Choose the update file (.nup)') : tr('Choose the DLC file (.nup)'));
    if (!path) return;
    if (kind === 'game') nup = path;
    else if (kind === 'update') updateNup = path;
    else dlcNup = path;
    report = null;
  }

  // Each check has a number: only the newest one may show its result, so a slow check of a file chosen before cannot
  // pass the file chosen now.
  let checkRun = 0;
  async function runChecks() {
    if (!nup) return;
    const run = ++checkRun;
    step = 2;
    checking = true;
    checkError = null;
    report = null;
    try {
      const result = await api.inspectNup(nup, updateNup);
      if (run === checkRun) report = result;
    } catch (e) {
      if (run === checkRun) checkError = String(e);
    } finally {
      if (run === checkRun) checking = false;
    }
  }

  async function chooseOutput() {
    const dir = await api.pickFolder(tr('Choose where the built game goes'));
    if (dir) {
      output = dir;
      disk = null; // the last folder's free space does not stand for this one
      const info = await api.diskInfo(dir).catch(() => null);
      if (output === dir) disk = info;
    }
  }

  // One build at a time from this page: a second press while the first is being handed to the backend would be
  // refused there and show the running build as failed.
  let submitting = false;
  async function startBuild() {
    if (!nup || submitting) return;
    submitting = true;
    // This step shows what goes wrong from here on, also when the choice of the files cannot be saved.
    app.prepare = { running: true, stage: 1, fraction: 0, elapsed: 0, eta: null, log: [], result: null, error: null, code: null };
    step = 4;
    try {
      app.launcher = await api.setGame(nup, updateNup, dlcNup, output);
      await api.startPrepare();
    } catch (e) {
      app.prepare.running = false;
      app.prepare.result = 'error';
      app.prepare.error = String(e);
    } finally {
      submitting = false;
    }
  }

  $effect(() => {
    if (app.prepare.result === 'done' && step === 4) step = 5;
  });

  function checkLabel(id: string): string {
    switch (id) {
      case 'title':
        return tr('Game');
      case 'version':
        return tr('Update 1.0.3');
      case 'base':
        return tr('Base game');
      case 'exefs':
        return tr('Program code');
      case 'romfs':
        return tr('Game resources');
      case 'end':
        return tr('End of the copy');
      default:
        return id;
    }
  }

  function fmt(s: number | null | undefined): string {
    if (s === null || s === undefined || !isFinite(s)) return '—';
    // Whole seconds first: rounding the seconds alone gave "1 min 60 s" for 119.6 s.
    const t = Math.max(0, Math.round(s));
    const m = Math.floor(t / 60);
    const sec = t % 60;
    return m ? `${m} min ${sec.toString().padStart(2, '0')} s` : `${sec} s`;
  }
  let pct = $derived(Math.round(app.prepare.fraction * 100));
  let diskOk = $derived(!disk || disk.free_gb === null || disk.free_gb >= disk.need_gb);
  let rebuild = $derived(engineChanged && !!nup && !!app.launcher?.game.nup_present);

  // The right game in a copy that is damaged or stopped before its end (aod-nup profile.rs, step "end").
  let badCopy = $derived(!!report && !report.ok && report.steps.every((s) => s.ok || s.id === 'end'));

  // The game is built and only the saves set aside wait to go back (prepare.rs put_back_before_ready): amber, its own
  // caption, not the red of a failed build (round 7 of the 2026-12-03 audit).
  let savesWait = $derived(app.prepare.result === 'error' && app.prepare.code === 'saves-not-back');
  // built, the saves waiting: the stepper ticks Build and shows Done in amber (round 10 of the 2026-12-03 audit)
  let shownStep = $derived(savesWait && step === 4 ? 5 : step);
</script>

<section class="setup">
  <ol class="stepper" aria-label={tr('Setup steps')}>
    {#each STEPS as label, i (label)}
      <li class:done={i < shownStep} class:current={i === shownStep} class:warn={savesWait && i === shownStep}>
        <span class="num">{#if i < shownStep}<Icon name="check" size={14} />{:else}{i + 1}{/if}</span>
        <span class="lbl">{label}</span>
      </li>
    {/each}
  </ol>
  <div class="steptrack"><div class="stepfill" style:width="{(shownStep / (STEPS.length - 1)) * 100}%"></div></div>

  <div class="panel card">
    {#if step === 0 && stale}
      <h2>{tr('Rebuild required')}</h2>
      <p class="lead">{tr('The engine was updated. Rebuild to use it. Your existing game files, settings and saves are kept.')}</p>
      <div class="actions">
        {#if nup && app.launcher?.game.nup_present}
          <button class="btn primary" data-autofocus onclick={startBuild}>{tr('Rebuild the game')} <Icon name="refresh" size={18} /></button>
        {/if}
        <button class="btn" onclick={() => (step = 1)}>{tr('Choose game file')} <Icon name="arrow" size={18} /></button>
      </div>
    {:else if step === 0}
      <h2>{tr('Welcome')}</h2>
      <p class="lead">{tr('Age of Decomp turns your own copy of Hyrule Warriors: Age of Imprisonment into a native PC game. Nothing from the game is included: it is built here, from your file, and stays on this PC.')}</p>
      <ul class="facts">
        <li><Icon name="file" size={18} /> {tr('You need your game as a .nup file with update 1.0.3 (NCM 196608), dumped from your own console.')}</li>
        <li><Icon name="disk" size={18} /> {tr('About {gb} GB free on the drive you choose; about 10 minutes on a fast PC.', { gb: NEW_GAME_GB })}</li>
        <li><Icon name="file" size={18} /> {tr('Your game file is only read, never changed. Keep it where it is: the game reads from it.')}</li>
      </ul>
      <h3 class="sec">{tr('This PC')}</h3>
      <div class="reqs">
        {#each reqs as r (r.label)}
          <div class="req" class:ok={r.ok && !r.warn} class:warn={r.ok && r.warn} class:bad={!r.ok}>
            <Icon name={r.ok ? (r.warn ? 'warn' : 'check') : 'cross'} size={18} />
            <div><div class="rl">{r.label}</div><div class="rd faint">{r.detail}</div></div>
          </div>
        {:else}
          <p class="faint">{tr('Checking this PC…')}</p>
        {/each}
      </div>
      <div class="actions">
        <button class="btn primary" data-autofocus onclick={() => (step = 1)}>{tr('Start')} <Icon name="arrow" size={18} /></button>
      </div>
    {:else if step === 1}
      <h2>{tr('Your game file')}</h2>
      <p class="lead">{tr('Choose the .nup file of your dump. One file with the base game and update 1.0.3 is best; a separate update file works too.')}</p>
      <div class="filebox" class:set={!!nup}>
        <Icon name="file" size={22} />
        <span class="path mono">{nup ?? tr('No file chosen')}</span>
        <button class="btn" data-autofocus onclick={() => pick('game')}>{tr('Choose…')}</button>
      </div>
      {#if found.length}
        <h3 class="sec">{tr('Found on this PC')}</h3>
        <div class="found">
          {#each found as f (f)}
            <button class="btn ghost foundbtn" class:sel={nup === f} onclick={() => { nup = f; report = null; }}><Icon name="file" size={16} /> <span class="mono">{f}</span></button>
          {/each}
        </div>
      {/if}
      <button class="btn ghost extra" onclick={() => (showExtra = !showExtra)}>{showExtra ? '▾' : '▸'} {tr('Separate update or DLC file')}</button>
      {#if showExtra}
        <div class="filebox small">
          <span class="tag">{tr('Update')}</span>
          <span class="path mono">{updateNup ?? tr('Not needed when the game file has the update')}</span>
          <button class="btn" onclick={() => pick('update')}>{tr('Choose…')}</button>
          {#if updateNup}<button class="btn ghost" onclick={() => (updateNup = null)}>{tr('Remove')}</button>{/if}
        </div>
        <div class="filebox small">
          <span class="tag">DLC</span>
          <span class="path mono">{dlcNup ?? tr('Optional')}</span>
          <button class="btn" onclick={() => pick('dlc')}>{tr('Choose…')}</button>
          {#if dlcNup}<button class="btn ghost" onclick={() => (dlcNup = null)}>{tr('Remove')}</button>{/if}
        </div>
      {/if}
      <div class="actions">
        <button class="btn ghost" onclick={() => (step = 0)}><Icon name="back" size={18} /> {tr('Back')}</button>
        <button class="btn primary" disabled={!nup} onclick={runChecks}>{tr('Check the file')} <Icon name="arrow" size={18} /></button>
      </div>
    {:else if step === 2}
      <h2>{tr('Checks')}</h2>
      <p class="lead">{tr('Making sure this is the exact build the engine supports. The file list, the program code and the last file are read; the rest of the copy is checked during the build.')}</p>
      {#if checking}
        <div class="checking"><span class="spinner"></span> {tr('Reading your file…')}</div>
      {:else if checkError}
        <div class="result bad"><Icon name="cross" size={20} /> {said(checkError)}</div>
      {:else if report}
        <ul class="checks">
          {#each report.steps as s (s.id)}
            <li class:ok={s.ok} class:bad={!s.ok}>
              <Icon name={s.ok ? 'check' : 'cross'} size={18} />
              <span class="cl">{checkLabel(s.id)}</span>
              <span class="cd faint">{said(s.detail)}</span>
            </li>
          {/each}
        </ul>
        {#if report.ok}
          <div class="result ok"><Icon name="check" size={20} /> {tr('Everything matches. Build ID {id}.', { id: (report.build_id ?? '').slice(0, 16) })}</div>
        {:else}
          <div class="result bad"><Icon name="warn" size={20} /> {badCopy ? tr('This is the right game, but the copy is damaged: copy the .nup again from your dump.') : tr('This file cannot be used as it is. The game needs the base game and update 1.0.3 (NCM 196608).')}</div>
        {/if}
      {/if}
      <div class="actions">
        <button class="btn ghost" onclick={() => (step = 1)}><Icon name="back" size={18} /> {tr('Back')}</button>
        <button class="btn primary" data-autofocus disabled={!report?.ok} onclick={() => (step = 3)}>{tr('Continue')} <Icon name="arrow" size={18} /></button>
      </div>
    {:else if step === 3}
      <h2>{tr('Where to build')}</h2>
      <p class="lead">{tr('The built game, its resources and your saves go in this folder.')}</p>
      <div class="filebox set">
        <Icon name="folder" size={22} />
        <span class="path mono">{output}</span>
        <button class="btn" onclick={chooseOutput}>{tr('Change…')}</button>
      </div>
      {#if disk}
        {@const need = tr('At least {gb} GB are needed', { gb: Math.ceil(disk.need_gb) })}
        {#if disk.free_gb === null}
          <div class="diskline warn"><Icon name="warn" size={18} /> {tr('The free space there cannot be read')} · {need}</div>
        {:else}
          <div class="diskline" class:bad={!diskOk}>
            <Icon name={diskOk ? 'check' : 'warn'} size={18} />
            {tr('{free} GB free of {total} GB', { free: Math.floor(disk.free_gb), total: Math.round(disk.total_gb ?? 0) })}
            {#if !diskOk}· {need}{/if}
          </div>
        {/if}
        {#if disk.taken}
          <div class="diskline bad"><Icon name="warn" size={18} /> {tr('That folder is not empty. Choose an empty one, or make a new one.')}</div>
        {/if}
      {/if}
      <h3 class="sec">{tr('Options')}</h3>
      <div class="opt">
        <div><div class="rl">{tr('Build speed')}</div><div class="faint">{tr('Automatic uses as many CPU threads as your memory allows.')}</div></div>
        <Segmented
          label={tr('Build speed')}
          options={[{ value: '0', label: tr('Automatic') }, { value: '2', label: '2' }, { value: '4', label: '4' }, { value: '8', label: '8' }]}
          value={String(app.launcher?.ui.jobs ?? 0)}
          onchange={(v) => app.setUi({ jobs: Number(v) })}
        />
      </div>
      <div class="actions">
        <button class="btn ghost" onclick={() => (step = 2)}><Icon name="back" size={18} /> {tr('Back')}</button>
        <button class="btn primary" data-autofocus disabled={!diskOk || !output || disk?.taken} onclick={startBuild}><Icon name="bolt" size={18} /> {tr('Build the game')}</button>
      </div>
    {:else if step === 4}
      <h2>{savesWait ? tr('Built') : tr('Building')}</h2>
      <div class="overall">
        <div class="pct">{pct}%</div>
        <div class="bar-wrap">
          <ProgressBar label={tr('Overall progress')} value={app.prepare.fraction} tone={savesWait ? 'warn' : app.prepare.result === 'error' ? 'err' : app.prepare.result === 'done' ? 'ok' : 'focus'} />
          <div class="times faint">
            <span>{savesWait ? tr('Built: the saves wait to go back') : tr(PREPARE_STAGES[app.prepare.stage - 1]?.label ?? '')}</span>
            {#if !savesWait}<span>{tr('Elapsed')} {fmt(app.prepare.elapsed)} · {tr('Left')} {fmt(app.prepare.eta)}</span>{/if}
          </div>
        </div>
      </div>
      <ol class="stages">
        {#each PREPARE_STAGES as s, i (s.id)}
          {@const n = i + 1}
          <li class:done={n < app.prepare.stage || app.prepare.result === 'done'} class:active={n === app.prepare.stage && app.prepare.running} class:failed={n === app.prepare.stage && app.prepare.result === 'error'}>
            <span class="st">
              {#if n < app.prepare.stage || app.prepare.result === 'done'}<Icon name="check" size={16} />
              {:else if n === app.prepare.stage && app.prepare.running}<span class="spinner small"></span>
              {:else if n === app.prepare.stage && app.prepare.result === 'error'}<Icon name="cross" size={16} />
              {:else}<span class="pending"></span>{/if}
            </span>
            <span>{tr(s.label)}</span>
          </li>
        {/each}
      </ol>
      {#if savesWait}
        <!-- Round 9 of the 2026-12-03 audit: the path can be selected and its folder opened -->
        <div class="result warn">
          <Icon name="warn" size={20} />
          <span class="msg">{app.prepare.error}</span>
          <button class="btn" onclick={() => app.openFolder('kept')}><Icon name="folder" size={16} /> {tr('Open the folder')}</button>
        </div>
      {:else if app.prepare.result === 'error'}
        <div class="result bad"><Icon name="warn" size={20} /> {app.prepare.error ? said(app.prepare.error) : tr('The build stopped.')}</div>
      {:else if app.prepare.result === 'cancelled'}
        <div class="result warn"><Icon name="warn" size={20} /> {tr('Stopped. Finished steps are kept: continuing picks up from there.')}</div>
      {/if}
      <button class="btn ghost extra" onclick={() => (showLog = !showLog)}>{showLog ? '▾' : '▸'} {tr('Details')}</button>
      {#if showLog}
        <pre class="log mono">{app.prepare.log.join('\n')}</pre>
      {/if}
      <div class="actions">
        {#if app.prepare.running}
          <button class="btn danger" onclick={() => api.cancelPrepare()}>{tr('Stop')}</button>
        {:else}
          <button class="btn ghost" onclick={() => (step = 3)}><Icon name="back" size={18} /> {tr('Back')}</button>
          <button class="btn primary" data-autofocus disabled={!nup} onclick={startBuild}><Icon name="refresh" size={18} /> {savesWait ? tr('Put the saves back') : tr('Continue the build')}</button>
        {/if}
      </div>
    {:else}
      <div class="donebox">
        <div class="seal"><Icon name="check" size={44} /></div>
        <h2>{tr('Ready to play')}</h2>
        <p class="lead">{tr('The game is built for this PC. Settings can be changed any time, here or in game with Esc.')}</p>
        {#if engineChanged}
          <div class="result warn"><Icon name="refresh" size={20} /> {tr('The engine was updated since your game was built. Rebuild to get its fixes: your game files, settings and saves are kept. The game you have still plays.')}</div>
        {/if}
        <div class="actions center">
          {#if rebuild}
            <button class="btn primary" data-autofocus disabled={app.game.running || app.move.running} onclick={startBuild}><Icon name="refresh" size={18} /> {tr('Rebuild the game')}</button>
          {/if}
          <button class="btn" class:primary={!rebuild} data-autofocus onclick={() => (app.page = 'home')}><Icon name="play" size={18} /> {tr('Go to Play')}</button>
          <button class="btn" onclick={() => (app.page = 'display')}>{tr('Settings')}</button>
          <button class="btn ghost" onclick={() => (step = 1)}>{tr('Build again')}</button>
        </div>
      </div>
    {/if}
  </div>
</section>

<style>
  .setup {
    display: flex;
    flex-direction: column;
    gap: 14px;
    max-width: 980px;
  }
  .stepper {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-template-columns: repeat(6, 1fr);
    gap: 6px;
  }
  .stepper li {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--text-faint);
    font-size: 13.5px;
    font-weight: 600;
  }
  .num {
    width: 26px;
    height: 26px;
    flex: none;
    border-radius: 50%;
    display: grid;
    place-items: center;
    border: 1.5px solid var(--line-strong);
    font-size: 12.5px;
  }
  .stepper li.current {
    color: var(--text);
  }
  .stepper li.current .num {
    border-color: var(--focus);
    color: var(--focus);
    box-shadow: 0 0 0 4px var(--focus-soft);
  }
  .stepper li.warn .num {
    border-color: var(--warn);
    color: var(--warn);
    box-shadow: 0 0 0 4px var(--warn-soft);
  }
  .stepper li.done {
    color: var(--text-dim);
  }
  .stepper li.done .num {
    background: var(--ok);
    border-color: var(--ok);
    color: #062014;
  }
  .steptrack {
    height: 4px;
    border-radius: 2px;
    background: var(--surface-3);
    overflow: hidden;
  }
  .stepfill {
    height: 100%;
    background: linear-gradient(90deg, var(--ok), var(--focus));
    transition: width 360ms var(--ease);
  }
  .panel {
    padding: 28px 30px;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .lead {
    color: var(--text-dim);
    font-size: 15.5px;
    max-width: 75ch;
  }
  .sec {
    margin-top: 6px;
    font-size: 14px;
    color: var(--text-dim);
    text-transform: uppercase;
    letter-spacing: 0.08em;
  }
  .facts {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .facts li {
    display: flex;
    align-items: flex-start;
    gap: 10px;
  }
  .reqs {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 10px;
  }
  .req {
    display: flex;
    gap: 10px;
    padding: 12px 14px;
    border-radius: var(--radius-m);
    background: var(--surface-3);
    border: 1px solid var(--line);
  }
  .req.ok {
    color: var(--ok);
  }
  .req.warn {
    color: var(--warn);
  }
  .req.bad {
    color: var(--err);
  }
  .rl {
    color: var(--text);
    font-weight: 620;
  }
  .rd {
    font-size: 12.5px;
  }
  .actions {
    display: flex;
    justify-content: space-between;
    gap: 12px;
    margin-top: 8px;
  }
  .actions.center {
    justify-content: center;
  }
  .filebox {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 14px 16px;
    border-radius: var(--radius-m);
    border: 1.5px dashed var(--line-strong);
    background: var(--surface-1);
  }
  .filebox.set {
    border-style: solid;
    border-color: rgba(63, 198, 255, 0.45);
  }
  .filebox.small {
    padding: 10px 14px;
  }
  .path {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text-dim);
  }
  .tag {
    font-size: 12px;
    font-weight: 700;
    padding: 2px 8px;
    border-radius: 6px;
    background: var(--surface-4);
  }
  .found {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .foundbtn {
    justify-content: flex-start;
  }
  .foundbtn.sel {
    border-color: var(--focus);
  }
  .extra {
    align-self: flex-start;
  }
  .checks {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .checks li {
    display: grid;
    grid-template-columns: 24px 170px 1fr;
    align-items: center;
    gap: 8px;
    padding: 10px 12px;
    border-radius: var(--radius-m);
    background: var(--surface-3);
  }
  .checks li.ok {
    color: var(--ok);
  }
  .checks li.bad {
    color: var(--err);
  }
  .cl {
    color: var(--text);
    font-weight: 600;
  }
  .result {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 14px 16px;
    border-radius: var(--radius-m);
    font-weight: 600;
  }
  .result.ok {
    background: var(--ok-soft);
    color: var(--ok);
  }
  .result.bad {
    background: var(--err-soft);
    color: var(--err);
  }
  .result.warn {
    background: var(--warn-soft);
    color: var(--warn);
  }
  /* the icon keeps its size beside a message of several lines (round 9) */
  .result :global(svg) {
    flex-shrink: 0;
  }
  .result .msg {
    flex: 1;
    user-select: text;
  }
  .result .btn {
    flex: none;
  }
  .checking {
    display: flex;
    align-items: center;
    gap: 12px;
    color: var(--text-dim);
  }
  .spinner {
    width: 20px;
    height: 20px;
    border-radius: 50%;
    border: 2.5px solid var(--surface-4);
    border-top-color: var(--focus);
    animation: spin 0.8s linear infinite;
    display: inline-block;
  }
  .spinner.small {
    width: 14px;
    height: 14px;
    border-width: 2px;
  }
  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
  .diskline {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--ok);
  }
  .diskline.bad {
    color: var(--err);
  }
  .diskline.warn {
    color: var(--warn);
  }
  .opt {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 20px;
    padding: 12px 0;
    border-bottom: 1px solid var(--line);
  }
  .overall {
    display: flex;
    align-items: center;
    gap: 20px;
  }
  .pct {
    font-family: var(--font-display);
    font-size: 44px;
    font-weight: 700;
    min-width: 120px;
    color: var(--gold);
  }
  .bar-wrap {
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .times {
    display: flex;
    justify-content: space-between;
    font-size: 13px;
  }
  .stages {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 8px 20px;
  }
  .stages li {
    display: flex;
    align-items: center;
    gap: 10px;
    color: var(--text-faint);
    padding: 6px 0;
  }
  .stages li.done {
    color: var(--text-dim);
  }
  .stages li.done .st {
    color: var(--ok);
  }
  .stages li.active {
    color: var(--text);
    font-weight: 600;
  }
  .stages li.failed {
    color: var(--err);
  }
  .st {
    width: 18px;
    display: grid;
    place-items: center;
  }
  .pending {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    border: 1.5px solid var(--line-strong);
  }
  .log {
    max-height: 220px;
    overflow: auto;
    padding: 12px;
    border-radius: var(--radius-m);
    background: #07080b;
    border: 1px solid var(--line);
    color: var(--text-dim);
    white-space: pre-wrap;
    user-select: text;
    margin: 0;
  }
  .donebox {
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
    gap: 14px;
    padding: 20px 0;
  }
  .seal {
    width: 92px;
    height: 92px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    color: #062014;
    background: radial-gradient(circle, #7ef0b0, var(--ok));
    box-shadow: 0 0 40px rgba(79, 209, 139, 0.35);
  }
</style>
