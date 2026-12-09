import { Archive, Pencil, Trash2 } from "lucide-react";

import { Input } from "@/components/ui/Field";
import { useI18n } from "@/i18n";
import type { Conversation } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";

/**
 * H5 第三刀 ③（docs/56）：AI 面板「历史会话」下拉 seat（props-only）。
 *
 * 从 AiPanel 巨石中整体迁出的 JSX，DOM 输出与迁移前完全一致。会话数据、
 * 搜索词、当前会话 id 均由 AiPanel 编排层注入；重命名 / 归档 / 切换 /
 * 加载更多全部通过回调上抛，本组件不发请求、不订阅 store。
 */
export function HistorySeat({
  query,
  onQueryChange,
  conversations,
  conversationId,
  onSwitchTab,
  onRename,
  onArchive,
  onDelete,
  archivePending,
  deletePending = false,
  canLoadMore,
  onLoadMore,
}: {
  query: string;
  onQueryChange: (value: string) => void;
  conversations: Conversation[];
  conversationId: string | null;
  onSwitchTab: (id: string) => void;
  onRename: (item: Conversation) => void;
  onArchive: (id: string) => void;
  onDelete?: (item: Conversation) => void;
  archivePending: boolean;
  deletePending?: boolean;
  canLoadMore: boolean;
  onLoadMore: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="absolute inset-x-2 top-9 z-20 max-h-64 overflow-y-auto rounded-lg border border-line bg-ink-900 p-1 shadow-xl">
      <div className="sticky top-0 z-10 bg-ink-900 px-1 pb-1.5 pt-1">
        <Input
          value={query}
          onChange={(event) => onQueryChange(event.target.value)}
          placeholder={t("chat.searchSessions")}
          className="h-7 text-micro"
        />
      </div>
      {conversations.length ? (
        conversations.map((item) => (
          <div
            key={item.id}
            className={cn(
              "group flex items-center gap-1 rounded-md transition-colors",
              conversationId === item.id
                ? "bg-accent/10 text-accent-soft"
                : "text-slate-400 hover:bg-[var(--surface-hover)] hover:text-slate-200",
            )}
          >
            <button
              type="button"
              onClick={() => onSwitchTab(item.id)}
              className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left text-meta"
            >
              <span className="min-w-0 flex-1 truncate">{item.title}</span>
              <span className="shrink-0 font-mono text-micro text-slate-600">
                {timeAgo(item.updated_at)}
              </span>
            </button>
            <button
              type="button"
              title={t("chat.rename")}
              aria-label={t("chat.rename")}
              onClick={() => onRename(item)}
              className="rounded p-1 text-slate-600 opacity-0 transition-colors hover:text-slate-200 group-hover:opacity-100"
            >
              <Pencil className="h-3 w-3" />
            </button>
            <button
              type="button"
              title={t("chat.archive")}
              aria-label={t("chat.archive")}
              disabled={archivePending}
              onClick={() => onArchive(item.id)}
              className={cn(
                "rounded p-1 text-slate-600 opacity-0 transition-colors hover:text-slate-200 group-hover:opacity-100 disabled:opacity-40",
                !onDelete && "mr-1",
              )}
            >
              <Archive className="h-3 w-3" />
            </button>
            {onDelete ? (
              <button
                type="button"
                title={t("chat.deleteSession")}
                aria-label={t("chat.deleteSession")}
                disabled={deletePending}
                onClick={() => onDelete(item)}
                className="mr-1 cursor-pointer rounded p-1 text-slate-600 opacity-0 transition-colors hover:text-rose group-hover:opacity-100 disabled:opacity-40"
              >
                <Trash2 className="h-3 w-3" />
              </button>
            ) : null}
          </div>
        ))
      ) : (
        <p className="px-2 py-3 text-center text-micro text-slate-600">
          {t("chat.noHistory")}
        </p>
      )}
      {canLoadMore ? (
        <button
          type="button"
          onClick={onLoadMore}
          className="w-full rounded-md px-2 py-1.5 text-center text-micro text-slate-500 transition-colors hover:bg-[var(--surface-hover)]"
        >
          {t("chat.loadMore")}
        </button>
      ) : null}
    </div>
  );
}
