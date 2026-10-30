import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  Bot,
  CornerDownLeft,
  Database,
  History,
  Plus,
  Sparkles,
  User,
  X,
} from "lucide-react";
import { useNavigate } from "react-router-dom";

import { Button } from "@/components/ui/Button";
import { Textarea } from "@/components/ui/Field";
import { Markdown } from "@/components/ui/Markdown";
import { useI18n } from "@/i18n";
import type { Citation } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";
import { useChatSession, type UiMessage } from "./useChatSession";

const SUGGESTION_KEYS = ["chat.suggestion1", "chat.suggestion2", "chat.suggestion3"];

export function AiPanel({
  workspaceId,
  workspaceName,
  hasIndex,
  width,
  open,
  onClose,
}: {
  workspaceId: string;
  workspaceName?: string;
  hasIndex: boolean;
  width: number;
  open: boolean;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const scrollerRef = useRef<HTMLDivElement>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const {
    messages,
    input,
    setInput,
    pending,
    conversationId,
    conversations,
    startNewSession,
    openConversation,
    send,
    stop,
  } = useChatSession(workspaceId);

  // Follow the stream only while the reader is already at the bottom, so
  // scrolling back through history isn't yanked away by new tokens.
  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    const nearBottom =
      scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
    if (nearBottom) scroller.scrollTop = scroller.scrollHeight;
  }, [messages]);

  const openCitation = (citation: Citation) => {
    navigate(
      `/w/${workspaceId}/code?path=${encodeURIComponent(citation.path)}&line=${citation.start_line}`,
    );
  };

  return (
    <aside
      className={cn(
        "relative min-h-0 shrink-0 flex-col overflow-hidden rounded-xl border border-line bg-ink-900/40",
        open ? "flex" : "hidden",
      )}
      style={{ width }}
      aria-label={t("panel.assistant")}
    >
      <div className="flex h-9 shrink-0 items-center gap-1.5 border-b border-line px-2.5">
        <Sparkles className="h-3.5 w-3.5 text-accent" />
        <span className="text-[11.5px] text-slate-200">{t("panel.assistant")}</span>
        <div className="ml-auto flex items-center gap-0.5">
          <button
            type="button"
            onClick={() => setHistoryOpen((value) => !value)}
            title={t("chat.history")}
            aria-label={t("chat.history")}
            aria-pressed={historyOpen}
            className="rounded p-1 text-slate-600 transition hover:text-slate-200"
          >
            <History className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={startNewSession}
            title={t("chat.newSession")}
            aria-label={t("chat.newSession")}
            className="rounded p-1 text-slate-600 transition hover:text-slate-200"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onClose}
            title={t("common.close")}
            aria-label={t("common.close")}
            className="rounded p-1 text-slate-600 transition hover:text-slate-200"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {historyOpen ? (
        <div className="absolute inset-x-2 top-9 z-20 max-h-64 overflow-y-auto rounded-lg border border-line bg-ink-900 p-1 shadow-xl">
          {conversations.data?.length ? (
            conversations.data.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  void openConversation(item.id);
                  setHistoryOpen(false);
                }}
                className={cn(
                  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-[11.5px] transition",
                  conversationId === item.id
                    ? "bg-accent/10 text-accent-soft"
                    : "text-slate-400 hover:bg-white/[0.05] hover:text-slate-200",
                )}
              >
                <span className="min-w-0 flex-1 truncate">{item.title}</span>
                <span className="shrink-0 font-mono text-[9px] text-slate-600">
                  {timeAgo(item.updated_at)}
                </span>
              </button>
            ))
          ) : (
            <p className="px-2 py-3 text-center text-[10.5px] text-slate-600">
              {t("chat.noHistory")}
            </p>
          )}
        </div>
      ) : null}

      <div ref={scrollerRef} className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
        {messages.length === 0 ? (
          <div className="flex h-full flex-col justify-center gap-3">
            <div className="flex items-center gap-2">
              <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-accent/20 bg-accent/10">
                <Sparkles className="h-3.5 w-3.5 text-accent" />
              </div>
              <div className="min-w-0">
                <div className="truncate text-[12px] text-slate-200">
                  {t("chat.askTitle", { name: workspaceName ?? "codebase" })}
                </div>
                {!hasIndex ? (
                  <div className="flex items-center gap-1 text-[10px] text-amber">
                    <Database className="h-2.5 w-2.5" />
                    {t("chat.placeholderNoIndex")}
                  </div>
                ) : null}
              </div>
            </div>
            <div className="space-y-1.5">
              {SUGGESTION_KEYS.map((key) => {
                const suggestion = t(key);
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => void send(suggestion)}
                    disabled={!hasIndex || pending}
                    className="group flex w-full items-center gap-2 rounded-lg border border-line bg-white/[0.02] px-2.5 py-2 text-left text-[11px] leading-snug text-slate-400 transition hover:border-accent/25 hover:text-slate-200 disabled:opacity-40"
                  >
                    <span className="min-w-0 flex-1">{suggestion}</span>
                    <ArrowUpRight className="h-3 w-3 shrink-0 text-slate-700 transition group-hover:text-accent" />
                  </button>
                );
              })}
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            {messages.map((message) => (
              <MessageRow key={message.id} message={message} onCitation={openCitation} />
            ))}
          </div>
        )}
      </div>

      <div className="shrink-0 border-t border-line p-2">
        <div className="rounded-lg border border-line bg-ink-950/60 p-1.5 transition focus-within:border-accent/35">
          <Textarea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                void send();
              }
            }}
            rows={2}
            placeholder={hasIndex ? t("chat.placeholder") : t("chat.placeholderNoIndex")}
            disabled={!hasIndex || pending}
            className="min-h-[44px] resize-none border-0 bg-transparent px-1 py-1 text-[12px] focus:ring-0"
          />
          <div className="flex items-center gap-1 px-1">
            <span className="flex items-center gap-1 font-mono text-[8.5px] text-slate-700">
              <CornerDownLeft className="h-2.5 w-2.5" /> {t("chat.sendHint")}
            </span>
            {pending ? (
              <Button
                size="sm"
                variant="secondary"
                className="ml-auto h-6 px-2 text-[10.5px]"
                onClick={stop}
              >
                {t("chat.stop")}
              </Button>
            ) : (
              <Button
                size="sm"
                variant="primary"
                className="ml-auto h-6 px-2 text-[10.5px]"
                onClick={() => void send()}
                disabled={!hasIndex || !input.trim()}
              >
                {t("chat.send")}
              </Button>
            )}
          </div>
        </div>
      </div>
    </aside>
  );
}

