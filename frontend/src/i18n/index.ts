import { useCallback } from "react";
import { create } from "zustand";

import { en, zh } from "./messages";

export type Locale = "zh" | "en";

const STORAGE_KEY = "codehive-locale";
const dictionaries: Record<Locale, Record<string, string>> = { zh, en };

function detectLocale(): Locale {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored === "zh" || stored === "en") return stored;
  } catch {
    /* private mode */
  }
  const language = (navigator.language || "zh").toLowerCase();
  return language.startsWith("zh") ? "zh" : "en";
}

function applyDocumentLocale(locale: Locale) {
  document.documentElement.lang = locale === "zh" ? "zh-CN" : "en";
}

function interpolate(text: string, vars?: Record<string, string | number>) {
  if (!vars) return text;
  return Object.entries(vars).reduce(
    (value, [key, replacement]) => value.replaceAll(`{${key}}`, String(replacement)),
    text,
  );
}

export function translate(locale: Locale, key: string, vars?: Record<string, string | number>): string {
  const text = dictionaries[locale][key] ?? dictionaries.zh[key] ?? key;
  return interpolate(text, vars);
}

interface LocaleState {
  locale: Locale;
  setLocale: (locale: Locale) => void;
  toggle: () => void;
}

const initialLocale = typeof window === "undefined" ? "zh" : detectLocale();
if (typeof window !== "undefined") applyDocumentLocale(initialLocale);

export const useLocaleStore = create<LocaleState>((set, get) => ({
  locale: initialLocale,
  setLocale: (locale) => {
    try {
      window.localStorage.setItem(STORAGE_KEY, locale);
    } catch {
      /* ignore */
    }
    applyDocumentLocale(locale);
    set({ locale });
  },
  toggle: () => get().setLocale(get().locale === "zh" ? "en" : "zh"),
}));

export function currentLocale(): Locale {
  return useLocaleStore.getState().locale;
}

/** Translate outside React (formatters, helpers). */
export function tStatic(key: string, vars?: Record<string, string | number>): string {
  return translate(currentLocale(), key, vars);
}

export function useI18n() {
  const locale = useLocaleStore((state) => state.locale);
  const setLocale = useLocaleStore((state) => state.setLocale);
  const t = useCallback(
    (key: string, vars?: Record<string, string | number>) => translate(locale, key, vars),
    [locale],
  );
  return { t, locale, setLocale };
}

export const LOCALE_OPTIONS: { value: Locale; labelKey: string; hintKey: string }[] = [
  { value: "zh", labelKey: "locale.zh", hintKey: "locale.zhHint" },
  { value: "en", labelKey: "locale.en", hintKey: "locale.enHint" },
];
