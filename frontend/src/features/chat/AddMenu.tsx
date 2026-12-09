import {
  Boxes,
  CircleDot,
  Download,
  ImagePlus,
  ListTodo,
  Paperclip,
  ShieldCheck,
  Sparkles,
  Target,
} from "lucide-react";

import { useEffect, useRef } from "react";

import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";

/**
 * 输入框「+」菜单与「/」指令菜单：
 * 分「添加」「指令」「上下文」三组，加号只显示添加与指令，斜杠展示全部及技能。
 */
export type AddMenuAction =
  | "file"
  | "image"
  | "plan"
  | "goal"
  | "todos"
  | "feedback"
  | "compact"
  | "permission"
  | "model"
  | "export"
  | "context";

type MenuScope = "plus" | "slash";

interface AddMenuItemDef {
  id: AddMenuAction;
  labelKey: string;
  hintKey: string;
  icon: typeof Paperclip;
  /** 限定出现的触发入口；缺省表示 `+` 与 `/` 均展示。 */
  scopes?: readonly MenuScope[];
}

export const GROUPS: {
  labelKey: string;
  items: AddMenuItemDef[];
}[] = [
  {
    labelKey: "chat.add.group.add",
    items: [
      { id: "file", labelKey: "chat.add.file", hintKey: "chat.add.fileHint", icon: Paperclip },
      {
        id: "image",
        labelKey: "chat.add.image",
        hintKey: "chat.add.imageHint",
        icon: ImagePlus,
        scopes: ["plus"],
      },
      { id: "plan", labelKey: "chat.add.plan", hintKey: "chat.add.planHint", icon: ListTodo },
      { id: "goal", labelKey: "chat.add.goal", hintKey: "chat.add.goalHint", icon: Target },
      { id: "todos", labelKey: "chat.add.todos", hintKey: "chat.add.todosHint", icon: ListTodo },
    ],
  },
  {
    labelKey: "chat.add.group.commands",
    items: [
      { id: "compact", labelKey: "chat.add.compact", hintKey: "chat.add.compactHint", icon: CircleDot },
      {
        id: "permission",
        labelKey: "chat.add.permission",
        hintKey: "chat.add.permissionHint",
        icon: ShieldCheck,
      },
      { id: "model", labelKey: "chat.add.model", hintKey: "chat.add.modelHint", icon: Sparkles },
      { id: "export", labelKey: "chat.add.export", hintKey: "chat.add.exportHint", icon: Download },
    ],
  },
  {
    labelKey: "chat.add.group.context",
    items: [
      {
        id: "context",
        labelKey: "chat.add.context",
        hintKey: "chat.add.contextHint",
        icon: Boxes,
      },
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
      icon: typeof Paperclip;
      name: string;
    }
  | {
      type: "skill";
      name: string;
      description?: string;
    };

export function getVisibleMenuItems(
  scope: "plus" | "slash",
  query: string,
  skills: { name: string; description?: string }[],
  t: (key: string) => string,
): MenuItem[] {
  const needle = query.trim().toLowerCase();
  const groups =
    scope === "plus"
      ? GROUPS.filter((group) => group.labelKey !== "chat.add.group.context")
      : GROUPS;

  const items: MenuItem[] = [];

  for (const group of groups) {
    for (const item of group.items) {
      if (item.scopes && !item.scopes.includes(scope)) continue;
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

  if (scope === "slash" && skills.length) {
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
  /** 加号只显示「添加 / 指令」；斜杠显示全部（含上下文与技能）。 */
  scope?: "plus" | "slash";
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
  const groups =
    scope === "plus"
      ? GROUPS.filter((group) => group.labelKey !== "chat.add.group.context")
      : GROUPS;

  const visibleGroups = groups
    .map((group) => ({
      ...group,
      items: group.items.filter((item) => {
        if (item.scopes && !item.scopes.includes(scope)) return false;
        if (!needle) return true;
        const name = COMMAND_NAMES[item.id];
        return name.includes(needle) || t(item.labelKey).toLowerCase().includes(needle);
      }),
    }))
    .filter((group) => group.items.length > 0);

  const matchedSkills =
    scope === "slash"
      ? skills.filter((skill) => {
          if (!needle) return true;
          return (
            skill.name.toLowerCase().includes(needle) ||
            Boolean(skill.description && skill.description.toLowerCase().includes(needle))
          );
        })
      : [];

  let globalIndexCounter = 0;

  return (
    <div
      ref={panelRef}
      data-command-menu
      className="absolute bottom-full left-0 z-40 mb-2 w-[26rem] max-w-[calc(100vw-2rem)] max-h-[min(60vh,28rem)] overflow-y-auto rounded-lg border border-line-strong bg-[var(--surface-raised)] shadow-[0_24px_60px_-20px_rgba(0,0,0,0.9)] backdrop-blur"
    >
      {visibleGroups.map((group, groupIndex) => (
        <div
          key={group.labelKey}
          className={cn("py-1.5", groupIndex > 0 && "border-t border-line/60")}
        >
          <div className="px-3 pb-1 pt-1 font-mono text-micro text-slate-500">
            {t(group.labelKey)}
          </div>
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
                  "flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition",
                  isSelected
                    ? "bg-accent/12"
                    : "hover:bg-[var(--surface-active)]",
                )}
              >
                <Icon className={cn("h-3.5 w-3.5 shrink-0", isSelected ? "text-accent" : "text-slate-400")} />
                <span className={cn("shrink-0 text-ui", isSelected ? "font-medium text-slate-100" : "text-slate-300")}>
                  {t(item.labelKey)}
                </span>
                <span className="shrink-0 font-mono text-micro text-slate-500">
                  /{COMMAND_NAMES[item.id]}
                </span>
                <span
                  title={t(item.hintKey)}
                  className="ml-auto min-w-0 truncate pl-3 text-right text-micro text-slate-500"
                >
                  {t(item.hintKey)}
                </span>
              </button>
            );
          })}
        </div>
      ))}

      {scope === "slash" && matchedSkills.length && onSkill ? (
        <div className={cn("py-1.5", visibleGroups.length > 0 && "border-t border-line/60")}>
          <div className="px-3 pb-1 pt-1 font-mono text-micro text-slate-500">
            {t("chat.skillMenu")}
          </div>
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
                  "flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition",
                  isSelected
                    ? "bg-accent/12"
                    : "hover:bg-[var(--surface-active)]",
                )}
              >
                <Sparkles className={cn("h-3.5 w-3.5 shrink-0", isSelected ? "text-accent" : "text-slate-400")} />
                <span className={cn("shrink-0 text-ui", isSelected ? "font-medium text-slate-100" : "text-slate-300")}>
                  /{skill.name}
                </span>
                <span
                  title={skill.description ?? ""}
                  className="ml-auto min-w-0 truncate pl-3 text-right text-micro text-slate-500"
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
