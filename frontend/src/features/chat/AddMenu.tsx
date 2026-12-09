import {
  BookmarkPlus,
  Brain,
  ChevronsDownUp,
  Download,
  ListTodo,
  SquareCode,
  Timer,
} from "lucide-react";

import { useEffect, useRef } from "react";

import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";

/**
 * 输入框「/」指令与技能菜单：
 * - 指令区保留常用对话与记忆控制指令（goal、compact、plan、remember、memory、export）
 * - 技能区展示工作区、用户目录及系统内置可用技能列表
 */
export type AddMenuAction =
  | "file"
  | "image"
  | "plan"
  | "goal"
  | "todos"
  | "feedback"
  | "compact"
  | "remember"
  | "memory"
  | "permission"
  | "model"
  | "export"
  | "context";

interface AddMenuItemDef {
  id: AddMenuAction;
  labelKey: string;
  hintKey: string;
  icon: typeof ListTodo;
}

interface AddMenuGroupDef {
  labelKey: string;
  items: AddMenuItemDef[];
}

export const SLASH_GROUPS: AddMenuGroupDef[] = [
  {
    labelKey: "chat.add.group.commands",
    items: [
      { id: "goal", labelKey: "chat.add.goal", hintKey: "chat.add.goalHint", icon: Timer },
      { id: "compact", labelKey: "chat.add.compact", hintKey: "chat.add.compactHint", icon: ChevronsDownUp },
      { id: "plan", labelKey: "chat.add.plan", hintKey: "chat.add.planHint", icon: ListTodo },
      { id: "remember", labelKey: "chat.add.remember", hintKey: "chat.commandRemember", icon: BookmarkPlus },
      { id: "memory", labelKey: "chat.add.memory", hintKey: "chat.commandMemory", icon: Brain },
      { id: "export", labelKey: "chat.add.export", hintKey: "chat.add.exportHint", icon: Download },
    ],
  },
];

/** 斜杠命令名（与参考实现一致：菜单既是 + 也是 / 的候选列表）。 */
export const COMMAND_NAMES: Record<AddMenuAction, string> = {
  file: "file",
  image: "image",
  plan: "plan",
  goal: "goal",
  todos: "todos",
  feedback: "feedback",
  compact: "compact",
  remember: "remember",
  memory: "memory",
  permission: "permission",
  model: "model",
  export: "export",
  context: "context",
};

export type MenuItem =
  | {
      type: "action";
      id: AddMenuAction;
      labelKey: string;
      hintKey: string;
      icon: typeof ListTodo;
      name: string;
    }
  | {
      type: "skill";
      name: string;
      description?: string;
    };

export function getVisibleMenuItems(
  _scope: "slash",
  query: string,
  skills: { name: string; description?: string }[],
  t: (key: string) => string,
): MenuItem[] {
  const needle = query.trim().toLowerCase();

  const items: MenuItem[] = [];

  for (const group of SLASH_GROUPS) {
    for (const item of group.items) {
      const name = COMMAND_NAMES[item.id];
      const match =
        !needle ||
        name.includes(needle) ||
        t(item.labelKey).toLowerCase().includes(needle);
      if (match) {
        items.push({
          type: "action",
          id: item.id,
          labelKey: item.labelKey,
          hintKey: item.hintKey,
          icon: item.icon,
          name,
        });
      }
    }
  }

  if (skills.length) {
    for (const skill of skills) {
      const match =
        !needle ||
        skill.name.toLowerCase().includes(needle) ||
        Boolean(skill.description && skill.description.toLowerCase().includes(needle));
      if (match) {
        items.push({
          type: "skill",
          name: skill.name,
          description: skill.description,
        });
      }
    }
  }

  return items;
}

