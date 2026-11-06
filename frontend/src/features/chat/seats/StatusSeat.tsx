import type { ChatStep } from "@/lib/api";
import type { GitChange, MCPServer, TestRun } from "@/lib/types";

import { StatusPopover } from "../TurnContext";

/**
 * H5 第三刀 ③（docs/56）：AI 面板「状态」浮层 seat（props-only）。
 *
 * 从 AiPanel 巨石中整体迁出的 JSX（遮罩 + StatusPopover），渲染输出与迁移前
 * 完全一致：seat 不带任何包裹元素、不发请求、不订阅 store；`statusOpen`
 * 的开关状态保留在 AiPanel 编排层，由 `onDismiss` 回调关闭。
 */
export function StatusSeat({
  changes,
  branch,
  steps,
  tests,
  servers,
  onOpenChange,
  onOpenTests,
  onDismiss,
}: {
  changes: GitChange[];
  branch?: string;
  steps: ChatStep[];
  tests: TestRun[];
  servers: MCPServer[];
  onOpenChange: (change: GitChange) => void;
  onOpenTests: () => void;
  onDismiss: () => void;
}) {
  return (
    <>
      <div
        className="absolute inset-x-0 bottom-0 top-9 z-10"
        onClick={onDismiss}
      />
      <StatusPopover
        changes={changes}
        branch={branch}
        steps={steps}
        tests={tests}
        servers={servers}
        onOpenChange={onOpenChange}
        onOpenTests={onOpenTests}
      />
    </>
  );
}
