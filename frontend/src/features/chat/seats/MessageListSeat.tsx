import type { ComponentProps, RefObject } from "react";

import type { Citation } from "@/lib/types";
import type { ChatInteractionRecord } from "@/store/chatInteractions";

import { MessageList } from "../MessageList";
import type { ChatInteraction, UiMessage } from "../useChatSession";

/**
 * H5 第三刀 ③（docs/56）：AI 面板「消息列表」区块 seat（props-only）。
 *
 * 从 AiPanel 巨石中整体迁出的滚动容器 + MessageList 挂载，DOM 输出与迁移前
 * 完全一致（seat 本身不渲染额外元素）。滚动 ref 由编排层传入以保留
 * "近底部跟随流式输出 / 会话切换恢复滚动位置" 的行为；消息、交互卡、
 * 加载更早与各类打开动作全部通过 props 注入。
 */
export function MessageListSeat({
  scrollerRef,
  onScroll,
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
  onProceedPlan,
  canApprovePlan,
  onRestoreCheckpoint,
  workspaceId,
  conversationId,
  home,
}: {
  /** 滚动容器 ref（编排层持有，用于跟随流式输出与滚动位置恢复）。 */
  scrollerRef: RefObject<HTMLDivElement | null>;
  onScroll: () => void;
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
  onProceedPlan?: (planText: string) => void;
  canApprovePlan?: boolean;
  onRestoreCheckpoint?: (checkpointId: string) => void;
  workspaceId?: string;
  conversationId?: string;
  home: ComponentProps<typeof MessageList>["home"];
}) {
  return (
    <div
      ref={scrollerRef}
      onScroll={onScroll}
      // scroll-list 把滚动放进独立合成层；overflow-y-auto 保留（现有测试断言依赖这个类名）。
      className="scroll-list min-h-0 flex-1 overflow-y-auto px-3 py-3"
    >
      <MessageList
        messages={messages}
        storedInteractions={storedInteractions}
        interaction={interaction}
        answer={answer}
        setAnswer={setAnswer}
        onResolve={onResolve}
        pending={pending}
        hideTodosIndex={hideTodosIndex}
        hasEarlier={hasEarlier}
        loadingEarlier={loadingEarlier}
        onLoadEarlier={onLoadEarlier}
        onCitation={onCitation}
        workspaceId={workspaceId}
        conversationId={conversationId}
        onEdit={onEdit}
        onRewind={onRewind}
        onRegenerate={onRegenerate}
        onOpenFile={onOpenFile}
        onPreviewFile={onPreviewFile}
        onOpenRun={onOpenRun}
        onProceedPlan={onProceedPlan}
        canApprovePlan={canApprovePlan}
        onRestoreCheckpoint={onRestoreCheckpoint}
        home={home}
      />
    </div>
  );
}
