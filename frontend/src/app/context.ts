import { useOutletContext } from "react-router-dom";

import type { Workspace } from "@/lib/types";

export interface WorkspaceOutletContext {
  workspace?: Workspace;
  /** 从任意子页面（如编辑器空态启动台）一键打开 AI 助手面板。 */
  openAi?: () => void;
  /** 打开全局文件快速跳转面板（Ctrl+P）。 */
  openQuickOpen?: () => void;
  /** 打开全局命令面板（Ctrl+Shift+P）。 */
  openCommandPalette?: () => void;
  /** 切换底部终端面板（Ctrl+`）。 */
  togglePanel?: () => void;
  /** 将左侧栏切换至源代码管理视图。 */
  openScm?: () => void;
}

export function useWorkspaceContext(): WorkspaceOutletContext {
  return useOutletContext<WorkspaceOutletContext>();
}
