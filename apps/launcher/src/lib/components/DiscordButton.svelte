<script lang="ts">
  // The invite to the project's Discord server, Senpai's Clubroom (lib.rs LINKS), wherever the launcher shows it: the
  // bottom bar, Home's card and the card of a game that ended badly. Discord's own symbol from its brand kit
  // (discord.com/branding, Discord-Symbol-White.svg), unchanged: white on Blurple is one of the kit's two colour
  // pairings, at its smallest size (20 px tall). The kit forbids recolouring, outlining, tilting, shadows or a glow on
  // the symbol, so what moves is the button behind it.
  import { app } from '../state.svelte';

  let {
    label = 'Discord',
    title = '',
    small = false,      // the bottom bar's size; otherwise the size of the page's other buttons (base.css .btn)
    animated = true,    // a light across the button and a ring from its edge, every few seconds
  }: { label?: string; title?: string; small?: boolean; animated?: boolean } = $props();
</script>

<button class={['discord', { btn: !small, small, animated }]} onclick={() => app.openLink('discord')}
        title={title || undefined} aria-label={title || label}>
  <svg class="clyde" viewBox="0 0 126.644 96" aria-hidden="true"><path fill="#fff" d="M81.15,0c-1.2376,2.1973-2.3489,4.4704-3.3591,6.794-9.5975-1.4396-19.3718-1.4396-28.9945,0-.985-2.3236-2.1216-4.5967-3.3591-6.794-9.0166,1.5407-17.8059,4.2431-26.1405,8.0568C2.779,32.5304-1.6914,56.3725.5312,79.8863c9.6732,7.1476,20.5083,12.603,32.0505,16.0884,2.6014-3.4854,4.8998-7.1981,6.8698-11.0623-3.738-1.3891-7.3497-3.1318-10.8098-5.1523.9092-.6567,1.7932-1.3386,2.6519-1.9953,20.281,9.547,43.7696,9.547,64.0758,0,.8587.7072,1.7427,1.3891,2.6519,1.9953-3.4601,2.0457-7.0718,3.7632-10.835,5.1776,1.97,3.8642,4.2683,7.5769,6.8698,11.0623,11.5419-3.4854,22.3769-8.9156,32.0509-16.0631,2.626-27.2771-4.496-50.9172-18.817-71.8548C98.9811,4.2684,90.1918,1.5659,81.1752.0505l-.0252-.0505ZM42.2802,65.4144c-6.2383,0-11.4159-5.6575-11.4159-12.6535s4.9755-12.6788,11.3907-12.6788,11.5169,5.708,11.4159,12.6788c-.101,6.9708-5.026,12.6535-11.3907,12.6535ZM84.3576,65.4144c-6.2637,0-11.3907-5.6575-11.3907-12.6535s4.9755-12.6788,11.3907-12.6788,11.4917,5.708,11.3906,12.6788c-.101,6.9708-5.026,12.6535-11.3906,12.6535Z"/></svg>
  <span>{label}</span>
</button>

<style>
  /* Discord's colour is its brand's, not a state of this design: it marks the one button that is Discord's (Jay, Discord
     2026-12-25: "make the server invite pop out"). */
  .discord {
    --discord-blurple: #5865f2;
    --discord-blurple-dark: #4752c4;   /* hover and focus: a plain colour, which every WebView draws */
    --discord-ring: rgba(88, 101, 242, 0.6);
    --discord-ring-out: rgba(88, 101, 242, 0);
    position: relative;
    overflow: hidden;
    display: inline-flex;
    align-items: center;
    gap: 8px;
    border: 1px solid var(--discord-blurple);
    background: var(--discord-blurple);
    color: #fff;
    cursor: pointer;
  }
  .discord.small {
    gap: 7px;
    margin-inline: 4px;   /* the ring spreads 7 px: with the row's gap it stays clear of the buttons beside it */
    padding: 4px 10px;
    border-color: transparent;
    border-radius: 6px;   /* as the bar's other links */
    font: inherit;
    font-weight: 600;
  }
  .discord:hover,
  .discord:focus-visible,
  :global([data-nav='pad']) .discord:focus {
    background: var(--discord-blurple-dark);
  }
  /* In the bar its border lights up on hover as the bar's other links do (HintBar .link); a .btn's border does not. */
  .discord.small:hover {
    border-color: var(--focus);
  }
  .discord:focus-visible,
  :global([data-nav='pad']) .discord:focus {
    border-color: var(--focus);
    animation: none;   /* the ring is a box-shadow: while the button has the focus base.css's focus halo shows */
  }
  .clyde {
    height: 20px;
    width: auto;
    flex: none;
  }
  .clyde,
  span {
    position: relative;
    z-index: 1;
  }
  /* A light that crosses the button every few seconds, under the symbol and the word (ProgressBar's sheen), and a ring
     that leaves the button's edge at the same time; base.css stops both for a player who asks for less motion. */
  .animated {
    animation: discord-ring 5s var(--ease) infinite;
  }
  .animated::after {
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
</style>
