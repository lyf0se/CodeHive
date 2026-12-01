import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Boxes,
  Database,
  FolderGit2,
  HardDrive,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Logo } from "@/components/layout/Logo";
import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Input } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { useWorkspaceStore } from "@/store/workspace";
import { languageLabel, timeAgo } from "@/lib/utils";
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
    <div className="workbench-dot-grid h-full overflow-y-auto">
      <div className="mx-auto max-w-[1220px] space-y-5 p-5 sm:p-7">
        {/* 指挥大厅顶部概览区 */}
        <header className="panel relative overflow-hidden p-5 sm:p-6">
          <div className="pointer-events-none absolute -right-12 -top-12 h-40 w-40 rounded-full bg-accent/12 blur-3xl" />
          <div className="relative flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
            <div className="flex items-start gap-3.5">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-accent/25 bg-accent/[0.08]">
                <Logo size={24} />
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2.5">
                  <h1 className="text-lg font-semibold tracking-tight text-slate-100">
                    {t("ws.title")}
                  </h1>
                  <Badge tone="border-accent/25 bg-accent/10 text-accent-soft">
                    CodeHive Studio
                  </Badge>
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-2 font-mono text-micro text-slate-400">
                  <span>{items.length} 个项目</span>
                  <span className="text-slate-700">·</span>
                  <span className="text-mint">
                    {indexed} {t("status.indexed")}
                  </span>
                  <span className="text-slate-700">·</span>
                  <span>{languageCount} 种语言栈</span>
                </div>
              </div>
            </div>

            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              {items.length > 0 ? (
                <div className="relative sm:w-64">
                  <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                  <Input
                    value={searchQuery}
                    onChange={(event) => setSearchQuery(event.target.value)}
                    placeholder="按名称、路径或语言筛选…"
                    className="h-8 pl-8 text-xs"
                  />
                </div>
              ) : null}
              <Button variant="primary" size="sm" className="h-8" onClick={() => setDialogOpen(true)}>
                <Plus className="h-3.5 w-3.5" />
                {t("ws.new")}
              </Button>
            </div>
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
                  className="panel group flex flex-col p-4 transition-all duration-200 hover:border-line-strong"
                >
                  <div className="flex items-start gap-3">
                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-line bg-white/[0.03] text-accent-soft transition group-hover:border-accent/30 group-hover:bg-accent/[0.08]">
                      {workspace.source_type === "git" ? (
                        <FolderGit2 className="h-4 w-4" />
                      ) : (
                        <HardDrive className="h-4 w-4" />
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <h2 className="truncate text-[13.5px] font-semibold tracking-tight text-slate-100">
                          {workspace.name}
                        </h2>
                        <StatusBadge status={indexedWorkspace ? workspace.status || "ready" : "none"} />
                      </div>
                      <div
                        className="mt-1 truncate font-mono text-micro text-slate-500"
                        title={workspace.root_path}
                      >
                        {workspace.root_path}
                      </div>
                    </div>
                  </div>

                  <div className="mt-3 flex flex-wrap items-center gap-1.5">
                    <Badge tone="border-accent/25 bg-accent/[0.08] text-accent-soft">
                      {languageLabel(workspace.primary_language)}
                    </Badge>
                    {workspace.languages.slice(1, 4).map((language) => (
                      <Badge key={language}>{language}</Badge>
                    ))}
                    {isActive ? (
                      <Badge tone="border-mint/25 bg-mint/10 text-mint">当前</Badge>
                    ) : null}
                  </div>

                  {workspace.error_message ? (
                    <div className="mt-2.5 rounded-lg border border-rose/25 bg-rose/[0.06] px-2.5 py-1.5 text-micro leading-relaxed text-rose/90">
                      {workspace.error_message}
                    </div>
                  ) : null}

                  <div className="mt-auto pt-3.5">
                    <div className="flex items-center gap-2 border-t border-line pt-3 font-mono text-tiny text-slate-500">
                      <Database className="h-3 w-3 shrink-0" />
                      <span>{indexedWorkspace ? t("ws.indexReady") : t("ws.noIndex")}</span>
                      <span>·</span>
                      <span className="truncate">
                        {timeAgo(workspace.last_opened_at ?? workspace.created_at)}
                      </span>
                      <div className="ml-auto flex items-center gap-1">
                        <Button
                          size="sm"
                          variant="primary"
                          onClick={() => navigate(`/w/${workspace.id}/code`)}
                        >
                          {t("ws.open")}
                          <ArrowRight className="h-3 w-3" />
                        </Button>
                        <Button
                          size="icon"
                          variant="ghost"
                          title={t("topbar.reindex")}
                          loading={isReindexing}
                          onClick={() => reindex.mutate(workspace.id)}
                        >
                          <RefreshCw className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          size="icon"
                          variant="ghost"
                          title={t("ws.removeTitle")}
                          className="text-slate-500 hover:text-rose"
                          onClick={() => setPendingDelete(workspace)}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </div>
                  </div>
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
