import { useEffect, useMemo, useRef, useState } from "react";
import { GitBranch, RefreshCw, X } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { useI18n } from "@/i18n";
import { api, ApiError, type ConversationTreeNode } from "@/lib/api";
import { cn } from "@/lib/utils";

/** 扁平节点还原后的树行：depth 只在出现分支时递增，避免线性长对话向右无限缩进。 */
export interface ConversationTreeRow {
  node: ConversationTreeNode;
  depth: number;
  isBranchRoot?: boolean;
}

type Translate = (key: string, vars?: Record<string, string | number>) => string;

/** 判断节点是否属于面向用户展示的有效对话分支节点（过滤内部链路与纯工具调用步）。 */
export function isVisibleTreeNode(node: ConversationTreeNode): boolean {
  if (node.kind === "compaction" || node.kind === "branch_summary") {
    return true;
  }
  if (node.kind !== "message") {
    return false;
  }
  if (node.role === "user") {
    return true;
  }
  if (node.role === "assistant") {
    return !node.is_tool_turn;
  }
  return false;
}

/** 将可能指向被过滤内部叶子节点的 active_entry_id 向上解析为最近一个可见节点 ID。 */
export function resolveEffectiveActiveId(
  nodes: ConversationTreeNode[],
  activeEntryId: string | null,
): string | null {
  if (!activeEntryId) return null;
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const visited = new Set<string>();
  let cursor: string | null = activeEntryId;
  while (cursor && !visited.has(cursor)) {
    visited.add(cursor);
    const current = byId.get(cursor);
    if (!current) return null;
    if (isVisibleTreeNode(current)) return current.id;
    cursor = current.parent_id;
  }
  return null;
}

function visibleRoleBadge(
  node: ConversationTreeNode,
  t: Translate,
): { label: string; className: string } {
  if (node.kind === "compaction") {
    return {
      label: t("chat.tree.roleCompaction"),
      className: "border-line bg-[var(--surface-hover)] text-slate-400",
    };
  }
  if (node.kind === "branch_summary") {
    return {
      label: t("chat.tree.roleBranchSummary"),
      className: "border-amber/30 bg-amber/10 text-amber",
    };
  }
  if (node.role === "user") {
    return {
      label: t("chat.tree.roleUser"),
      className: "border-accent/30 bg-accent/10 text-accent-soft",
    };
  }
  return {
    label: t("chat.tree.roleAssistant"),
    className: "border-violet/30 bg-violet/10 text-violet",
  };
}

/**
 * 净化并还原分支树：
 * 1. 过滤底层噪音节点（db_draft_link/tool_result/model_change/纯工具中间步）；
 * 2. 将保留节点的子节点无损挂回最近可见祖先；
 * 3. 采用 Git log 式分支缩进：线性连续节点保持同一缩进，仅父节点存在 >=2 个可见子节点时才向右分叉缩进。
 */
export function buildConversationTreeRows(
  nodes: ConversationTreeNode[],
): ConversationTreeRow[] {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const visibleNodes = nodes.filter(isVisibleTreeNode);
  const visibleSet = new Set(visibleNodes.map((node) => node.id));

  const findVisibleParent = (node: ConversationTreeNode): string | null => {
    const visited = new Set<string>([node.id]);
    let cursor = node.parent_id;
    while (cursor && !visited.has(cursor)) {
      visited.add(cursor);
      if (visibleSet.has(cursor)) return cursor;
      const ancestor = byId.get(cursor);
      if (!ancestor) return null;
      cursor = ancestor.parent_id;
    }
    return null;
  };

  const children = new Map<string | null, ConversationTreeNode[]>();
  for (const node of visibleNodes) {
    const parent = findVisibleParent(node);
    const bucket = children.get(parent) ?? [];
    bucket.push(node);
    children.set(parent, bucket);
  }
  for (const bucket of children.values()) {
    bucket.sort(
      (a, b) => a.created_at - b.created_at || a.id.localeCompare(b.id),
    );
  }

  const rows: ConversationTreeRow[] = [];
  const visited = new Set<string>();
  const walk = (node: ConversationTreeNode, depth: number, isBranchRoot: boolean) => {
    if (visited.has(node.id)) return;
    visited.add(node.id);
    rows.push({ node, depth, isBranchRoot });
    const kids = children.get(node.id) ?? [];
    const branched = kids.length > 1;
    const nextDepth = branched ? depth + 1 : depth;
    for (const child of kids) {
      walk(child, nextDepth, branched);
    }
  };
  const roots = children.get(null) ?? [];
  const rootBranched = roots.length > 1;
  for (const rootNode of roots) {
    walk(rootNode, 0, rootBranched);
  }

  // 兜底：环形或异常孤立可见节点仍然展示。
  for (const node of visibleNodes) {
    if (visited.has(node.id)) continue;
    visited.add(node.id);
    rows.push({ node, depth: 0 });
  }
  return rows;
}

