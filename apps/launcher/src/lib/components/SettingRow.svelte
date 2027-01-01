<script lang="ts">
  // One setting from catalog.json: label, help, tip (how to set it best), restart badge and the matching control.
  import { tr, trc } from '../i18n.svelte';
  import { app } from '../state.svelte';
  import { padOfValue, padTitle, padValue } from '../controls';
  import { gpuByName, gpuChosen } from '../gpus';
  import type { CatalogSetting, SettingValues } from '../types';
  import Icon from './Icon.svelte';
  import Segmented from './Segmented.svelte';
  import Cycle from './Cycle.svelte';
  import Toggle from './Toggle.svelte';
  import Slider from './Slider.svelte';

  // brief: the label, the help's first sentence and the control (Home's quick settings: the rest stays on the setting's
  // own page)
  let { s, brief = false }: { s: CatalogSetting; brief?: boolean } = $props();
  // the help's first sentence (Latin or CJK full stop), for brief rows
  const firstSentence = (text: string) => text.match(/^.*?(?:[.!?](?=\s|$)|[。！？])/)?.[0] ?? text;

  const valueIn = (settings: SettingValues) => (s.source === 'gpus' ? gpuChosen(app.system?.gpus ?? [], settings) : app.valueIn(settings, s.key));
  let value = $derived(valueIn(app.settings));
  let off = $derived(app.inactive(s));
  let changed = $derived(value !== app.defaultOf(s));
  let waits = $derived(app.waits(s, valueIn));

  let dynamicOptions = $derived.by(() => {
    if (s.source === 'gpus') {
      // The cards that can run the game. A saved one that cannot, or that is not there now, is shown with the reason:
      // the game goes on with the best of the others (runtime/vk_device.c pick_device).
      const gpus = app.system?.gpus ?? [];
      const opts = [
        { value: '', label: tr('Automatic') },
        ...gpus.filter((g) => !g.missing).map((g) => ({ value: g.label, label: g.label })),
      ];
      if (!opts.some((o) => o.value === value)) {
        const known = gpuByName(gpus, value);
        const label = !app.system ? value
          : !known ? tr('{card} (not found)', { card: value })
          : known.missing ? tr('{card} (cannot run the game)', { card: known.label })
          : known.label;
        opts.push({ value, label });
      }
      return opts;
    }
    if (s.source === 'outputs') {
      // One that is not connected stays chosen: the game takes it when it is there (runtime/audout.c out_which).
      const opts = [{ value: '', label: tr('Automatic') }, ...(app.outputs ?? []).map((o) => ({ value: o, label: o }))];
      if (!opts.some((o) => o.value === value)) opts.push({ value, label: app.outputs ? tr('{output} (not connected)', { output: value }) : value });
      return opts;
    }
    if (s.source === 'pads') {
      const opts = [
        { value: 'auto', label: tr('Automatic') },
        { value: 'keyboard', label: tr('Keyboard and mouse') },
        // None leaves player 2 out; player 1 with none would get no input at all (runtime/input.c assign)
        ...(s.key === 'player1_device' ? [] : [{ value: 'none', label: tr('pads|None') }]),
      ];
      // pad:<SDL GUID>:<k>, k counting the connected pads of that GUID from 0 (runtime/input.c pad_value)
      for (const p of app.pads) opts.push({ value: padValue(app.pads, p), label: padTitle(app.pads, p) });
      if (!opts.some((o) => o.value === value)) {
        // A value an older launcher wrote names its pad another way: the game still finds that pad, so it is shown.
        // While the game has the controllers none is listed here.
        const known = padOfValue(app.pads, value);
        opts.push({ value, label: known ? padTitle(app.pads, known) : app.game.running ? tr('The controller you chose') : tr('A controller not connected now') });
      }
      return opts;
    }
    return [];
  });

  let choiceOptions = $derived.by(() => {
    const opts = (s.choices ?? []).map((c) => ({ value: c.value, label: trc(c.label) }));
    // a value the catalogue does not offer: the Steam Deck's own window size, a line written by hand
    if (s.kind === 'choice' && !opts.some((o) => o.value === value)) opts.push({ value, label: value.replace(/^(\d+)x(\d+)$/, '$1 × $2') });
    return opts;
  });
</script>

<div class="row" class:off>
  <div class="text">
    <div class="label">
      {trc(s.label)}
      {#if app.unknown(s.key)}<span class="badge" title={tr('The game you have does not know this setting yet')}>{tr('rebuild')}</span>
      {:else if waits}<span class="badge" title={tr('The running game uses it after a restart')}>{tr('restart')}</span>
      {:else if s.restart}<span class="at-start">{tr('only when the game starts')}</span>{/if}
      {#if changed}<span class="changed" title={tr('Changed from the default')}></span>{/if}
    </div>
    <p class="help">{brief ? firstSentence(trc(s.help)) : trc(s.help)}</p>
    {#if s.tip && !brief}<p class="tip"><Icon name="info" size={16} /> {trc(s.tip)}</p>{/if}
  </div>
  <div class="control">
    {#if s.kind === 'toggle'}
      <Toggle label={trc(s.label)} checked={value === '1'} disabled={off} onchange={(v) => app.set(s.key, v ? '1' : '0')} />
    {:else if s.kind === 'slider'}
      <Slider
        label={trc(s.label)}
        value={Number(value)}
        min={s.min ?? 0}
        max={s.max ?? 100}
        step={s.step ?? 1}
        format={s.format}
        unit={s.unit}
        disabled={off}
        onchange={(v) => app.set(s.key, String(Number(v.toFixed(4))))}
      />
    {:else if s.kind === 'dynamic'}
      <Cycle label={trc(s.label)} options={dynamicOptions} {value} disabled={off} onchange={(v) => app.set(s.key, v)} />
    {:else if choiceOptions.length <= 4}
      <Segmented label={trc(s.label)} options={choiceOptions} {value} disabled={off} onchange={(v) => app.set(s.key, v)} />
    {:else}
      <Cycle label={trc(s.label)} options={choiceOptions} {value} disabled={off} onchange={(v) => app.set(s.key, v)} />
    {/if}
  </div>
</div>

<style>
  .row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px 24px;
    padding: 16px 4px;
    border-bottom: 1px solid var(--line);
  }
  .text {
    flex: 1 1 300px;
    min-width: 0;
  }
  .control {
    flex: 0 1 auto;
    margin-left: auto;
  }
  .row:last-child {
    border-bottom: 0;
  }
  .row.off .text {
    opacity: 0.5;
  }
  .label {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 620;
    font-size: 15.5px;
  }
  .help {
    margin-top: 3px;
    color: var(--text-dim);
    font-size: 13.5px;
    max-width: 62ch;
  }
  /* The page's note (SettingsPage .note) at a row's size. */
  .tip {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    margin-top: 8px;
    padding: 7px 11px;
    max-width: 62ch;
    border-radius: var(--radius-m);
    background: var(--focus-soft);
    color: var(--text);
    font-size: 13.5px;
  }
  .tip :global(svg) {
    flex: none;
    margin-top: 1px;
  }
  .badge {
    font-size: 10.5px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    padding: 2px 7px;
    border-radius: 99px;
    color: var(--warn);
    background: var(--warn-soft);
    font-weight: 700;
  }
  /* A fact about the setting, not a state: no colour of its own. */
  .at-start {
    color: var(--text-faint);
    font-size: 12.5px;
    font-weight: 400;
  }
  .changed {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--focus);
  }
  .control {
    display: flex;
    justify-content: flex-end;
  }
</style>