function MessageRow({
  message,
  onCitation,
}: {
  message: UiMessage;
  onCitation: (citation: Citation) => void;
}) {
  const { t } = useI18n();

  if (message.role === "user") {
    return (
      <div className="flex justify-end gap-2">
        <div className="max-w-[88%] whitespace-pre-wrap rounded-xl rounded-br-sm border border-accent/20 bg-accent/[0.08] px-2.5 py-1.5 text-[12px] leading-relaxed text-slate-100">
          {message.content}
        </div>
        <div className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-line bg-white/[0.04]">
          <User className="h-3 w-3 text-slate-400" />
        </div>
      </div>
    );
  }

  return (
    <div className="flex gap-2">
      <div className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-accent/20 bg-accent/10">
        <Bot className="h-3 w-3 text-accent" />
      </div>
      <div className="min-w-0 flex-1">
        {message.streaming && !message.content ? (
          <div className="flex items-center gap-1.5 text-[10.5px] text-slate-500">
            {[0, 1, 2].map((index) => (
              <span
                key={index}
                className="h-1 w-1 animate-bounce rounded-full bg-accent/70"
                style={{ animationDelay: `${index * 120}ms` }}
              />
            ))}
            <span className="ml-0.5">{t("chat.retrieving")}</span>
          </div>
        ) : (
          <Markdown
            content={message.content}
            streaming={message.streaming}
            className={cn(
              "text-[12px] leading-[1.7]",
              message.failed ? "text-rose" : "text-slate-300",
            )}
          />
        )}
        {message.citations?.length ? (
          <div className="mt-2 flex flex-wrap gap-1">
            {message.citations.map((citation, index) => (
              <button
                key={`${citation.path}-${citation.start_line}-${index}`}
                type="button"
                onClick={() => onCitation(citation)}
                title={t("chat.sources")}
                className="inline-flex max-w-full items-center gap-1 rounded border border-line bg-white/[0.02] px-1.5 py-0.5 font-mono text-[9px] text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
              >
                <span className="truncate">
                  {citation.path.split("/").pop()}:{citation.start_line}
                </span>
              </button>
            ))}
          </div>
        ) : null}
        {message.injection?.length ? (
          <div
            className="mt-1.5 flex items-start gap-1 text-[10px] leading-relaxed text-amber/90"
            title={message.injection.join(", ")}
          >
            <AlertTriangle className="mt-0.5 h-2.5 w-2.5 shrink-0" />
            <span>{t("chat.injection", { count: message.injection.length })}</span>
          </div>
        ) : null}
        {message.unverified?.length ? (
          <div
            className="mt-1.5 flex items-start gap-1 text-[10px] leading-relaxed text-amber/90"
            title={message.unverified.join(", ")}
          >
            <AlertTriangle className="mt-0.5 h-2.5 w-2.5 shrink-0" />
            <span>{t("chat.unverified", { count: message.unverified.length })}</span>
          </div>
        ) : null}
      </div>
    </div>
  );
}
