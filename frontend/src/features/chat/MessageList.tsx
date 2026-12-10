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

import agentMascot3d from "@/assets/agent-mascot-3d.png";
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
  onRewind,
  onRegenerate,
  onOpenFile,
  onPreviewFile,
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
  onRewind?: (message: UiMessage) => void;
  onRegenerate: () => void;
  onOpenFile: (path: string) => void;
  onPreviewFile?: (path: string) => void;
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
          <div className="flex h-full flex-col justify-center gap-8">
            {/*
              工作区身份：透明底 3D 琥珀金工蜂智能体作为右侧面板视觉主角，
              标题收紧字距，状态事实用小号等宽字排在下方。
            */}
            <div className="flex flex-col items-center text-center">
              <img
                src={agentMascot3d}
                alt="CodeHive Agent"
                className="h-14 w-14 select-none object-contain drop-shadow-[0_6px_14px_rgba(154,95,12,0.18)]"
              />
              <div className="mt-3 max-w-full truncate text-[20px] leading-[1.2] font-semibold tracking-[-0.025em] text-slate-100">
                {home.workspaceName ?? t("panel.assistant")}
              </div>
              <div className="mt-1 max-w-full truncate text-meta text-slate-500">
                {t("chat.homeTagline")}
              </div>
              <div className="mt-3.5 flex flex-wrap items-center justify-center gap-x-3 gap-y-1 text-micro text-slate-500">
                {home.branch ? (
                  <span className="inline-flex min-w-0 items-center gap-1 font-mono">
                    <GitBranch className="h-3 w-3 shrink-0" />
                    <span className="max-w-[140px] truncate">{home.branch}</span>
                  </span>
                ) : null}
                {home.changesCount ? (
                  <span className="inline-flex items-center gap-1 text-amber">
                    <FileDiff className="h-3 w-3" />
                    {t("chat.changesCount", { count: home.changesCount })}
                  </span>
                ) : null}
                <span
                  className={cn(
                    "inline-flex items-center gap-1",
                    home.hasIndex ? "text-mint" : "text-amber",
                  )}
                >
                  <Database className="h-3 w-3" />
                  {home.hasIndex ? t("chat.indexed") : t("chat.notIndexed")}
                </span>
              </div>
            </div>

            {/*
              推荐问题：无框编号列表，与主区「从这里开始」同一套语言。
              序号用等宽数字，悬浮时整行左移并亮起序号。
            */}
            <div>
              <div className="mb-1 text-micro font-medium tracking-[0.02em] text-slate-500">
                {t("chat.suggested")}
              </div>
              <div>
                {home.suggestions.map((suggestion, index) => {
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
                      className="group flex w-full cursor-pointer items-center gap-3 border-b border-line py-3 text-left transition-colors duration-150 last:border-b-0 hover:bg-[var(--surface-hover)] disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      <span className="w-4 shrink-0 font-mono text-micro text-slate-600 transition-colors duration-150 group-hover:text-accent">
                        {String(index + 1).padStart(2, "0")}
                      </span>
                      <Icon className="h-3.5 w-3.5 shrink-0 text-slate-500 transition-colors duration-150 group-hover:text-accent" />
                      <span className="min-w-0 flex-1 text-meta leading-snug text-slate-300 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-slate-100">
                        {suggestion.text}
                      </span>
                      <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-slate-600 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-accent" />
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
                  onRewind={
                    message.role === "user" &&
                    !pending &&
                    onRewind &&
                    conversationId &&
                    !message.id.startsWith("local-")
                      ? () => onRewind(message)
                      : undefined
                  }
                  onRegenerate={isLastAssistant ? onRegenerate : undefined}
                  onOpenFile={onOpenFile}
                  onPreviewFile={onPreviewFile}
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
