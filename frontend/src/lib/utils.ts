import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

import { currentLocale, tStatic } from "@/i18n";

// Semantic type tokens are declared in styles/index.css. tailwind-merge does
// not know them by default and would treat e.g. "text-micro" as a text color,
// dropping it whenever the same element also sets "text-slate-400".
const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      "font-size": [{ text: ["ui", "meta", "micro", "tiny", "code"] }],
    },
  },
});

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** Primary modifier label for the current platform. */
export const IS_MAC =
  typeof navigator !== "undefined" &&
  /mac|iphone|ipad|ipod/i.test(navigator.platform || navigator.userAgent);

/** "K" -> "Ctrl+K" on Windows/Linux, "⌘K" on macOS. */
export function shortcut(key: string): string {
  return IS_MAC ? `⌘${key}` : `Ctrl+${key}`;
}

/** "P" -> "Ctrl+Alt+P" on Windows/Linux, "⌘⌥P" on macOS. */
export function altShortcut(key: string): string {
  return IS_MAC ? `⌘⌥${key}` : `Ctrl+Alt+${key}`;
}

/** "P" -> "Ctrl+Shift+P" on Windows/Linux, "⇧⌘P" on macOS. */
export function shiftShortcut(key: string): string {
  return IS_MAC ? `⇧⌘${key}` : `Ctrl+Shift+${key}`;
}

function intlLocale() {
  return currentLocale() === "zh" ? "zh-CN" : "en-US";
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 10_000) return `${(value / 1_000).toFixed(1)}k`;
  return new Intl.NumberFormat(intlLocale()).format(value);
}

export function formatDuration(ms: number | null | undefined): string {
  if (!ms || ms < 0) return "—";
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return `${minutes}m ${seconds}s`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(value < 10 && index > 0 ? 1 : 0)} ${units[index]}`;
}

export function timeAgo(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  const diff = Date.now() - date.getTime();
  const seconds = Math.round(diff / 1000);
  if (seconds < 45) return tStatic("time.justNow");
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return tStatic("time.minutes", { count: minutes });
  const hours = Math.round(minutes / 60);
  if (hours < 24) return tStatic("time.hours", { count: hours });
  const days = Math.round(hours / 24);
  if (days < 30) return tStatic("time.days", { count: days });
  return date.toLocaleDateString(intlLocale());
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  return new Date(value).toLocaleString(intlLocale(), {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export const statusTone: Record<string, string> = {
  completed: "text-mint border-mint/25 bg-mint/10",
  passed: "text-mint border-mint/25 bg-mint/10",
  ready: "text-mint border-mint/25 bg-mint/10",
  running: "text-accent border-accent/25 bg-accent/10",
  queued: "text-slate-300 border-line bg-white/5",
  pending: "text-slate-300 border-line bg-white/5",
  waiting_approval: "text-amber border-amber/25 bg-amber/10",
  indexing: "text-amber border-amber/25 bg-amber/10",
  failed: "text-rose border-rose/25 bg-rose/10",
  error: "text-rose border-rose/25 bg-rose/10",
  timeout: "text-amber border-amber/25 bg-amber/10",
  cancelled: "text-slate-400 border-line bg-white/5",
  none: "text-slate-400 border-line bg-white/5",
};

export function languageLabel(language: string | null | undefined): string {
  if (!language) return "Text";
  return language === "python" ? "Python" : language === "java" ? "Java" : language;
}

const EXTENSION_LANGUAGES: Record<string, string> = {
  py: "python",
  java: "java",
  kt: "kotlin",
  kts: "kotlin",
  scala: "scala",
  ts: "typescript",
  tsx: "typescript",
  js: "javascript",
  jsx: "javascript",
  go: "go",
  rs: "rust",
  rb: "ruby",
  php: "php",
  cs: "csharp",
  cpp: "cpp",
  cc: "cpp",
  c: "c",
  h: "c",
  hpp: "cpp",
  sql: "sql",
  sh: "shell",
  bash: "shell",
  yml: "yaml",
  yaml: "yaml",
  json: "json",
  toml: "ini",
  ini: "ini",
  md: "markdown",
  html: "html",
  css: "css",
  vue: "html",
  svelte: "html",
  xml: "xml",
};

/** 从文件路径推断 Monaco 语言；索引外文件（diff 视图）用得到。 */
export function languageForPath(path: string | null | undefined): string | null {
  if (!path) return null;
  const ext = path.split(".").pop()?.toLowerCase();
  return ext ? EXTENSION_LANGUAGES[ext] ?? null : null;
}

export function shortPath(path: string, max = 46): string {
  if (path.length <= max) return path;
  const parts = path.split("/");
  if (parts.length <= 2) return `…${path.slice(-max + 1)}`;
  return `${parts[0]}/…/${parts.slice(-2).join("/")}`;
}

export const LANGUAGE_COLORS: Record<string, string> = {
  python: "var(--color-accent)",
  java: "var(--color-amber)",
  unknown: "var(--muted)",
};