/** 切换失败时按状态码给出可理解的提示文案。 */
function describeSwitchError(error: unknown, t: Translate): string {
  if (error instanceof ApiError) {
    if (error.status === 404) return t("chat.tree.switchNotFound");
    if (error.status === 409) return t("chat.tree.switchConflict");
    return t("chat.tree.switchFailed", { message: error.message });
  }
  const message = error instanceof Error ? error.message : String(error);
  return t("chat.tree.switchFailed", { message });
}

/**
 * 会话树导航面板：展示当前会话的分支树，点击节点确认后切换分支。
 *
 * 数据与切换请求由本组件负责；切换成功后通过 `onSwitched` 通知 AiPanel
 * 复用既有 openConversation 机制重新加载消息。
 */
export function ConversationTreePanel({
  workspaceId,
  conversationId,
  open,
  disabled = false,
  onClose,
  onSwitched,
  isSessionCurrent,
  onSwitchPendingChange,
}: {
  workspaceId: string;
  conversationId: string;
  open: boolean;
  /** 会话正在生成时禁止切换，避免与进行中的回合冲突。 */
  disabled?: boolean;
  onClose: () => void;
  onSwitched: (conversationId: string) => void;
  /**
   * 由 AiPanel 注入的会话身份校验：读取父组件当前 workspace/conversation。
   * 面板会因 key 变化而卸载重挂，迟到的切换回调只能通过该回调感知“已换会话”。
   */
  isSessionCurrent?: () => boolean;
  /** 切换请求进出在途态时通知父组件，用于阻断发送、自动出队与切换类快捷键。 */
  onSwitchPendingChange?: (pending: boolean) => void;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [target, setTarget] = useState<ConversationTreeNode | null>(null);
  const [summary, setSummary] = useState(false);
  const [switchError, setSwitchError] = useState<string | null>(null);

  // 当前会话身份快照：面板被复用（未重挂）时也能发现 prop 已切换。
  const sessionKey = `${workspaceId}:${conversationId}`;
  const liveSessionKeyRef = useRef(sessionKey);
  liveSessionKeyRef.current = sessionKey;
  const sessionStillCurrent = (startedKey: string) =>
    startedKey === liveSessionKeyRef.current && (isSessionCurrent?.() ?? true);

  const treeQuery = useQuery({
    queryKey: ["conversation-tree", workspaceId, conversationId],
    queryFn: () => api.getConversationTree(workspaceId, conversationId),
    enabled: open && Boolean(workspaceId && conversationId),
    retry: false,
  });

  const rawNodes = useMemo(() => treeQuery.data?.nodes ?? [], [treeQuery.data]);
  const rows = useMemo(
    () => buildConversationTreeRows(rawNodes),
    [rawNodes],
  );
  const activeId = useMemo(
    () => resolveEffectiveActiveId(rawNodes, treeQuery.data?.active_entry_id ?? null),
    [rawNodes, treeQuery.data?.active_entry_id],
  );

  const switchMutation = useMutation({
    mutationFn: (input: { entryId: string; summary: boolean }) =>
      api.switchConversationBranch(
        workspaceId,
        conversationId,
        input.entryId,
        input.summary,
      ),
    // 发起时记录会话身份，成功后先校验再落地，避免迟到的响应把用户跳回旧会话。
    onMutate: () => ({ sessionKey }),
    onSuccess: async (result, _input, context) => {
      if (!sessionStillCurrent(context?.sessionKey ?? sessionKey)) return;
      setTarget(null);
      setSummary(false);
      setSwitchError(null);
      toast.success(
        result.summary_added
          ? t("chat.tree.switchedWithSummary")
          : t("chat.tree.switched"),
      );
      await queryClient.invalidateQueries({
        queryKey: ["conversation-tree", workspaceId, conversationId],
      });
      // 分支切换会改写当前分支的消息视图与上下文占用，必须同步失效
      // AiPanel 依赖的 context 查询，否则头部统计仍停留在旧分支。
      await queryClient.invalidateQueries({
        queryKey: ["context", workspaceId, conversationId],
      });
      onSwitched(result.conversation_id || conversationId);
    },
    onError: (error: unknown, _input, context) => {
      // 旧会话的失败提示不应弹到新会话上。
      if (!sessionStillCurrent(context?.sessionKey ?? sessionKey)) return;
      const message = describeSwitchError(error, t);
      setSwitchError(message);
      toast.error(message);
    },
  });

  // 切换在途态上抛：父组件据此暂停发送、队列自动出队与切换类快捷键。
  // 回调存进 ref，避免父组件传入新函数导致重复通知；卸载时复位，防止状态卡死。
  const switchPendingCallbackRef = useRef(onSwitchPendingChange);
  switchPendingCallbackRef.current = onSwitchPendingChange;
  useEffect(() => {
    switchPendingCallbackRef.current?.(switchMutation.isPending);
  }, [switchMutation.isPending]);
  useEffect(
    () => () => {
      switchPendingCallbackRef.current?.(false);
    },
    [],
  );

  const selectNode = (node: ConversationTreeNode) => {
    setSwitchError(null);
    setSummary(false);
    setTarget(node);
  };

  const closeDialog = () => {
    // 切换请求在途时禁止关闭/取消，避免请求成功后界面状态与用户预期错位。
    if (switchMutation.isPending) return;
    setTarget(null);
    setSwitchError(null);
  };

  const confirmSwitch = () => {
    if (!target || disabled || switchMutation.isPending) return;
    switchMutation.mutate({ entryId: target.id, summary });
  };

  return (
    <section
      className="shrink-0 border-b border-line bg-[var(--surface-sunken)]"
      aria-label={t("chat.tree.title")}
    >
      <div className="flex h-8 items-center gap-1.5 px-2.5">
        <GitBranch className="h-3.5 w-3.5 shrink-0 text-slate-500" />
        <span className="min-w-0 flex-1 truncate font-mono text-micro font-medium text-slate-400">
          {t("chat.tree.title")}
        </span>
        <button
          type="button"
          title={t("chat.tree.refresh")}
          aria-label={t("chat.tree.refresh")}
          onClick={() => void treeQuery.refetch()}
          className="rounded-md p-1 text-slate-500 transition hover:bg-[var(--surface-active)] hover:text-slate-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/45"
        >
          <RefreshCw
            className={cn("h-3 w-3", treeQuery.isFetching && "animate-spin")}
          />
        </button>
        <button
          type="button"
          title={t("chat.tree.close")}
          aria-label={t("chat.tree.close")}
          onClick={onClose}
          className="rounded-md p-1 text-slate-500 transition hover:bg-[var(--surface-active)] hover:text-slate-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/45"
        >
          <X className="h-3 w-3" />
        </button>
      </div>

      <div className="max-h-64 overflow-y-auto px-1.5 pb-2">
        {treeQuery.isPending ? (
          <p className="px-1.5 py-3 text-micro text-slate-600">
            {t("chat.tree.loading")}
          </p>
        ) : treeQuery.isError ? (
          <div role="alert" className="space-y-1.5 px-1.5 py-2">
            <p className="text-micro text-rose">
              {t("chat.tree.loadFailed", {
                message:
                  treeQuery.error instanceof Error
                    ? treeQuery.error.message
                    : String(treeQuery.error),
              })}
            </p>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => void treeQuery.refetch()}
            >
              {t("chat.tree.retry")}
            </Button>
          </div>
        ) : rows.length === 0 ? (
          <p className="px-1.5 py-3 text-micro text-slate-600">
            {t("chat.tree.empty")}
          </p>
        ) : (
          <ul role="tree" aria-label={t("chat.tree.title")} className="space-y-0.5">
            {rows.map(({ node, depth, isBranchRoot }) => {
              const isActive = node.id === activeId;
              const badge = visibleRoleBadge(node, t);
              return (
                <li
                  key={node.id}
                  role="treeitem"
                  aria-level={depth + 1}
                  aria-selected={isActive}
                  data-depth={depth}
                  data-active={isActive ? "true" : undefined}
                  className="relative"
                >
                  {depth > 0 ? (
                    <>
                      <span
                        aria-hidden="true"
                        className="pointer-events-none absolute bottom-0 top-0 w-px bg-line"
                        style={{ left: (depth - 1) * 14 + 9 }}
                      />
                      {isBranchRoot ? (
                        <span
                          aria-hidden="true"
                          className="pointer-events-none absolute h-px w-2 bg-line"
                          style={{ left: (depth - 1) * 14 + 9, top: "50%" }}
                        />
                      ) : null}
                    </>
                  ) : null}
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => selectNode(node)}
                    title={node.preview}
                    style={{ paddingLeft: 8 + depth * 14 }}
                    className={cn(
                      "group flex w-full min-w-0 items-center gap-1.5 rounded-md py-1 pr-1.5 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/45 disabled:cursor-not-allowed disabled:opacity-50",
                      isActive
                        ? "bg-accent/10 text-accent-soft"
                        : "text-slate-300 hover:bg-[var(--surface-hover)] hover:text-slate-100",
                    )}
                  >
                    <span
                      aria-hidden="true"
                      className={cn(
                        "h-1.5 w-1.5 shrink-0 rounded-full",
                        node.role === "user"
                          ? "bg-accent"
                          : node.kind === "branch_summary"
                            ? "bg-amber"
                            : node.kind === "compaction"
                              ? "bg-slate-400"
                              : "bg-violet",
                        isActive ? "opacity-100 ring-2 ring-accent/30" : "opacity-70",
                      )}
                    />
                    <span className="min-w-0 flex-1 truncate text-meta">
                      {node.preview || t("chat.tree.noPreview")}
                    </span>
                    <span
                      className={cn(
                        "shrink-0 rounded border px-1.5 py-0 text-[10px] leading-[16px]",
                        badge.className,
                      )}
                    >
                      {badge.label}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      <Modal
        open={Boolean(target)}
        onOpenChange={(next) => {
          if (!next) closeDialog();
        }}
        title={t("chat.tree.confirmTitle")}
        description={t("chat.tree.confirmDesc")}
        footer={
          <>
            <Button
              size="sm"
              variant="ghost"
              disabled={switchMutation.isPending}
              onClick={closeDialog}
            >
              {t("common.cancel")}
            </Button>
            <Button
              size="sm"
              variant="primary"
              loading={switchMutation.isPending}
              disabled={disabled}
              onClick={confirmSwitch}
            >
              {t("chat.tree.confirm")}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="rounded-lg border border-line bg-[var(--surface-sunken)] px-3 py-2">
            <div className="truncate text-xs text-slate-200">
              {target?.preview || t("chat.tree.noPreview")}
            </div>
            <div className="mt-1 font-mono text-micro text-slate-500">
              {target ? visibleRoleBadge(target, t).label : ""}
            </div>
          </div>
          <label className="flex cursor-pointer items-start gap-2 text-xs text-slate-300">
            <input
              type="checkbox"
              checked={summary}
              onChange={(event) => setSummary(event.target.checked)}
              className="mt-0.5 accent-[var(--color-accent)]"
            />
            <span>
              <span className="block">{t("chat.tree.summaryToggle")}</span>
              <span className="mt-0.5 block text-micro text-slate-500">
                {t("chat.tree.summaryHint")}
              </span>
            </span>
          </label>
          {switchError ? (
            <p role="alert" className="text-micro text-rose">
              {switchError}
            </p>
          ) : null}
        </div>
      </Modal>
    </section>
  );
}
