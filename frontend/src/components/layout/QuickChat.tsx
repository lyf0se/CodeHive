import { useEffect, useRef, useState } from "react";
import { Bot, CornerDownLeft, Plus, Send, Sparkles, User, X } from "lucide-react";
import { toast } from "sonner";
import { useNavigate } from "react-router-dom";

import { Button } from "@/components/ui/Button";
import { Textarea } from "@/components/ui/Field";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Citation } from "@/lib/types";
import { cn } from "@/lib/utils";

interface QuickMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  failed?: boolean;
}

export function QuickChat({
  workspaceId,
  contextPath,
  onClearContext,
  width,
}: {
  workspaceId: string;
  contextPath?: string;
  onClearContext: () => void;
  width: number;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [messages, setMessages] = useState<QuickMessage[]>([]);
  const [input, setInput] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, pending]);

  const send = async () => {
    const text = input.trim();
    if (!text || pending) return;
    const prompt = contextPath ? `当前文件：${contextPath}\n\n${text}` : text;
    setMessages((prev) => [...prev, { id: crypto.randomUUID(), role: "user", content: text }]);
    setInput("");
    setPending(true);
    try {
      const response = await api.chat(workspaceId, {
        message: prompt,
        conversation_id: conversationId ?? undefined,
        top_k: 6,
      });
      setConversationId(response.conversation_id);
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
        { id: crypto.randomUUID(), role: "assistant", content: t("chat.failedMessage", { message }), failed: true },
      ]);
    } finally {
      setPending(false);
    }
  };

  return (
    <aside
      className="flex min-h-0 shrink-0 flex-col border-l border-line bg-ink-900/30"
      style={{ width }}
    >
      <div className="flex h-9 shrink-0 items-center gap-2 border-b border-line px-3">
        <Sparkles className="h-3.5 w-3.5 text-accent" />
        <span className="mono-label">{t("panel.assistant")}</span>
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            title={t("chat.newSession")}
            onClick={() => {
              setMessages([]);
              setConversationId(null);
              onClearContext();
            }}
            className="rounded p-1 text-slate-500 transition hover:text-slate-200"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            title={t("chat.openFull")}
            onClick={() => navigate(`/w/${workspaceId}/chat`)}
            className="rounded p-1 text-slate-500 transition hover:text-slate-200"
          >
            <CornerDownLeft className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {contextPath ? (
        <div className="flex items-center gap-1.5 border-b border-line bg-accent/[0.04] px-3 py-1.5">
          <span className="mono-label shrink-0 text-accent/70">{t("panel.context")}</span>
          <span className="min-w-0 flex-1 truncate font-mono text-[9.5px] text-slate-400">
            {contextPath}
          </span>
          <button
            type="button"
            onClick={onClearContext}
            className="rounded p-0.5 text-slate-600 hover:text-slate-300"
            aria-label={t("common.close")}
          >
            <X className="h-3 w-3" />
          </button>
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
        {messages.length === 0 ? (
          <div className="mt-6 text-center">
            <Bot className="mx-auto h-6 w-6 text-accent/60" />
            <p className="mt-2 text-[11.5px] leading-relaxed text-slate-500">
              {contextPath ? t("panel.askAboutFile") : t("panel.askHint")}
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            {messages.map((message) =>
              message.role === "user" ? (
                <div key={message.id} className="flex justify-end gap-2">
                  <div className="max-w-[90%] whitespace-pre-wrap rounded-xl rounded-br-sm border border-accent/20 bg-accent/[0.08] px-3 py-2 text-[11.5px] leading-relaxed text-slate-100">
                    {message.content}
                  </div>
                  <User className="mt-1 h-3.5 w-3.5 shrink-0 text-slate-500" />
                </div>
              ) : (
                <div key={message.id} className="flex gap-2">
                  <Bot className="mt-1 h-3.5 w-3.5 shrink-0 text-accent/70" />
                  <div className="min-w-0 flex-1">
                    <div
                      className={cn(
                        "whitespace-pre-wrap text-[11.5px] leading-relaxed",
                        message.failed ? "text-rose" : "text-slate-300",
                      )}
                    >
                      {message.content}
                    </div>
                    {message.citations?.length ? (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {message.citations.slice(0, 4).map((citation, index) => (
                          <button
                            key={`${citation.path}-${index}`}
                            type="button"
                            onClick={() =>
                              navigate(
                                `/w/${workspaceId}/code?path=${encodeURIComponent(citation.path)}&line=${citation.start_line}`,
                              )
                            }
                            className="truncate rounded border border-line bg-white/[0.02] px-1.5 py-0.5 font-mono text-[9px] text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
                          >
                            {citation.path}:{citation.start_line}
                          </button>
                        ))}
                      </div>
                    ) : null}
                  </div>
                </div>
              ),
            )}
            {pending ? (
              <div className="flex items-center gap-1.5 text-[10.5px] text-slate-500">
                <Bot className="h-3.5 w-3.5 text-accent/70" />
                {t("chat.retrieving")}
              </div>
            ) : null}
            <div ref={endRef} />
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
            placeholder={t("panel.askPlaceholder")}
            className="min-h-[54px] resize-none border-0 bg-transparent px-1.5 py-1 text-[11.5px] focus:ring-0"
          />
          <div className="flex items-center justify-end pt-0.5">
            <Button
              size="sm"
              variant="primary"
              onClick={() => void send()}
              disabled={!input.trim() || pending}
              loading={pending}
            >
              <Send className="h-3 w-3" />
              {t("chat.send")}
            </Button>
          </div>
        </div>
      </div>
    </aside>
  );
}
