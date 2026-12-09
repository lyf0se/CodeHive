import { Loader2, Plus, X } from "lucide-react";

import { useI18n } from "@/i18n";
import type { Conversation } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * H5 第三刀 ③（docs/56）：AI 面板「会话标签页」区块 seat（props-only）。
 *
 * 从 AiPanel 巨石中整体迁出的 JSX，DOM 输出与迁移前完全一致。标签列表、
 * 当前会话、已读位点（readMap）与会话标题映射由编排层注入；未读小圆点、
 * pending 禁用态等派生逻辑保持原表达式不变。切换 / 关闭 / 新建全部通过
 * 回调上抛，本组件不发请求、不订阅 store。
 */
export function SessionTabsSeat({
  tabs,
  conversationById,
  readMap,
  conversationId,
  pending,
  onSwitchTab,
  onCloseTab,
  onNewSession,
}: {
  tabs: { id: string; title: string }[];
  conversationById: Map<string, Conversation>;
  /** 已读位点：conversationId -> 最后已知的 updated_at。 */
  readMap: Record<string, string>;
  conversationId: string | null;
  pending: boolean;
  onSwitchTab: (id: string) => void;
  onCloseTab: (id: string) => void;
  onNewSession: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="flex h-8 shrink-0 items-stretch overflow-x-auto border-b border-line bg-[var(--surface-sunken)]">
      {tabs.map((tab) => {
        const active = tab.id === conversationId;
        const item = conversationById.get(tab.id);
        const unread =
          !active && Boolean(item && item.updated_at !== readMap[tab.id]);
        return (
          <div
            key={tab.id}
            className={cn(
              "group relative flex max-w-[175px] shrink-0 items-center border-r border-line px-2.5 text-meta transition-colors",
              active
                ? "bg-accent/[0.08] font-medium text-accent-soft"
                : "text-slate-500 hover:bg-[var(--surface-hover)] hover:text-slate-300",
            )}
          >
            {active ? (
              <span
                aria-hidden="true"
                className="absolute inset-x-0 bottom-0 h-[2px] bg-accent"
              />
            ) : null}
            <button
              type="button"
              onClick={() => onSwitchTab(tab.id)}
              disabled={pending}
              title={pending ? t("chat.tabPendingHint") : tab.title}
              className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 text-left disabled:cursor-not-allowed"
            >
              {pending && active ? (
                <Loader2 className="h-3 w-3 shrink-0 animate-spin" />
              ) : unread ? (
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />
              ) : null}
              <span className="truncate">{tab.title}</span>
            </button>
            <button
              type="button"
              onClick={() => onCloseTab(tab.id)}
              disabled={pending && active}
              title={t("chat.tabClose")}
              aria-label={t("chat.tabClose")}
              className={cn(
                "ml-0.5 shrink-0 rounded p-0.5 text-slate-600 opacity-0 transition-colors hover:text-slate-200 group-hover:opacity-100 disabled:opacity-30",
                active && "opacity-100",
              )}
            >
              <X className="h-3 w-3" />
            </button>
          </div>
        );
      })}
      <button
        type="button"
        onClick={onNewSession}
        title={t("chat.newSession")}
        aria-label={t("chat.newSession")}
        className="flex w-8 shrink-0 items-center justify-center text-slate-600 transition-colors hover:text-slate-200"
      >
        <Plus className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}
