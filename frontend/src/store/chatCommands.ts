import { create } from "zustand";

interface ChatCommandState {
  newSessionTick: number;
  requestedConversationId: string | null;
  requestNewSession: () => void;
  requestConversation: (id: string) => void;
  consumeConversation: () => void;
}

/** 命令面板 → AI 面板的单向命令通道。 */
export const useChatCommands = create<ChatCommandState>((set) => ({
  newSessionTick: 0,
  requestedConversationId: null,
  requestNewSession: () => set((state) => ({ newSessionTick: state.newSessionTick + 1 })),
  requestConversation: (requestedConversationId) => set({ requestedConversationId }),
  consumeConversation: () => set({ requestedConversationId: null }),
}));
