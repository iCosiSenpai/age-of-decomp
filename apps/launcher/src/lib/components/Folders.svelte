<script lang="ts">
  // The System page's folders: where the game, its saves and the launcher's data are, what they take, and the two things
  // that change it: moving the game, and keeping the launcher's data beside the program (src-tauri/src/folders.rs).
  import { onMount } from 'svelte';
  import { api } from '../api';
  import { said, tr } from '../i18n.svelte';
  import { app } from '../state.svelte';
  import type { Folder, Folders } from '../types';
  import Icon from './Icon.svelte';
  import ProgressBar from './ProgressBar.svelte';
  import Toggle from './Toggle.svelte';

  let info = $state<Folders | null>(null);
  let asking = $state(false);      // the folder window is open, or the backend looks at the folder chosen in it
  let switching = $state(false);   // Portable: the launcher's data is on its way, and the launcher starts again after it

  let game = $derived(app.launcher?.game);
  // RecompLauncher moves its games itself.
  let movable = $derived(!app.launcher?.recomplauncher && !!game && game.status !== 'none');
  let percent = $derived(Math.round(app.move.progress * 100));

  const read = () => api.folders().then((f) => (info = f)).catch(() => {});
  onMount(read);

  async function chooseFolder() {
    asking = true;
    try {
      const to = await api.pickFolder(tr('Choose the new folder of the game'));
      if (to) await app.planMove(to);
    } finally { asking = false; }
  }

  async function move() {
    await app.moveGame();
    void read();
  }

  async function setPortable(on: boolean) {
    switching = true;
    try { await api.setPortable(on); }
    catch (e) { app.toast(said(e), 'err'); }
    switching = false;
    void read();
  }

  function size(folder: Folder | undefined): string {
    if (!folder) return tr('Measuring…');
    const bytes = folder.bytes;
    if (bytes === null) return '—';
    if (bytes >= 2 ** 30) return `${(bytes / 2 ** 30).toFixed(1)} GB`;
    return bytes >= 2 ** 20 ? `${Math.round(bytes / 2 ** 20)} MB` : `${Math.ceil(bytes / 1024)} KB`;
  }
</script>

