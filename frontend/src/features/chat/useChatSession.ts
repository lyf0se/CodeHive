import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Citation } from "@/lib/types";

export interface UiMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  failed?: boolean;
}

/**
 * Conversation state shared by the AI side panel. Kept out of the component so
 * the panel can be unmounted/re-mounted without losing the thread identity.
 */
export function useChatSession(workspaceId?: string) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const conversations = useQuery({
    queryKey: ["conversations", workspaceId],
    queryFn: () => api.conversations(workspaceId!),
    enabled: Boolean(workspaceId),
  });

  useEffect(() => {
    setMessages([]);
    setConversationId(null);
    setInput("");
  }, [workspaceId]);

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

  const send = async (override?: string) => {
    const text = (override ?? input).trim();
    if (!text || pending || !workspaceId) return;
    setMessages((prev) => [...prev, { id: crypto.randomUUID(), role: "user", content: text }]);
    setInput("");
    setPending(true);
    try {
      const response = await api.chat(workspaceId, {
        message: text,
        conversation_id: conversationId ?? undefined,
      });
      setConversationId(response.conversation_id);
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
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

  return {
    messages,
    input,
    setInput,
    pending,
    conversationId,
    conversations,
    startNewSession,
    openConversation,
    send,
  };
}
