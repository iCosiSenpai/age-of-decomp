<script lang="ts">
  import { app } from '../state.svelte';
  import { said, tr } from '../i18n.svelte';
  import Icon from './Icon.svelte';
  let { startup = false }: { startup?: boolean } = $props();
  let busy = $derived(app.prepare.running || app.game.running || app.move.running);
  let info = $derived(app.update.info);
  let recomplauncher = $derived(app.launcher?.recomplauncher ?? false);
  let error = $derived(app.update.error ?? app.update.failed);
</script>

{#if !startup || (app.page !== 'system' && (info?.newer || app.update.installing || app.update.failed))}
  <section class:banner={startup} class="updates" aria-label={tr('Compiler updates')}>
    <div>
      {#if app.update.installing}
        <strong>{tr('Downloading update… {percent}%', { percent: Math.round(app.update.progress * 100) })}</strong>
        <p>{tr('The compiler will restart when the update is ready.')}</p>
      {:else if info?.newer}
        <strong>{tr('Age of Decomp {version} is available', { version: info.latest ?? '' })}</strong>
        <p>{info.available
          ? tr('Update the compiler and engine bundle. Your game, settings and saves are kept. If the engine is new too, the Play page offers to rebuild the game.')
          : app.launcher?.portable
            ? tr('Download it from GitHub and use it in place of this one. Portable is on: first copy the folder “data” and the file “portable.txt” from here into the new one. Your settings are in there, and maybe your game and saves.')
            : tr('Download it from GitHub and use it in place of this one. Your game, settings and saves are kept.')}</p>
      {:else if recomplauncher}
        <strong>{tr('Compiler updates')}</strong>
        <p>{tr('RecompLauncher installs the updates of Age of Decomp.')}</p>
      {:else}
        <strong>{tr('Compiler updates')}</strong>
        <p>{app.update.checking ? tr('Checking for updates…') : info?.latest ? tr('The compiler is up to date.') : info ? tr('No release is available yet.') : tr('Check GitHub for a new compiler version.')}</p>
      {/if}
      {#if error}<p class="error" role="alert">{said(error)}</p>{/if}
      {#if busy && info?.available}<p>{tr('Close the game and wait for setup to finish before updating.')}</p>{/if}
    </div>
    <div class="actions">
      {#if info?.available}
        <button class="btn primary" disabled={busy || app.update.installing} onclick={() => app.installUpdate()}>
          <Icon name="refresh" size={16} /> {tr('Update and restart')}
        </button>
      {:else if info?.newer}
        <button class="btn primary" onclick={() => app.openLink('release')}>{tr('Open the download page')} <Icon name="arrow" size={16} /></button>
      {/if}
      {#if !recomplauncher && (!startup || !info?.newer)}
        <button class="btn" disabled={app.update.checking || app.update.installing} onclick={() => app.checkUpdates()}>
          <Icon name="refresh" size={16} /> {tr('Check for updates')}
        </button>
      {/if}
    </div>
  </section>
{/if}

<style>
  .updates { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 16px; }
  .banner { padding: 14px 20px; border-bottom: 1px solid var(--line); background: var(--surface-2); }
  p { color: var(--text-dim); margin: 5px 0 0; max-width: 680px; overflow-wrap: anywhere; }
  .error { color: var(--err); }
  .actions { display: flex; gap: 10px; flex-wrap: wrap; }
</style>
