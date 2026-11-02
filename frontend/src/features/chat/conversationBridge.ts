export interface PendingConversation {
  workspaceId: string;
  conversationId: string;
}

let pending: PendingConversation | null = null;

/** 从设置里的记忆面板打开来源会话；面板未挂载时先暂存，挂载后消费。 */
export function requestConversation(
  workspaceId: string,
  conversationId: string,
): void {
  pending = { workspaceId, conversationId };
  window.dispatchEvent(
    new CustomEvent("codehive:open-conversation", {
      detail: { workspaceId, conversationId },
    }),
  );
}

export function consumePendingConversation(
  workspaceId: string,
): string | null {
  if (!pending || pending.workspaceId !== workspaceId) return null;
  const conversationId = pending.conversationId;
  pending = null;
  return conversationId;
}

export const OPEN_CONVERSATION_EVENT = "codehive:open-conversation";
