import { ChevronRight, FileDiff, ListChecks } from "lucide-react";

import { useI18n } from "@/i18n";
import type { ChatTodoItem } from "@/lib/api";
import type { GitChange } from "@/lib/types";
import { cn } from "@/lib/utils";

/** 找到最近一条带 todo 的助手消息；旧消息里的计划只在历史里保留。 */
export function latestTodos(
  messages: { todos?: ChatTodoItem[] }[],
): { index: number; todos: ChatTodoItem[] } {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const todos = messages[index].todos;
    if (todos?.length) return { index, todos };
  }
  return { index: -1, todos: [] };
}

function todoTone(status: ChatTodoItem["status"]) {
  if (status === "completed") return "border-mint bg-mint";
  if (status === "in_progress") return "border-accent bg-accent/40";
  return "border-slate-600";
}

/** AI 面板顶部的计划条：默认一行，点开后显示完整清单。 */
export function PlanStrip({
  todos,
  open,
  onToggle,
}: {
  todos: ChatTodoItem[];
  open: boolean;
  onToggle: () => void;
}) {
  const { t } = useI18n();
  if (!todos.length) return null;

  const completed = todos.filter((item) => item.status === "completed").length;
  const active =
    todos.find((item) => item.status === "in_progress") ??
    todos.find((item) => item.status === "pending");
  const percent = (completed / todos.length) * 100;
  const done = completed === todos.length;

  return (
    <div className="shrink-0 border-b border-line">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        aria-label={t("chat.planToggle")}
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left transition hover:bg-white/[0.03]"
      >
        <ListChecks className="h-3 w-3 shrink-0 text-accent" />
        <span className="font-mono text-tiny uppercase tracking-[0.12em] text-slate-500">
          {t("chat.plan")}
        </span>
        <span className="font-mono text-tiny text-slate-300">
          {completed}/{todos.length}
        </span>
        <span className="min-w-0 flex-1 truncate text-micro text-slate-500">
          {active?.content ?? t("chat.planDone")}
        </span>
        <ChevronRight
          className={cn(
            "h-3 w-3 shrink-0 text-slate-600 transition-transform",
            open && "rotate-90",
          )}
        />
      </button>
      <div className="h-0.5 w-full bg-white/[0.04]">
        <div
          className={cn("h-full transition-all", done ? "bg-mint" : "bg-accent")}
          style={{ width: `${percent}%` }}
        />
      </div>
      {open ? (
        <div className="max-h-40 space-y-1 overflow-y-auto border-t border-line px-2.5 py-2">
          {todos.map((item, index) => (
            <div
              key={`${index}-${item.content}`}
              className="flex items-start gap-1.5 text-micro leading-relaxed"
            >
              <span
                className={cn(
                  "mt-0.5 h-2 w-2 shrink-0 rounded-full border",
                  todoTone(item.status),
                )}
              />
              <span
                className={cn(
                  item.status === "completed"
                    ? "text-slate-600 line-through"
                    : "text-slate-300",
                )}
              >
                {item.content}
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** AI 面板顶部的工作区改动条；点击文件直接打开 main 区的 diff。 */
export function ChangesStrip({
  changes,
  branch,
  onOpen,
}: {
  changes: GitChange[];
  branch?: string;
  onOpen: (change: GitChange) => void;
}) {
  const { t } = useI18n();
  if (!changes.length) return null;

  return (
    <div className="shrink-0 border-b border-line px-2 py-1.5">
      <div className="flex items-center gap-1.5">
        <FileDiff className="h-3 w-3 shrink-0 text-amber" />
        <span className="font-mono text-tiny uppercase tracking-[0.12em] text-slate-500">
          {t("chat.workspaceChanges", { count: changes.length })}
        </span>
        {branch ? (
          <span className="ml-auto truncate font-mono text-tiny text-slate-600">
            {branch}
          </span>
        ) : null}
      </div>
      <div className="mt-1 flex gap-1 overflow-x-auto pb-0.5">
        {changes.slice(0, 20).map((change) => {
          const status = change.status.trim() || "??";
          const tone = status.includes("D")
            ? "text-rose"
            : status.includes("A") || status === "??"
              ? "text-mint"
              : "text-amber";
          return (
            <button
              key={`${change.status}-${change.path}`}
              type="button"
              title={`${status} · ${change.path}`}
              onClick={() => onOpen(change)}
              className="inline-flex max-w-[160px] shrink-0 items-center gap-1 rounded border border-line bg-white/[0.02] px-1.5 py-0.5 font-mono text-tiny text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
            >
              <span className={cn("shrink-0", tone)}>{status}</span>
              <span className="truncate">{change.path.split("/").pop()}</span>
            </button>
          );
        })}
        {changes.length > 20 ? (
          <span className="shrink-0 px-1 py-0.5 font-mono text-tiny text-slate-600">
            +{changes.length - 20}
          </span>
        ) : null}
      </div>
    </div>
  );
}
