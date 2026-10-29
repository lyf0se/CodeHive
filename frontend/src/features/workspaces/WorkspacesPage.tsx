import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Boxes,
  Database,
  FolderGit2,
  HardDrive,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { useWorkspaceStore } from "@/store/workspace";
import { languageLabel, timeAgo } from "@/lib/utils";
import { AddWorkspaceDialog } from "./AddWorkspaceDialog";

export default function WorkspacesPage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const currentWorkspaceId = useWorkspaceStore((state) => state.currentWorkspaceId);
  const setCurrentWorkspace = useWorkspaceStore((state) => state.setCurrentWorkspace);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<Workspace | null>(null);
  const [reindexingId, setReindexingId] = useState<string | null>(null);

  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: api.listWorkspaces });
  const items = workspaces.data ?? [];
  const indexed = items.filter((workspace) => workspace.active_index_job_id).length;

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
      <div className="mx-auto max-w-[1100px] space-y-3 p-5">
        <header className="flex items-center gap-3">
          <h1 className="text-[15px] font-medium text-slate-100">{t("ws.title")}</h1>
          <span className="font-mono text-[10px] text-slate-600">
            {items.length} · {indexed} {t("status.indexed")}
          </span>
          <Button
            variant="primary"
            size="sm"
            className="ml-auto"
            onClick={() => setDialogOpen(true)}
          >
            <Plus className="h-3.5 w-3.5" />
            {t("ws.new")}
          </Button>
        </header>

        {workspaces.isLoading ? (
          <PageLoading label={t("common.loading")} />
        ) : items.length === 0 ? (
          <div className="panel p-6">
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
          </div>
        ) : (
          <div className="grid gap-3 md:grid-cols-2">
            {items.map((workspace) => {
              const indexedWorkspace = Boolean(workspace.active_index_job_id);
              const isReindexing = reindexingId === workspace.id;
              return (
                <article
                  key={workspace.id}
                  className="panel flex flex-col p-4 transition-colors hover:border-line-strong"
                >
                  <div className="flex items-start gap-3">
                    <div className="rounded-lg border border-line bg-white/[0.03] p-2 text-slate-400">
                      {workspace.source_type === "git" ? (
                        <FolderGit2 className="h-4 w-4" />
                      ) : (
                        <HardDrive className="h-4 w-4" />
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <h2 className="truncate text-[13px] font-medium text-slate-100">
                          {workspace.name}
                        </h2>
                        <StatusBadge status={indexedWorkspace ? workspace.status || "ready" : "none"} />
                      </div>
                      <div className="mt-1 truncate font-mono text-[10px] text-slate-600">
                        {workspace.root_path}
                      </div>
                    </div>
                  </div>

                  <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                    <Badge tone="border-accent/20 bg-accent/[0.06] text-accent-soft">
                      {languageLabel(workspace.primary_language)}
                    </Badge>
                    {workspace.languages.slice(1, 4).map((language) => (
                      <Badge key={language}>{language}</Badge>
                    ))}
                  </div>

                  {workspace.error_message ? (
                    <div className="mt-2 rounded-md border border-rose/20 bg-rose/[0.05] px-2 py-1.5 text-[10.5px] leading-relaxed text-rose/80">
                      {workspace.error_message}
                    </div>
                  ) : null}

                  <div className="mt-3 flex items-center gap-2 border-t border-line pt-2.5 font-mono text-[9.5px] text-slate-600">
                    <Database className="h-3 w-3" />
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
                        className="text-slate-600 hover:text-rose"
                        onClick={() => setPendingDelete(workspace)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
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
        <div className="space-y-3 text-[12px] leading-relaxed text-slate-400">
          <p>{t("ws.removeBody")}</p>
          {pendingDelete?.source_type === "git" ? (
            <div className="rounded-lg border border-amber/20 bg-amber/[0.05] px-3 py-2 text-[11px] text-amber/90">
              {t("ws.removeCloneBody")}
            </div>
          ) : null}
        </div>
      </Modal>
    </div>
  );
}
