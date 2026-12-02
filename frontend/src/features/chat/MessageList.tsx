import {
  ArrowUpRight,
  Database,
  FileCode2,
  FileDiff,
  FlaskConical,
  GitBranch,
  MessageSquare,
  Sparkles,
  Workflow,
} from "lucide-react";

import { useI18n } from "@/i18n";
import type { Citation } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/Button";
import type { ChatInteractionRecord } from "@/store/chatInteractions";
import type { ChatSuggestion, SuggestionIcon } from "./chatSuggestions";
import { InlineInteraction } from "./InteractionCards";
import { MessageRow } from "./MessageRow";
import type { ChatInteraction, UiMessage } from "./useChatSession";

const SUGGESTION_ICONS: Record<SuggestionIcon, typeof Sparkles> = {
  changes: FileDiff,
  file: FileCode2,
  test: FlaskConical,
  branch: GitBranch,
  recent: MessageSquare,
  overview: Sparkles,
  entry: FileCode2,
  flow: Workflow,
};

export function MessageList({
  messages,
  storedInteractions,
  interaction,
  answer,
  setAnswer,
  onResolve,
  pending,
  hideTodosIndex,
  hasEarlier = false,
  loadingEarlier = false,
  onLoadEarlier,
  onCitation,
  onEdit,
  onRegenerate,
  onOpenFile,
  onOpenRun,
  workspaceId,
  conversationId,
  onProceedPlan,
  canApprovePlan = false,
  onRestoreCheckpoint,
  home,
}: {
  messages: UiMessage[];
  storedInteractions: ChatInteractionRecord[];
  interaction: ChatInteraction | null;
  answer: string;
  setAnswer: (value: string) => void;
  onResolve: (body: {
    approved?: boolean;
    answer?: string;
    scope?: "once" | "session";
  }) => Promise<void>;
  pending: boolean;
  hideTodosIndex: number;
  /** CR-18：还有更早的消息可以加载。 */
  hasEarlier?: boolean;
  loadingEarlier?: boolean;
  onLoadEarlier?: () => void;
  onCitation: (citation: Citation) => void;
  onEdit: (message: UiMessage) => void;
  onRegenerate: () => void;
  onOpenFile: (path: string) => void;
  onOpenRun: (runId: string) => void;
  workspaceId?: string;
  conversationId?: string;
  onProceedPlan?: (planText: string) => void;
  canApprovePlan?: boolean;
  onRestoreCheckpoint?: (checkpointId: string) => void;
  home: {
    workspaceName?: string;
    hasIndex: boolean;
    branch?: string;
    changesCount: number;
    suggestions: ChatSuggestion[];
    onOpenConversation: (id: string) => Promise<void>;
    onSend: (text?: string) => Promise<void>;
  };
}) {
  const { t } = useI18n();
  return (
    <>
        {messages.length === 0 &&
        storedInteractions.length === 0 &&
        !interaction ? (
          <div className="flex h-full flex-col justify-center gap-4">
            <div className="workbench-dot-grid relative overflow-hidden rounded-xl border border-line bg-gradient-to-br from-accent/[0.1] via-ink-900/60 to-ink-950/80 p-4 shadow-[inset_0_1px_0_0_var(--surface-highlight)]">
              <div className="pointer-events-none absolute -right-8 -top-10 h-28 w-28 rounded-full bg-accent/15 blur-2xl" />
              <div className="relative flex items-start gap-3">
                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-accent/30 bg-accent/12 shadow-[var(--shadow-accent)]">
                  <Sparkles className="h-4 w-4 text-accent" />
                </div>
                <div className="min-w-0">
                  <div className="truncate text-sm font-semibold tracking-tight text-slate-100">
                    {home.workspaceName ?? t("panel.assistant")}
                  </div>
                  <div className="mt-0.5 text-micro leading-relaxed text-slate-400">
                    {t("chat.homeTagline")}
                  </div>
                </div>
              </div>
              <div className="relative mt-3 flex flex-wrap items-center gap-1.5">
                {home.branch ? (
                  <span className="inline-flex min-w-0 items-center gap-1 rounded-md border border-line bg-ink-950/60 px-2 py-0.5 font-mono text-tiny text-slate-300">
                    <GitBranch className="h-2.5 w-2.5 shrink-0 text-accent/80" />
                    <span className="max-w-[120px] truncate">{home.branch}</span>
                  </span>
                ) : null}
                {home.changesCount ? (
                  <span className="inline-flex items-center gap-1 rounded-md border border-amber/25 bg-amber/10 px-2 py-0.5 font-mono text-tiny text-amber">
                    <FileDiff className="h-2.5 w-2.5" />
                    {t("chat.changesCount", { count: home.changesCount })}
                  </span>
                ) : null}
                <span
                  className={cn(
                    "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-mono text-tiny",
                    home.hasIndex
                      ? "border-mint/25 bg-mint/10 text-mint"
                      : "border-amber/30 bg-amber/10 text-amber",
                  )}
                >
                  <Database className="h-2.5 w-2.5" />
                  {home.hasIndex ? t("chat.indexed") : t("chat.notIndexed")}
                </span>
              </div>
            </div>

            <div>
              <div className="mono-label mb-2 px-0.5">{t("chat.suggested")}</div>
              <div className="space-y-1.5">
                {home.suggestions.map((suggestion) => {
                  const Icon = SUGGESTION_ICONS[suggestion.icon];
                  return (
                    <button
                      key={suggestion.id}
                      type="button"
                      onClick={() => {
                        if (suggestion.conversationId) {
                          void home.onOpenConversation(suggestion.conversationId);
                          return;
                        }
                        void home.onSend(suggestion.text);
                      }}
                      disabled={pending}
                      className="group flex w-full cursor-pointer items-center gap-2.5 rounded-xl border border-line bg-white/[0.025] px-3 py-2.5 text-left transition hover:border-accent/40 hover:bg-accent/[0.06] disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg border border-line bg-ink-950/60 text-slate-400 transition group-hover:border-accent/30 group-hover:text-accent">
                        <Icon className="h-3.5 w-3.5" />
                      </span>
                      <span className="min-w-0 flex-1 text-meta leading-snug text-slate-300 transition group-hover:text-slate-100">
                        {suggestion.text}
                      </span>
                      <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-slate-600 transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-accent" />
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            {hasEarlier ? (
              <div className="flex justify-center">
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={onLoadEarlier}
                  loading={loadingEarlier}
                >
                  {t("chat.loadEarlier")}
                </Button>
              </div>
            ) : null}
            {messages.map((message, index) => {
              const isLastAssistant =
                message.role === "assistant" &&
                index === messages.length - 1 &&
                !message.streaming &&
                !pending;
              const prevMessage = index > 0 ? messages[index - 1] : undefined;
              const triggeredByPlanCmd =
                prevMessage?.role === "user" &&
                /^\/(?:plan|计划)(?:\s+|$)/i.test(prevMessage.content.trim());
              const allowPlanApproval = Boolean(
                isLastAssistant && (canApprovePlan || triggeredByPlanCmd),
              );
              return (
                <MessageRow
                  key={message.id}
                  message={message}
                  workspaceId={workspaceId}
                  conversationId={conversationId}
                  onCitation={onCitation}
                  hideTodos={index === hideTodosIndex}
                  onEdit={
                    message.role === "user" && !pending
                      ? () => onEdit(message)
                      : undefined
                  }
                  onRegenerate={isLastAssistant ? onRegenerate : undefined}
                  onOpenFile={onOpenFile}
                  onOpenRun={onOpenRun}
                  onProceedPlan={isLastAssistant ? onProceedPlan : undefined}
                  canApprovePlan={allowPlanApproval}
                  onRestoreCheckpoint={onRestoreCheckpoint}
                />
              );
            })}
            {/* 用户已作答的交互不再保留在页面上（反馈：给出选择后应消失）。 */}
            {interaction ? (
              <InlineInteraction
                interaction={interaction}
                answer={answer}
                setAnswer={setAnswer}
                onResolve={onResolve}
              />
            ) : null}
          </div>
        )}
    </>
  );
}
