<script lang="ts">
  import { tr } from '../i18n.svelte';
  import { app } from '../state.svelte';
  import Glyph from './Glyph.svelte';
  import DiscordButton from './DiscordButton.svelte';

  // The device in use: the pad pressed last, or the keyboard and mouse after a key or a click.
  let pad = $derived(app.usedPad);
</script>

<footer class="hints">
  <div class="left">
    {#if pad}
      <span class="pad"><span class="dot"></span>{pad.name}{#if pad.battery !== null}{` · ${pad.battery}%`}{/if}</span>
      {#if app.pads.length > 1}<span class="faint">+{app.pads.length - 1}</span>{/if}
    {:else if app.pads.length}
      <span class="pad"><span class="dot"></span>{tr('Keyboard and mouse')}</span>
      <span class="faint">+{app.pads.length}</span>
    {:else if app.game.running}
      <span class="faint">{tr('The game has the controllers while it runs')}</span>
    {:else}
      <span class="faint">{tr('No controller connected: keyboard and mouse work everywhere')}</span>
    {/if}
  </div>
  <!-- Who makes it and where to find the project: GitHub, Discord and the Sponsor button's page (lib.rs LINKS). -->
  <div class="credits">
    <span class="by">Age of Decomp · iCosiSenpai</span>
    <button class="link" onclick={() => app.openLink('github')}>GitHub</button>
    <DiscordButton small title={tr("Join Senpai's Clubroom on Discord")} />
    <button class="link" onclick={() => app.openLink('sponsor')}>{tr('Support the project')}</button>
  </div>
  <div class="right">
    <span><Glyph button="dpad" family={app.hintPad} /> {tr('Move')}</span>
    <span><Glyph button="a" family={app.hintPad} /> {tr('Select')}</span>
    <span><Glyph button="b" family={app.hintPad} /> {tr('Back')}</span>
    <span><Glyph button="start" family={app.hintPad} /> {tr('Play')}</span>
  </div>
</footer>

<style>
  .hints {
    height: var(--hintbar-h);
    flex: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 18px;
    border-top: 1px solid var(--line);
    background: var(--surface-1);
    font-size: 13px;
    color: var(--text-dim);
  }
  .left,
  .right {
    display: flex;
    align-items: center;
    gap: 16px;
  }
  .credits {
    display: flex;
    align-items: center;
    gap: 4px;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    padding-block: 7px;   /* room for the Discord button's ring (DiscordButton), which this box would cut */
  }
  .by {
    color: var(--text-faint);
    margin-right: 6px;
  }
  .link {
    background: none;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 3px 8px;
    color: var(--text);
    font: inherit;
    cursor: pointer;
  }
  .link:hover,
  .link:focus-visible,
  :global([data-nav='pad']) .link:focus {
    border-color: var(--focus);
    background: var(--focus-soft);
  }
  /* A narrow window keeps the device and the buttons' hints; the credits give way first. */
  @media (max-width: 1100px) {
    .credits {
      display: none;
    }
  }
  .right span {
    display: inline-flex;
    align-items: center;
    gap: 7px;
  }
  .pad {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    color: var(--text);
  }
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--ok);
    box-shadow: 0 0 8px var(--ok);
  }
</style>
