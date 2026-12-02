/**
 * 快捷键注册表（对照 DeepSeek Harness 的 client/shortcuts 模型化简）。
 *
 * 每个命令有 id、名称和一组默认组合键；用户改过的键位存 localStorage。
 * 匹配逻辑与格式化集中在这里，AppShell 只负责按 id 执行动作。
 */

export interface ShortcutCommand {
  id: string;
  /** i18n key：动作名称。 */
  labelKey: string;
  /** 默认组合键（规范化形式，如 "Ctrl+K"）。 */
  defaults: string;
}

export const SHORTCUT_COMMANDS: ShortcutCommand[] = [
  { id: "shortcutHelp", labelKey: "set.scShortcutHelp", defaults: "Ctrl+/" },
  { id: "newConversation", labelKey: "set.scNewConversation", defaults: "Ctrl+N" },
  { id: "openSettings", labelKey: "set.scOpenSettings", defaults: "Ctrl+," },
  { id: "fontIncrease", labelKey: "set.scFontIncrease", defaults: "Ctrl+=" },
  { id: "fontDecrease", labelKey: "set.scFontDecrease", defaults: "Ctrl+-" },
  { id: "renameConversation", labelKey: "set.scRenameConversation", defaults: "Ctrl+Alt+G" },
  { id: "archiveConversation", labelKey: "set.scArchiveConversation", defaults: "Ctrl+Shift+A" },
  { id: "forkConversation", labelKey: "set.scForkConversation", defaults: "Ctrl+Alt+F" },
  { id: "addWorkspace", labelKey: "set.scAddWorkspace", defaults: "Ctrl+O" },
  { id: "toggleRightSidebar", labelKey: "set.scToggleRightSidebar", defaults: "Ctrl+Alt+B" },
  { id: "newTerminal", labelKey: "set.scNewTerminal", defaults: "Ctrl+`" },
  { id: "closeTab", labelKey: "set.scCloseTab", defaults: "Ctrl+W" },
  { id: "refreshPage", labelKey: "set.scRefreshPage", defaults: "Ctrl+R" },
  { id: "commandPalette", labelKey: "set.scCommandPalette", defaults: "Ctrl+Shift+P" },
  { id: "search", labelKey: "set.scSearch", defaults: "Ctrl+K" },
  { id: "quickOpen", labelKey: "set.scQuickOpen", defaults: "Ctrl+P" },
  { id: "toggleSidebar", labelKey: "set.scToggleSidebar", defaults: "Ctrl+B" },
  { id: "togglePanel", labelKey: "set.scTogglePanel", defaults: "Ctrl+J" },
  { id: "toggleAi", labelKey: "set.scToggleAi", defaults: "Ctrl+I" },
  { id: "presentation", labelKey: "set.scPresentation", defaults: "Ctrl+Alt+P" },
];

const STORAGE_KEY = "codehive-shortcuts";

export type ShortcutBindings = Record<string, string>;

export function defaultBindings(): ShortcutBindings {
  return Object.fromEntries(SHORTCUT_COMMANDS.map((item) => [item.id, item.defaults]));
}

export function loadBindings(): ShortcutBindings {
  const base = defaultBindings();
  if (typeof window === "undefined") return base;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return base;
    const saved = JSON.parse(raw) as ShortcutBindings;
    for (const command of SHORTCUT_COMMANDS) {
      const value = saved[command.id];
      if (typeof value === "string") base[command.id] = value;
    }
  } catch {
    /* 私有模式下忽略 */
  }
  return base;
}

export function saveBindings(bindings: ShortcutBindings): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(bindings));
  } catch {
    /* 忽略 */
  }
}

export function resetBindings(): ShortcutBindings {
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* 忽略 */
  }
  return defaultBindings();
}

/** 把键盘事件规范化成 "Ctrl+Shift+K" 这样的组合键；纯修饰键返回空串。 */
export function comboFromEvent(event: KeyboardEvent): string {
  const parts: string[] = [];
  if (event.ctrlKey || event.metaKey) parts.push("Ctrl");
  if (event.altKey) parts.push("Alt");
  if (event.shiftKey) parts.push("Shift");
  const key = event.key;
  if (["Control", "Meta", "Alt", "Shift"].includes(key)) return "";
  parts.push(key.length === 1 ? key.toUpperCase() : key);
  return parts.join("+");
}

function splitCombo(combo: string): string[] {
  const parts: string[] = [];
  let current = "";
  for (let i = 0; i < combo.length; i += 1) {
    const ch = combo[i];
    if (ch === "+") {
      if (current.trim()) {
        parts.push(current.trim());
        current = "";
      } else if (i === combo.length - 1 || combo[i + 1] === "+") {
        parts.push("+");
        current = "";
        if (combo[i + 1] === "+") i += 1;
      }
    } else {
      current += ch;
    }
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

/** 展示形式："Ctrl+Alt+P" → "Ctrl + Alt + P"；兼容字面 "+" 键。 */
export function formatCombo(combo: string): string {
  if (!combo) return "";
  return splitCombo(combo).join(" + ");
}

/** 比较事件与绑定是否一致（大小写与修饰键顺序无关）。 */
function normalize(combo: string): string {
  return splitCombo(combo)
    .map((part) => (part.length === 1 ? part.toUpperCase() : part.toLowerCase()))
    .sort()
    .join("+");
}

/** 返回命中的命令 id；没有命中返回 null。 */
export function matchShortcut(event: KeyboardEvent, bindings: ShortcutBindings): string | null {
  if (event.repeat) return null;
  const combo = comboFromEvent(event);
  if (!combo) return null;
  const target = normalize(combo);
  for (const command of SHORTCUT_COMMANDS) {
    const binding = bindings[command.id];
    if (binding && normalize(binding) === target) return command.id;
  }
  return null;
}

/** 与其它命令冲突时返回冲突方 id（用于编辑时提示）。 */
export function conflictOf(
  id: string,
  combo: string,
  bindings: ShortcutBindings,
): string | null {
  const target = normalize(combo);
  for (const command of SHORTCUT_COMMANDS) {
    if (command.id === id) continue;
    const binding = bindings[command.id];
    if (binding && normalize(binding) === target) return command.id;
  }
  return null;
}
