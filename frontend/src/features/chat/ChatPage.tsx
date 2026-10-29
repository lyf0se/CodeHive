import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpRight,
  Bot,
  CornerDownLeft,
  Database,
  MessageSquare,
  Plus,
  Sparkles,
  User,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Textarea } from "@/components/ui/Field";
import { Logo } from "@/components/layout/Logo";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Citation } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";

interface UiMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  failed?: boolean;
}

const SUGGESTION_KEYS = ["chat.suggestion1", "chat.suggestion2", "chat.suggestion3"];

export default function ChatPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const workspaceId = workspace?.id;

  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 30_000 });
  const conversations = useQuery({
    queryKey: ["conversations", workspaceId],
    queryFn: () => api.conversations(workspaceId!),
    enabled: Boolean(workspaceId),
  });
  const hasIndex = Boolean(workspace?.active_index_job_id);

  const startNewSession = () => {
    setMessages([]);
    setConversationId(null);
    setInput("");
  };

  const openConversation = async (id: string) => {
    if (!workspaceId || pending) return;
    try {
      const history = await api.messages(workspaceId, id);
      setConversationId(id);
      setMessages(
        history.map((item) => ({
          id: item.id,
          role: item.role === "user" ? "user" : "assistant",
          content: item.content,
          citations: item.citations,
        })),
      );
    } catch (error) {
      toast.error(t("chat.historyFailed"), {
        description: error instanceof Error ? error.message : undefined,
      });
    }
  };

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, pending]);

  const send = async (override?: string) => {
    const text = (override ?? input).trim();
    if (!text || pending || !workspace) return;
    setMessages((prev) => [...prev, { id: crypto.randomUUID(), role: "user", content: text }]);
    setInput("");
    setPending(true);
    try {
      const response = await api.chat(workspace.id, {
        message: text,
        conversation_id: conversationId ?? undefined,
      });
      setConversationId(response.conversation_id);
      queryClient.invalidateQueries({ queryKey: ["conversations", workspace.id] });
      setMessages((prev) => [
        ...prev,
        {
          id: response.message_id,
          role: "assistant",
          content: response.content,
          citations: response.citations,
        },
      ]);
    } catch (error) {
      const message = error instanceof Error ? error.message : t("chat.requestFailed");
      toast.error(t("chat.failedTitle"), { description: message });
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: t("chat.failedMessage", { message }),
          failed: true,
        },
      ]);
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="flex h-full">
      <aside className="hidden w-56 shrink-0 flex-col border-r border-line bg-ink-900/30 lg:flex">
        <div className="flex h-12 items-center justify-between border-b border-line px-3">
          <span className="mono-label">{t("chat.history")}</span>
          <button
            type="button"
            onClick={startNewSession}
            title={t("chat.newSession")}
            className="rounded-md p-1 text-slate-500 transition hover:bg-white/5 hover:text-slate-200"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto p-2">
          {conversations.data?.length ? (
            conversations.data.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => void openConversation(item.id)}
                className={cn(
                  "mb-0.5 flex w-full items-start gap-2 rounded-lg px-2 py-2 text-left transition",
                  conversationId === item.id
                    ? "bg-accent/[0.08] text-accent-soft"
                    : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200",
                )}
              >
                <MessageSquare className="mt-0.5 h-3.5 w-3.5 shrink-0 opacity-70" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[11.5px]">{item.title}</span>
                  <span className="block font-mono text-[9px] text-slate-600">
                    {timeAgo(item.updated_at)}
                  </span>
                </span>
              </button>
            ))
          ) : (
            <p className="px-2 py-4 text-center text-[10.5px] leading-relaxed text-slate-600">
              {t("chat.noHistory")}
            </p>
          )}
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line px-3 sm:px-4">
        <Sparkles className="h-4 w-4 text-accent" />
        <span className="text-[12.5px] text-slate-200">{t("nav.chat")}</span>
        <Badge tone="border-line bg-white/5 text-slate-500">{t("chat.badge")}</Badge>
        <div className="ml-auto flex items-center gap-2">
          <Badge
            tone={
              health.data?.llm_configured
                ? "border-mint/25 bg-mint/10 text-mint"
                : "border-amber/25 bg-amber/10 text-amber"
            }
          >
            {health.data?.llm_configured ? t("chat.llmReady") : t("chat.retrievalOnly")}
          </Badge>
          <Button
            size="sm"
            variant="ghost"
            onClick={startNewSession}
          >
            <Plus className="h-3.5 w-3.5" />
            {t("chat.newSession")}
          </Button>
        </div>
      </div>

      {!hasIndex ? (
        <div className="flex items-center gap-2 border-b border-amber/20 bg-amber/[0.06] px-4 py-2 text-[11.5px] text-amber">
          <Database className="h-3.5 w-3.5" />
          {t("chat.noIndex")}
          <button
            className="ml-auto underline decoration-amber/40 underline-offset-2 hover:text-amber/80"
            onClick={() => navigate(`/w/${workspace?.id}/overview`)}
          >
            {t("chat.buildIndex")}
          </button>
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-3xl px-4 py-6 sm:px-6">
          {messages.length === 0 ? (
            <div className="flex flex-col items-center pb-6 pt-4 text-center">
              <div className="relative mb-4">
                <div className="absolute inset-0 rounded-full bg-accent/20 blur-2xl" />
                <Logo size={54} className="relative" />
              </div>
              <h1 className="text-xl font-semibold tracking-tight text-slate-100">
                {t("chat.askTitle", { name: workspace?.name ?? "your codebase" })}
              </h1>
              <p className="mt-2 max-w-md text-[12.5px] leading-relaxed text-slate-500">
                {t("chat.subtitle")}
              </p>
              <div className="mt-7 grid w-full gap-2 sm:grid-cols-3">
                {SUGGESTION_KEYS.map((suggestionKey) => {
                  const suggestion = t(suggestionKey);
                  return (
                  <button
                    key={suggestion}
                    onClick={() => send(suggestion)}
                    disabled={!hasIndex}
                    className="group rounded-xl border border-line bg-white/[0.02] p-3 text-left text-[11.5px] leading-relaxed text-slate-400 transition hover:border-accent/25 hover:bg-accent/[0.035] hover:text-slate-200 disabled:opacity-50"
                  >
                    <Sparkles className="mb-2 h-3.5 w-3.5 text-accent/60" />
                    {suggestion}
                    <ArrowUpRight className="mt-2 h-3 w-3 text-slate-600 transition group-hover:text-accent" />
                  </button>
                  );
                })}
              </div>
            </div>
          ) : (
            <div className="space-y-6">
              {messages.map((message) => (
                <MessageRow
                  key={message.id}
                  message={message}
                  onCitation={(citation) =>
                    navigate(
                      `/w/${workspace?.id}/code?path=${encodeURIComponent(citation.path)}&line=${citation.start_line}`,
                    )
                  }
                />
              ))}
              {pending ? (
                <div className="flex items-center gap-3">
                  <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-accent/20 bg-accent/10">
                    <Bot className="h-3.5 w-3.5 text-accent" />
                  </div>
                  <div className="flex items-center gap-1.5 rounded-xl border border-line bg-white/[0.03] px-3 py-2.5">
                    {[0, 1, 2].map((index) => (
                      <span
                        key={index}
                        className="h-1.5 w-1.5 animate-bounce rounded-full bg-accent/70"
                        style={{ animationDelay: `${index * 120}ms` }}
                      />
                    ))}
                    <span className="ml-1.5 text-[11px] text-slate-500">{t("chat.retrieving")}</span>
                  </div>
                </div>
              ) : null}
            </div>
          )}
          <div ref={endRef} />
        </div>
      </div>

      <div className="shrink-0 border-t border-line bg-ink-950/60 p-3 sm:p-4">
        <div className="mx-auto max-w-3xl">
          <div className="rounded-xl border border-line bg-ink-850/80 p-2 shadow-[0_20px_60px_-30px_rgba(0,0,0,0.8)] transition focus-within:border-accent/35">
            <Textarea
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void send();
                }
              }}
              placeholder={hasIndex ? t("chat.placeholder") : t("chat.placeholderNoIndex")}
              disabled={!hasIndex || pending}
              className="min-h-[62px] resize-none border-0 bg-transparent px-2 py-1.5 text-[13px] focus:ring-0"
            />
            <div className="flex items-center gap-2 px-1 pt-1">
              <span className="flex items-center gap-1 font-mono text-[9.5px] text-slate-600">
                <CornerDownLeft className="h-3 w-3" /> {t("chat.sendHint")}
              </span>
              <Button
                size="sm"
                variant="primary"
                className="ml-auto"
                onClick={() => void send()}
                disabled={!hasIndex || pending || !input.trim()}
                loading={pending}
              >
                {t("chat.send")}
              </Button>
            </div>
          </div>
          <p className="mt-2 text-center text-[10px] text-slate-700">{t("chat.disclaimer")}</p>
        </div>
      </div>
      </div>
    </div>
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
      <div className="flex justify-end gap-3">
        <div className="max-w-[85%] rounded-2xl rounded-br-md border border-accent/20 bg-accent/[0.08] px-4 py-2.5 text-[13px] leading-relaxed text-slate-100 whitespace-pre-wrap">
          {message.content}
        </div>
        <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-line bg-white/[0.04]">
          <User className="h-3.5 w-3.5 text-slate-400" />
        </div>
      </div>
    );
  }

  return (
    <div className="flex gap-3">
      <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-accent/20 bg-accent/10">
        <Bot className="h-3.5 w-3.5 text-accent" />
      </div>
      <div className="min-w-0 flex-1">
        <div
          className={cn(
            "whitespace-pre-wrap text-[13px] leading-[1.75]",
            message.failed ? "text-rose" : "text-slate-300",
          )}
        >
          {message.content}
        </div>
        {message.citations?.length ? (
          <div className="mt-3">
            <div className="mono-label mb-1.5">{t("chat.sources")}</div>
            <div className="flex flex-wrap gap-1.5">
              {message.citations.map((citation, index) => (
                <button
                  key={`${citation.path}-${citation.start_line}-${index}`}
                  onClick={() => onCitation(citation)}
                  className="group inline-flex max-w-full items-center gap-1.5 rounded-md border border-line bg-white/[0.025] px-2 py-1 font-mono text-[10px] text-slate-400 transition hover:border-accent/30 hover:text-accent-soft"
                >
                  <span className="truncate">
                    {citation.path}:{citation.start_line}-{citation.end_line}
                  </span>
                  <span className="text-slate-600">{citation.score.toFixed(2)}</span>
                  <ArrowUpRight className="h-2.5 w-2.5 opacity-0 transition group-hover:opacity-100" />
                </button>
              ))}
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}
