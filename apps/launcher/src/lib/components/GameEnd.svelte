<script lang="ts">
  // How the game ended when the player did not close it, or why it did not start (src-tauri/src/game.rs `End`). On every
  // page, until it is closed or the game is started again.
  import { said, tr } from '../i18n.svelte';
  import { app } from '../state.svelte';
  import Icon from './Icon.svelte';
  import DiscordButton from './DiscordButton.svelte';

  let end = $derived(app.game.end);
</script>

{#if end}
  <section class="end" class:warn={end.stopped} role="alert">
    <Icon name="warn" size={20} />
    <div class="text">
      <strong>{said(end.text)}</strong>
      {#if end.code}<span class="faint">{tr('Code {code}', { code: end.code })}</span>{/if}
      {#if end.fatal}<p class="mono">{end.fatal}</p>{/if}
    </div>
    <div class="actions">
      {#if end.next === 'logs'}
        <button class="btn" onclick={() => app.openFolder('logs')}><Icon name="folder" size={16} /> {tr('Open the logs')}</button>
      {:else if end.next === 'setup' && app.page !== 'setup'}
        <button class="btn" onclick={() => (app.page = 'setup')}><Icon name="setup" size={16} /> {tr('Open Setup')}</button>
      {/if}
      <!-- Help from other players and from the maintainer: the project's Discord server, still (no animation on a card
           that reports a problem). -->
      <DiscordButton label={tr('Ask for help on Discord')} animated={false} />
      <button class="btn ghost" onclick={() => (app.game.end = null)}>{tr('Close')}</button>
    </div>
  </section>
{/if}

<style>
  /* A row as the updates' and the consent's (Updates .banner, App .consent), in the colours of Setup's failed result. */
  .end {
    display: flex;
    align-items: center;
    gap: 16px;
    padding: 14px 20px;
    border-bottom: 1px solid var(--line);
    background: var(--err-soft);
    color: var(--err);
  }
  .end.warn {
    background: var(--warn-soft);
    color: var(--warn);
  }
  .end > :global(svg) {
    flex: none;
  }
  .text {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;   /* it can name a file, to be copied */
    user-select: text;
  }
  .text .faint {
    margin-left: 10px;
    white-space: nowrap;
  }
  p {
    margin: 5px 0 0;
    max-width: 680px;
    color: var(--text-dim);
  }
  .actions {
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
    color: var(--text);
  }
</style>
