// Interface language. English is the source text: every string in the UI is written in English and passed through `tr`,
// which returns the translation for the current language (Italian in ./i18n/it.ts, Russian in ./i18n/ru.ts, Simplified Chinese
// in ./i18n/zh.ts).
// `scripts/check-i18n.mjs` (part of `pnpm check`) fails when an English string has no translation in one of them.
// Pattern from the maintainer's Deluxe8 launcher.

import { it } from './i18n/it';
import { ru } from './i18n/ru';
import { zh } from './i18n/zh';
import type { UiLanguage } from './types';

export type Locale = 'en' | 'it' | 'ru' | 'zh';

const dictionaries: Record<Locale, Record<string, string> | null> = { en: null, it, ru, zh };

let current = $state<Locale>('en');

/**
 * The text `en` in the interface language, with `{name}` placeholders filled from `params`. Reactive in templates.
 * A context prefix tells apart identical English words that translate differently: `tr('vsync|Off')` shows "Off" in
 * English and the `vsync|Off` translation in Italian.
 */
export function tr(en: string, params?: Record<string, string | number>): string {
  const bar = en.indexOf('|');
  let text = dictionaries[current]?.[en] ?? (bar >= 0 ? en.slice(bar + 1) : en);
  if (params) {
    for (const [key, value] of Object.entries(params)) text = text.replaceAll(`{${key}}`, String(value));
  }
  return text;
}

/** The keys with {1}, {2}… in the place of values, each with the pattern its English sentences fit, the longest first. */
const patterns: Partial<Record<Locale, [string, RegExp][]>> = {};
function patternsOf(words: Record<string, string>): [string, RegExp][] {
  return (patterns[current] ??= Object.keys(words)
    .filter((key) => key.includes('{1}'))
    .sort((a, b) => b.length - a.length)
    .map((key) => [key, new RegExp(`^${key.replace(/[.*+?^$()|[\]\\]/g, '\\$&').replace(/\{\d\}/g, '([^]+?)')}$`)]));
}

/**
 * What the backend says (an error, a check's result), in the interface language. It comes in English with its values in
 * it, "Game file not found: D:\\game.nup", and its key has them as {1}, {2}…; a value can be such a sentence itself.
 * check-i18n.mjs finds these sentences in the Rust sources. One without a translation stays English.
 */
export function said(message: unknown): string {
  const text = message instanceof Error ? message.message : String(message);
  const words = dictionaries[current];
  if (!words) return text;
  if (words[text]) return words[text];
  for (const [key, pattern] of patternsOf(words)) {
    const values = pattern.exec(text);
    if (values) return words[key].replace(/\{(\d)\}/g, (_, n) => said(values[Number(n)]));
  }
  return text;
}

/** Catalogue labels and help come from catalog.json (English); they are looked up in the same dictionary. */
export function trc(en: string): string {
  return dictionaries[current]?.[en] ?? en;
}

export function setLocale(l: Locale) {
  current = l;
  if (typeof document !== 'undefined') document.documentElement.lang = l === 'zh' ? 'zh-Hans' : l;
}

/**
 * "auto" means Italian for players in Italy (or San Marino, Vatican City) or with an Italian desktop, Russian with a
 * Russian desktop, Simplified Chinese with a Chinese desktop outside Taiwan, Hong Kong and Macau (as the game's own menu decides), English otherwise.
 */
export function resolveLocale(setting: UiLanguage, system: { language: string; country: string } | null | undefined): Locale {
  if (setting !== 'auto' && Object.hasOwn(dictionaries, setting)) return setting;
  if (!system) return 'en';
  if (system.language === 'zh') return ['TW', 'HK', 'MO'].includes(system.country) ? 'en' : 'zh';
  if (system.language === 'ru') return 'ru';
  return system.language === 'it' || ['IT', 'SM', 'VA'].includes(system.country) ? 'it' : 'en';
}
