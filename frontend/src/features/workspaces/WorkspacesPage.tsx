import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Boxes,
  FolderGit2,
  HardDrive,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Input } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { useWorkspaceStore } from "@/store/workspace";
import { cn, languageLabel, timeAgo } from "@/lib/utils";
import { AddWorkspaceDialog } from "./AddWorkspaceDialog";

/** 面向客户的项目指挥大厅：聚合代码库、索引就绪度与实时检索。 */
export default function WorkspacesPage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const currentWorkspaceId = useWorkspaceStore((state) => state.currentWorkspaceId);
  const setCurrentWorkspace = useWorkspaceStore((state) => state.setCurrentWorkspace);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<Workspace | null>(null);
  const [reindexingId, setReindexingId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");

  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: api.listWorkspaces });
  const items = useMemo(() => workspaces.data ?? [], [workspaces.data]);
  const indexed = items.filter((workspace) => workspace.active_index_job_id).length;
  const languageCount = useMemo(() => {
    const langs = new Set<string>();
    items.forEach((ws) => {
      if (ws.primary_language) langs.add(ws.primary_language);
      ws.languages.forEach((lang) => langs.add(lang));
    });
    return langs.size;
  }, [items]);

  const filteredItems = useMemo(() => {
    const needle = searchQuery.trim().toLowerCase();
    if (!needle) return items;
    return items.filter((workspace) =>
      `${workspace.name} ${workspace.root_path} ${workspace.primary_language ?? ""} ${workspace.languages.join(" ")}`
        .toLowerCase()
        .includes(needle),
    );
  }, [items, searchQuery]);

  const reindex = useMutation({
    mutationFn: (id: string) => api.startIndex(id),
    onMutate: (id) => setReindexingId(id),
    onSettled: () => setReindexingId(null),
    onSuccess: () => {
      toast.success(t("ws.toastIndexStarted"));
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["index-jobs"] });
    },
    onError: (error: Error) => toast.error(t("ws.toastIndexFailed"), { description: error.message }),
  });

  const remove = useMutation({
    mutationFn: (id: string) => api.deleteWorkspace(id),
    onSuccess: (_, id) => {
      toast.success(t("ws.toastRemoved"));
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      setPendingDelete(null);
      if (currentWorkspaceId === id) {
        setCurrentWorkspace(null);
        navigate("/workspaces");
      }
    },
    onError: (error: Error) => toast.error(t("ws.toastRemoveFailed"), { description: error.message }),
  });

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[1220px] space-y-6 px-6 py-7 sm:px-10 sm:py-9">
        {/* 页面标题区：标题 + 一行事实 + 检索与主行动，不套卡片 */}
        <header className="flex flex-col gap-4 border-b border-line pb-5 lg:flex-row lg:items-end lg:justify-between">
          <div>
            <h1 className="text-2xl font-semibold tracking-[-0.025em] text-slate-100">
              {t("ws.title")}
            </h1>
            <p className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-meta text-slate-500">
              <span className="tabular-nums">{items.length} 个项目</span>
              <span aria-hidden="true">·</span>
              <span className="inline-flex items-center gap-1.5">
                <span
                  className={cn(
                    "h-1.5 w-1.5 rounded-full",
                    indexed > 0 ? "bg-mint" : "bg-slate-500",
                  )}
                />
                <span className="tabular-nums">
                  {indexed} {t("status.indexed")}
                </span>
              </span>
              <span aria-hidden="true">·</span>
              <span className="tabular-nums">{languageCount} 种语言栈</span>
            </p>
          </div>

          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            {items.length > 0 ? (
              <div className="relative sm:w-64">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                <Input
                  value={searchQuery}
                  onChange={(event) => setSearchQuery(event.target.value)}
                  placeholder="按名称、路径或语言筛选…"
                  className="pl-8"
                />
              </div>
            ) : null}
            <Button variant="primary" size="md" onClick={() => setDialogOpen(true)}>
              <Plus className="h-3.5 w-3.5" />
              {t("ws.new")}
            </Button>
          </div>
        </header>

        {workspaces.isLoading ? (
          <PageLoading label={t("common.loading")} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={Boxes}
            title={t("ws.emptyTitle")}
            description={t("ws.emptyDesc")}
            action={
              <Button variant="primary" onClick={() => setDialogOpen(true)}>
                <Plus className="h-3.5 w-3.5" />
                {t("ws.emptyAction")}
              </Button>
            }
          />
        ) : filteredItems.length === 0 ? (
          <EmptyState
            icon={Search}
            title="未找到匹配的代码库"
            description="尝试调整关键词或清空筛选条件"
            action={
              <Button variant="secondary" size="sm" onClick={() => setSearchQuery("")}>
                清空筛选
              </Button>
            }
          />
        ) : (
          <div className="grid gap-3.5 md:grid-cols-2 xl:grid-cols-3">
            {filteredItems.map((workspace) => {
              const indexedWorkspace = Boolean(workspace.active_index_job_id);
              const isReindexing = reindexingId === workspace.id;
              const isActive = workspace.id === currentWorkspaceId;
              return (
                <article
                  key={workspace.id}
                  className="group flex flex-col rounded-lg border border-line p-4 transition-colors duration-150 hover:border-line-strong"
                >
                  <div className="flex items-start gap-3">
                    <span className="mt-0.5 shrink-0 text-slate-500">
                      {workspace.source_type === "git" ? (
                        <FolderGit2 className="h-4 w-4" />
                      ) : (
                        <HardDrive className="h-4 w-4" />
                      )}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <h2 className="truncate text-ui font-semibold text-slate-100">
                          {workspace.name}
                        </h2>
                        {isActive ? (
                          <span className="shrink-0 text-micro text-accent">当前</span>
                        ) : null}
                      </div>
                      <div
                        className="mt-1 truncate font-mono text-micro text-slate-500"
                        title={workspace.root_path}
                      >
                        {workspace.root_path}
                      </div>
                    </div>
                  </div>

                  {workspace.error_message ? (
                    <div className="mt-2.5 text-micro leading-relaxed text-rose">
                      {workspace.error_message}
                    </div>
                  ) : null}

                  {/* 一行事实：语言 · 索引状态 · 最近打开；次要动作只在悬浮时出现 */}
                  <div className="mt-3 flex items-center gap-2 border-t border-line pt-3 text-micro text-slate-500">
                    <span className="shrink-0">{languageLabel(workspace.primary_language)}</span>
                    <span aria-hidden="true">·</span>
                    <span
                      className={cn(
                        "inline-flex shrink-0 items-center gap-1.5",
                        indexedWorkspace && "text-mint",
                      )}
                    >
                      <span
                        className={cn(
                          "h-1.5 w-1.5 rounded-full",
                          indexedWorkspace ? "bg-mint" : "bg-slate-500",
                        )}
                      />
                      {indexedWorkspace ? t("ws.indexReady") : t("ws.noIndex")}
                    </span>
                    <span className="truncate tabular-nums">
                      {timeAgo(workspace.last_opened_at ?? workspace.created_at)}
                    </span>
                    <div className="ml-auto flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity duration-150 focus-within:opacity-100 group-hover:opacity-100">
                      <Button
                        size="icon"
                        variant="ghost"
                        title={t("topbar.reindex")}
                        aria-label={t("topbar.reindex")}
                        loading={isReindexing}
                        onClick={() => reindex.mutate(workspace.id)}
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        size="icon"
                        variant="ghost"
                        title={t("ws.removeTitle")}
                        aria-label={t("ws.removeTitle")}
                        className="hover:text-rose"
                        onClick={() => setPendingDelete(workspace)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  </div>

                  <Button
                    size="sm"
                    variant="secondary"
                    className="mt-3 w-full justify-center"
                    onClick={() => navigate(`/w/${workspace.id}/code`)}
                  >
                    {t("ws.open")}
                    <ArrowRight className="h-3 w-3" />
                  </Button>
                </article>
              );
            })}
          </div>
        )}
      </div>

      <AddWorkspaceDialog open={dialogOpen} onOpenChange={setDialogOpen} />

      <Modal
        open={Boolean(pendingDelete)}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
        title={t("ws.removeTitle")}
        description={t("ws.removeDesc", { name: pendingDelete?.name ?? "" })}
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingDelete(null)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="danger"
              loading={remove.isPending}
              onClick={() => pendingDelete && remove.mutate(pendingDelete.id)}
            >
              <Trash2 className="h-3.5 w-3.5" />
              {t("common.remove")}
            </Button>
          </>
        }
      >
        <div className="space-y-3 text-ui leading-relaxed text-slate-400">
          <p>{t("ws.removeBody")}</p>
          {pendingDelete?.source_type === "git" ? (
            <div className="rounded-lg border border-amber/20 bg-amber/[0.05] px-3 py-2 text-meta text-amber/90">
              {t("ws.removeCloneBody")}
            </div>
          ) : null}
        </div>
      </Modal>
    </div>
  );
}
