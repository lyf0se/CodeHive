import {
  Boxes,
  CircleDot,
  Download,
  MessageSquareShare,
  Paperclip,
  ShieldCheck,
  Sparkles,
  Target,
  ListTodo,
} from "lucide-react";

import { useEffect, useRef } from "react";

import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";

/**
 * 输入框「+」菜单（对照 DeepSeek Harness 的添加菜单）：
 * 分「添加」「指令」两组，每行左侧图标 + 名称，右侧说明。
 */
export type AddMenuAction =
  | "file"
  | "goal"
  | "plan"
  | "feedback"
  | "compact"
  | "permission"
  | "model"
  | "export"
  | "context";

const GROUPS: {
  labelKey: string;
  items: { id: AddMenuAction; labelKey: string; hintKey: string; icon: typeof Paperclip }[];
}[] = [
  {
    labelKey: "chat.add.group.add",
    items: [
      { id: "file", labelKey: "chat.add.file", hintKey: "chat.add.fileHint", icon: Paperclip },
      { id: "goal", labelKey: "chat.add.goal", hintKey: "chat.add.goalHint", icon: Target },
      { id: "plan", labelKey: "chat.add.plan", hintKey: "chat.add.planHint", icon: ListTodo },
      {
        id: "feedback",
        labelKey: "chat.add.feedback",
        hintKey: "chat.add.feedbackHint",
        icon: MessageSquareShare,
      },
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
  goal: "goal",
  plan: "plan",
  feedback: "feedback",
  compact: "compact",
  permission: "permission",
  model: "model",
  export: "export",
  context: "context",
};

export function AddMenu({
  open,
  query = "",
  scope = "slash",
  skills = [],
  onClose,
  onSelect,
  onSkill,
}: {
  open: boolean;
  /** 斜杠命令的过滤词（`/comp` 只留 compact）。 */
  query?: string;
  /** 加号只显示「添加 / 指令」；斜杠显示全部（含上下文与技能）。 */
  scope?: "plus" | "slash";
  /** 技能作为菜单最后一组（原 `/` 菜单的能力不丢）。 */
  skills?: { name: string; description?: string }[];
  onClose: () => void;
  onSelect: (action: AddMenuAction) => void;
  onSkill?: (name: string) => void;
}) {
  const { t } = useI18n();
  const panelRef = useRef<HTMLDivElement | null>(null);

  // 点击面板外部才关闭；不用全屏遮罩，否则真实点击会被它吃掉。
  useEffect(() => {
    if (!open) return;
    const handler = (event: MouseEvent) => {
      if (panelRef.current?.contains(event.target as Node)) return;
      onClose();
    };
    document.addEventListener("mousedown", handler, true);
    return () => document.removeEventListener("mousedown", handler, true);
  }, [open, onClose]);

  if (!open) return null;

  const needle = query.trim().toLowerCase();
  const groups =
    scope === "plus" ? GROUPS.filter((group) => group.labelKey !== "chat.add.group.context") : GROUPS;
  const visible = groups.map((group) => ({
    ...group,
    items: group.items.filter((item) => {
      if (!needle) return true;
      const name = COMMAND_NAMES[item.id];
      return name.includes(needle) || t(item.labelKey).toLowerCase().includes(needle);
    }),
  })).filter((group) => group.items.length > 0);

  return (
    <>
      <div ref={panelRef} data-command-menu className="absolute bottom-full left-0 z-40 mb-2 w-[26rem] max-w-[calc(100vw-2rem)] max-h-[min(60vh,28rem)] overflow-y-auto rounded-xl border border-line-strong bg-ink-850/98 shadow-[0_24px_60px_-20px_rgba(0,0,0,0.9)] backdrop-blur">
        {visible.map((group, groupIndex) => (
          <div
            key={group.labelKey}
            className={cn("py-1.5", groupIndex > 0 && "border-t border-line/60")}
          >
            <div className="px-3 pb-1 pt-1 font-mono text-tiny uppercase tracking-[0.1em] text-slate-500">
              {t(group.labelKey)}
            </div>
            {group.items.map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.id}
                  type="button"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => {
                    onSelect(item.id);
                    onClose();
                  }}
                  className="flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition hover:bg-white/[0.06]"
                >
                  <Icon className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                  <span className="shrink-0 text-[13px] text-slate-200">{t(item.labelKey)}</span>
                  <span className="shrink-0 font-mono text-tiny text-slate-500">
                    {COMMAND_NAMES[item.id]}
                  </span>
                  <span className="ml-auto truncate pl-3 text-right text-micro text-slate-500">
                    {t(item.hintKey)}
                  </span>
                </button>
              );
            })}
          </div>
        ))}
        {scope === "slash" && skills.length && onSkill ? (
          <div className="border-t border-line/60 py-1.5">
            <div className="px-3 pb-1 pt-1 font-mono text-tiny uppercase tracking-[0.1em] text-slate-500">
              {t("chat.skillMenu")}
            </div>
            {skills.slice(0, 6).map((skill) => (
              <button
                key={skill.name}
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => {
                  onSkill(skill.name);
                  onClose();
                }}
                className="flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition hover:bg-white/[0.06]"
              >
                <Sparkles className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                <span className="shrink-0 text-[13px] text-slate-200">{skill.name}</span>
                <span className="ml-auto truncate pl-3 text-right text-micro text-slate-500">
                  {skill.description ?? ""}
                </span>
              </button>
            ))}
            {skills.length > 6 ? (
              <div className="px-3 py-1 text-micro text-slate-600">
                {t("chat.menuMore", { count: skills.length - 6 })}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </>
  );
}