{#snippet row(label: string, kind: 'game' | 'saves' | 'data', folder: Folder | undefined, path: string)}
  <div class="row">
    <div class="text">
      <div class="l">{label} <span class="faint">{size(folder)}</span></div>
      <div class="mono path">{folder?.path ?? path}</div>
    </div>
    <div class="actions">
      {#if kind === 'game' && movable && !app.move.plan && !app.move.running}
        <button class="btn" disabled={app.busy || asking} onclick={chooseFolder}>{tr('Move the game…')}</button>
      {/if}
      <button class="btn" aria-label="{tr('Open')}: {label}" onclick={() => app.openFolder(kind)}><Icon name="folder" size={16} /> {tr('Open')}</button>
    </div>
  </div>
{/snippet}

<div class="card">
  <h3>{tr('Folders')}</h3>
  {@render row(tr('Game folder'), 'game', info?.game, game?.output ?? '—')}
  {#if app.move.plan}
    <!-- A question of the launcher's (SettingsPage's download): two plain buttons, the refusal first. -->
    <div class="ask">
      <p class="help">
        {app.move.plan.copy
          ? tr('The game goes to {path}, with its saves, settings and mods. That is another drive: {size} are copied and compared first, and only then removed from the old folder.', { size: size({ path: '', bytes: app.move.plan.bytes }), path: app.move.plan.to })
          : tr('The game goes to {path}, with its saves, settings and mods. It is on the same drive, so it takes only a moment.', { path: app.move.plan.to })}
      </p>
      <div class="actions">
        <button class="btn" data-autofocus onclick={() => (app.move.plan = null)}>{tr('Cancel')}</button>
        <button class="btn" disabled={app.busy} onclick={move}>{tr('Move the game')}</button>
      </div>
    </div>
  {:else if app.move.running}
    <div class="ask">
      <strong>{tr('Moving the game… {percent}%', { percent })}</strong>
      <div class="bar"><ProgressBar label={tr('Moving the game')} value={app.move.progress} /></div>
      <div class="actions">
        <button class="btn danger" data-autofocus onclick={() => api.stopGame().catch((e) => app.toast(said(e), 'err'))}>{tr('Stop')}</button>
      </div>
    </div>
  {:else if movable && app.busy}
    <p class="help">{tr('Close the game and wait for setup to finish before moving it.')}</p>
  {/if}
  {#if app.move.error}<p class="error" role="alert">{said(app.move.error)}</p>{/if}
  {#if app.move.left}<p class="warn" role="status"><Icon name="warn" size={16} /> {tr('The old folder could not be removed whole. You can delete it yourself: {path}', { path: app.move.left })}</p>{/if}
  {@render row(tr('Saves'), 'saves', info?.saves, '')}
  {@render row(tr('Launcher data'), 'data', info?.data, app.launcher?.data_dir ?? '')}
  {#if info?.portable}
    <div class="row">
      <div class="text">
        <div class="l">{tr('Portable')}</div>
        <div class="faint">{tr('Keeps the launcher’s settings, logs and NVIDIA’s files in a “data” folder next to Age of Decomp; the game stays where it is. The launcher starts again when you change this.')}</div>
        {#if !info.portable.possible}<div class="warn"><Icon name="warn" size={16} /> {tr('Not possible here: the folder of Age of Decomp cannot be written to. Unpack Age of Decomp into a folder of yours (on Linux the .tar.xz, not the AppImage).')}</div>{/if}
      </div>
      <Toggle label={tr('Portable')} checked={info.portable.on} disabled={!info.portable.possible || switching || app.busy || app.dlss.downloading || app.fg.downloading} onchange={setPortable} />
    </div>
  {/if}
  <div class="folders">
    <button class="btn" onclick={() => app.openFolder('logs')}><Icon name="folder" size={16} /> {tr('Logs')}</button>
    <button class="btn" onclick={() => app.openFolder('mods')}><Icon name="folder" size={16} /> {tr('Mods')}</button>
  </div>
  <dl class="facts">
    <dt>{tr('Game file')}</dt><dd class="mono">{game?.nup ?? '—'}</dd>
    <dt>{tr('Engine')}</dt><dd class="mono">{app.launcher?.engine_dir ?? tr('not found')}</dd>
  </dl>
  <button class="btn ghost" onclick={() => (app.page = 'setup')}><Icon name="refresh" size={16} /> {tr('Check or rebuild the game')}</button>
</div>

<style>
  /* The card, its rows and its facts as System's. */
  .card {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 20px;
    padding: 8px 0;
    border-bottom: 1px solid var(--line);
  }
  .text {
    min-width: 0;
  }
  .l {
    font-weight: 620;
  }
  .l .faint {
    margin-left: 6px;
    font-weight: 400;
  }
  .path {
    color: var(--text-dim);
    overflow-wrap: anywhere;
    user-select: text;
  }
  .actions,
  .folders {
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
  }
  .row .actions {
    flex: none;
  }
  /* What the Display page's download block is under its row (SettingsPage .dlss). */
  .ask {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 10px;
    padding: 0 0 16px;
    border-bottom: 1px solid var(--line);
  }
  .bar {
    align-self: stretch;
  }
  .help {
    color: var(--text-dim);
    font-size: 13.5px;
    max-width: 62ch;
    overflow-wrap: anywhere;
  }
  .error,
  .warn {
    color: var(--err);
    max-width: 680px;
    overflow-wrap: anywhere;
    user-select: text;
  }
  .warn {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    color: var(--warn);
  }
  .warn :global(svg) {
    flex: none;
    margin-top: 2px;
  }
  .facts {
    display: grid;
    grid-template-columns: 140px 1fr;
    gap: 6px 14px;
    margin: 4px 0;
  }
  dt {
    color: var(--text-faint);
  }
  dd {
    margin: 0;
    overflow-wrap: anywhere;
    user-select: text;
  }
</style>
