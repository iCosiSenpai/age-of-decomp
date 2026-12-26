<script lang="ts">
  import { tr } from '../i18n.svelte';
  import { app } from '../state.svelte';
  import { api } from '../api';
  import Glyph from './Glyph.svelte';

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
    <button class="link" onclick={() => api.openLink('github')}>GitHub</button>
    <!-- Discord's own symbol from its brand kit (discord.com/branding, Discord-Symbol-White.svg), unchanged: white on
         Blurple is one of its two colour pairings, at its smallest size (20 px tall); the brand guidelines forbid recolouring,
         outlining, tilting or a glow on it, so the sheen moves over the button behind it. -->
    <button class="link discord" onclick={() => api.openLink('discord')} title={tr("Join Senpai's Clubroom on Discord")}
            aria-label={tr("Join Senpai's Clubroom on Discord")}>
      <svg class="clyde" viewBox="0 0 126.644 96" aria-hidden="true"><path fill="#fff" d="M81.15,0c-1.2376,2.1973-2.3489,4.4704-3.3591,6.794-9.5975-1.4396-19.3718-1.4396-28.9945,0-.985-2.3236-2.1216-4.5967-3.3591-6.794-9.0166,1.5407-17.8059,4.2431-26.1405,8.0568C2.779,32.5304-1.6914,56.3725.5312,79.8863c9.6732,7.1476,20.5083,12.603,32.0505,16.0884,2.6014-3.4854,4.8998-7.1981,6.8698-11.0623-3.738-1.3891-7.3497-3.1318-10.8098-5.1523.9092-.6567,1.7932-1.3386,2.6519-1.9953,20.281,9.547,43.7696,9.547,64.0758,0,.8587.7072,1.7427,1.3891,2.6519,1.9953-3.4601,2.0457-7.0718,3.7632-10.835,5.1776,1.97,3.8642,4.2683,7.5769,6.8698,11.0623,11.5419-3.4854,22.3769-8.9156,32.0509-16.0631,2.626-27.2771-4.496-50.9172-18.817-71.8548C98.9811,4.2684,90.1918,1.5659,81.1752.0505l-.0252-.0505ZM42.2802,65.4144c-6.2383,0-11.4159-5.6575-11.4159-12.6535s4.9755-12.6788,11.3907-12.6788,11.5169,5.708,11.4159,12.6788c-.101,6.9708-5.026,12.6535-11.3907,12.6535ZM84.3576,65.4144c-6.2637,0-11.3907-5.6575-11.3907-12.6535s4.9755-12.6788,11.3907-12.6788,11.4917,5.708,11.3906,12.6788c-.101,6.9708-5.026,12.6535-11.3906,12.6535Z"/></svg>
      <span>Discord</span>
    </button>
    <button class="link" onclick={() => api.openLink('sponsor')}>{tr('Support the project')}</button>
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
    padding-block: 7px;   /* room for the Discord button's ring, which this box would cut */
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
  .link:focus-visible {
    border-color: var(--focus);
    background: var(--focus-soft);
  }
  /* The invite to the project's Discord server (Jay, Discord 2026-12-25: "make the server invite pop out"). Discord's
     colour is its brand's, not a state of this design: it marks the one button that is Discord's. */
  .discord {
    --discord-blurple: #5865f2;
    --discord-blurple-dark: #4752c4;   /* hover and focus: a plain colour, which every WebView draws */
    --discord-ring: rgba(88, 101, 242, 0.6);
    --discord-ring-out: rgba(88, 101, 242, 0);
    position: relative;
    overflow: hidden;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    margin-inline: 4px;   /* the ring spreads 7 px: with the row's gap it stays clear of the buttons beside it */
    padding: 4px 10px;
    background: var(--discord-blurple);
    color: #fff;
    font-weight: 600;
    animation: discord-ring 5s var(--ease) infinite;
  }
  .discord:hover,
  .discord:focus-visible {
    background: var(--discord-blurple-dark);
  }
  /* The ring is a box-shadow: while the button has the focus it stops, so base.css's focus halo shows as on the
     other buttons. */
  .discord:focus-visible {
    animation: none;
  }
  .discord .clyde {
    height: 20px;
    width: auto;
    flex: none;
  }
  .discord .clyde,
  .discord span {
    position: relative;
    z-index: 1;
  }
  /* A light that crosses the button every few seconds, under the symbol and the word (ProgressBar's sheen), and a ring
     that leaves the button's edge at the same time; base.css stops both for a player who asks the system for less
     motion. */
  .discord::after {
    content: '';
    position: absolute;
    inset: 0;
    background: linear-gradient(100deg, transparent 25%, rgba(255, 255, 255, 0.4) 50%, transparent 75%);
    transform: translateX(-110%);
    animation: discord-sheen 5s var(--ease) infinite;
  }
  @keyframes discord-ring {
    0%,
    70% {
      box-shadow: 0 0 0 0 var(--discord-ring);
    }
    100% {
      box-shadow: 0 0 0 7px var(--discord-ring-out);
    }
  }
  @keyframes discord-sheen {
    0%,
    70% {
      transform: translateX(-110%);
    }
    100% {
      transform: translateX(110%);
    }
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