export function AddMenu({
  open,
  query = "",
  scope = "slash",
  skills = [],
  selectedIndex = 0,
  onClose,
  onSelect,
  onSkill,
}: {
  open: boolean;
  /** 斜杠命令的过滤词（`/comp` 只留 compact）。 */
  query?: string;
  /** 仅用于 `/` 指令与技能列表。 */
  scope?: "slash";
  /** 技能列表。 */
  skills?: { name: string; description?: string }[];
  /** 键盘导航当前选中的扁平项索引。 */
  selectedIndex?: number;
  onClose: () => void;
  onSelect: (action: AddMenuAction) => void;
  onSkill?: (name: string) => void;
}) {
  const { t } = useI18n();
  const panelRef = useRef<HTMLDivElement | null>(null);

  // 点击面板外部才关闭
  useEffect(() => {
    if (!open) return;
    const handler = (event: MouseEvent) => {
      if (panelRef.current?.contains(event.target as Node)) return;
      onClose();
    };
    document.addEventListener("mousedown", handler, true);
    return () => document.removeEventListener("mousedown", handler, true);
  }, [open, onClose]);

  // 当前选中项滚动至可视区域
  useEffect(() => {
    if (!open || !panelRef.current) return;
    const itemEl = panelRef.current.querySelector<HTMLElement>(
      `[data-menu-item-index="${selectedIndex}"]`,
    );
    itemEl?.scrollIntoView({ block: "nearest" });
  }, [open, selectedIndex]);

  if (!open) return null;

  const needle = query.trim().toLowerCase();

  const visibleGroups = SLASH_GROUPS
    .map((group) => ({
      ...group,
      items: group.items.filter((item) => {
        if (!needle) return true;
        const name = COMMAND_NAMES[item.id];
        return name.includes(needle) || t(item.labelKey).toLowerCase().includes(needle);
      }),
    }))
    .filter((group) => group.items.length > 0);

  const matchedSkills = skills.filter((skill) => {
    if (!needle) return true;
    return (
      skill.name.toLowerCase().includes(needle) ||
      Boolean(skill.description && skill.description.toLowerCase().includes(needle))
    );
  });

  let globalIndexCounter = 0;

  return (
    <div
      ref={panelRef}
      data-command-menu
      className="absolute bottom-full left-0 right-0 z-40 mb-2 max-h-[min(60vh,24rem)] overflow-y-auto rounded-xl border border-line-strong bg-[var(--surface-raised)] py-1.5 shadow-[0_12px_36px_-12px_rgba(0,0,0,0.28)]"
    >
      {visibleGroups.map((group, groupIndex) => (
        <div
          key={group.labelKey}
          className={cn(groupIndex > 0 && "mt-1 border-t border-line/60 pt-1")}
        >
          {group.items.map((item) => {
            const Icon = item.icon;
            const currentIndex = globalIndexCounter++;
            const isSelected = scope === "slash" && currentIndex === selectedIndex;
            return (
              <button
                key={item.id}
                type="button"
                data-menu-item-index={currentIndex}
                onMouseDown={(event) => event.preventDefault()}
                onClick={(event) => {
                  event.stopPropagation();
                  onSelect(item.id);
                  if (item.id !== "file") {
                    onClose();
                  }
                }}
                className={cn(
                  "flex w-full cursor-pointer items-center gap-2.5 px-3 py-1.5 text-left transition-colors",
                  isSelected
                    ? "bg-[var(--surface-active)]"
                    : "hover:bg-[var(--surface-hover)]",
                )}
              >
                <Icon className={cn("h-4 w-4 shrink-0", isSelected ? "text-slate-100" : "text-slate-400")} />
                <span className={cn("shrink-0 text-ui font-medium", isSelected ? "text-slate-100" : "text-slate-200")}>
                  {COMMAND_NAMES[item.id]}
                </span>
                <span
                  title={t(item.hintKey)}
                  className="min-w-0 flex-1 truncate text-left text-meta text-slate-500"
                >
                  {t(item.hintKey)}
                </span>
              </button>
            );
          })}
        </div>
      ))}

      {scope === "slash" && matchedSkills.length && onSkill ? (
        <div className={cn(visibleGroups.length > 0 && "mt-1 border-t border-line/60 pt-1")}>
          {matchedSkills.map((skill) => {
            const currentIndex = globalIndexCounter++;
            const isSelected = scope === "slash" && currentIndex === selectedIndex;
            return (
              <button
                key={skill.name}
                type="button"
                data-menu-item-index={currentIndex}
                onMouseDown={(event) => event.preventDefault()}
                onClick={(event) => {
                  event.stopPropagation();
                  onSkill(skill.name);
                  onClose();
                }}
                className={cn(
                  "flex w-full cursor-pointer items-center gap-2.5 px-3 py-1.5 text-left transition-colors",
                  isSelected
                    ? "bg-[var(--surface-active)]"
                    : "hover:bg-[var(--surface-hover)]",
                )}
              >
                <SquareCode className={cn("h-4 w-4 shrink-0", isSelected ? "text-slate-100" : "text-slate-400")} />
                <span className={cn("shrink-0 text-ui font-medium", isSelected ? "text-slate-100" : "text-slate-200")}>
                  {skill.name}
                </span>
                <span
                  title={skill.description ?? ""}
                  className="min-w-0 flex-1 truncate text-left text-meta text-slate-500"
                >
                  {skill.description ?? ""}
                </span>
              </button>
            );
          })}
        </div>
      ) : null}

      {visibleGroups.length === 0 && matchedSkills.length === 0 ? (
        <div className="px-3 py-3 text-center text-micro text-slate-500">
          {t("chat.menuEmpty")}
        </div>
      ) : null}
    </div>
  );
}
