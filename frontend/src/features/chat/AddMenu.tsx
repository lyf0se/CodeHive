import {
  CircleDot,
  Download,
  MessageSquareShare,
  Paperclip,
  ShieldCheck,
  Sparkles,
  Target,
  ListTodo,
} from "lucide-react";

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
  | "export";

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
];

export function AddMenu({
  open,
  onClose,
  onSelect,
}: {
  open: boolean;
  onClose: () => void;
  onSelect: (action: AddMenuAction) => void;
}) {
  const { t } = useI18n();
  if (!open) return null;

  return (
    <>
      <div className="fixed inset-0 z-30" onClick={onClose} aria-hidden />
      <div className="absolute bottom-full left-0 z-40 mb-2 w-[26rem] max-w-[calc(100vw-2rem)] overflow-hidden rounded-xl border border-line-strong bg-ink-850/98 shadow-[0_24px_60px_-20px_rgba(0,0,0,0.9)] backdrop-blur">
        {GROUPS.map((group, groupIndex) => (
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
                  onClick={() => {
                    onSelect(item.id);
                    onClose();
                  }}
                  className="flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition hover:bg-white/[0.06]"
                >
                  <Icon className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                  <span className="shrink-0 text-[13px] text-slate-200">{t(item.labelKey)}</span>
                  <span className="ml-auto truncate pl-3 text-right text-micro text-slate-500">
                    {t(item.hintKey)}
                  </span>
                </button>
              );
            })}
          </div>
        ))}
      </div>
    </>
  );
}
