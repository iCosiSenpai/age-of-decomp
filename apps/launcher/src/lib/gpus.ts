// Which graphics card the game will run on, mirrored from the engine (runtime/vk_card.h: card_wanted, card_pick) so the
// launcher names the card the game takes. Change both sides together.

import type { GpuInfo, SettingValues } from './types';

/** The best card of a list, the first of equals: a dedicated one before an integrated one. */
export function bestGpu(gpus: GpuInfo[]): GpuInfo | null {
  return gpus.reduce<GpuInfo | null>((b, g) => (b && b.rank >= g.rank ? b : g), null);
}

/** The best card that can run the game: what Automatic takes. */
const best = (gpus: GpuInfo[]) => bestGpu(gpus.filter((g) => !g.missing));

/** The card a saved name stands for: its label, the one card left of a pair ("name (2)"), or a part of a name in a file
 *  written by hand. Null: that card is not in this PC. */
export function gpuByName(gpus: GpuInfo[], want: string): GpuInfo | null {
  const w = want.toLowerCase();
  const exact = gpus.find((g) => g.label.toLowerCase() === w);
  if (exact) return exact;
  const pair = w.replace(/ \(\d+\)$/, '');
  const fits = gpus.filter((g) => g.name.toLowerCase().includes(w));
  return (pair !== w ? gpus.find((g) => g.name.toLowerCase() === pair) : undefined) ?? best(fits) ?? fits[0] ?? null;
}

/** What the Graphics card row shows as chosen: the saved name, or the card that a number saved by a version up to 0.4.3
 *  stands for (the game writes the name in its place at its next start). Empty: Automatic. */
export function gpuChosen(gpus: GpuInfo[], settings: SettingValues): string {
  return settings.gpu_name ?? (settings.gpu_index ? (gpus[Number(settings.gpu_index)]?.label ?? '') : '');
}

/** The card the game will use; null when none here can run it. */
export function gpuInUse(gpus: GpuInfo[], settings: SettingValues): GpuInfo | null {
  const name = gpuChosen(gpus, settings);
  const chosen = name ? gpuByName(gpus, name) : null;
  return chosen && !chosen.missing ? chosen : best(gpus);
}
