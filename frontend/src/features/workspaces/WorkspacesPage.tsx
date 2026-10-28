import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Boxes,
  Database,
  FolderGit2,
  HardDrive,
  Layers,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
} from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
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
      <div className="mx-auto max-w-[1280px] space-y-4 p-4 sm:p-6">
        <section className="panel relative overflow-hidden p-6">
          <div className="pointer-events-none absolute inset-0 grid-bg opacity-40" />
          <div className="pointer-events-none absolute -right-20 -top-24 h-64 w-64 rounded-full bg-accent/[0.08] blur-[80px]" />
          <div className="relative flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between">
            <div>
              <div className="mono-label flex items-center gap-2">
                <Sparkles className="h-3 w-3 text-accent" />
                {t("ws.registry")}
              </div>
              <h1 className="mt-2 text-2xl font-semibold tracking-tight text-slate-50">
                {t("ws.title")}
              </h1>
              <p className="mt-1.5 max-w-xl text-xs leading-relaxed text-slate-500">
                {t("ws.subtitle")}
              </p>
              <div className="mt-4 flex flex-wrap items-center gap-2">
                <div className="rounded-lg border border-line bg-ink-950/50 px-3 py-1.5">
                  <span className="font-mono text-sm text-slate-200">{items.length}</span>
                  <span className="ml-1.5 text-[10px] uppercase tracking-wide text-slate-600">
                    {t("ws.statWorkspaces")}
                  </span>
                </div>
                <div className="rounded-lg border border-line bg-ink-950/50 px-3 py-1.5">
                  <span className="font-mono text-sm text-mint">{indexed}</span>
                  <span className="ml-1.5 text-[10px] uppercase tracking-wide text-slate-600">
                    {t("ws.statIndexed")}
                  </span>
                </div>
                <Badge className="border-accent/25 bg-accent/[0.06] text-accent-soft">
                  Python · Java
                </Badge>
              </div>
            </div>
            <Button variant="primary" size="md" onClick={() => setDialogOpen(true)}>
              <Plus className="h-4 w-4" />
              {t("ws.new")}
            </Button>
          </div>
        </section>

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
          <div className="grid gap-4 md:grid-cols-2">
            {items.map((workspace) => {
              const indexedWorkspace = Boolean(workspace.active_index_job_id);
              const isReindexing = reindexingId === workspace.id;
              return (
                <article
                  key={workspace.id}
                  className="panel group relative flex flex-col overflow-hidden transition-colors hover:border-line-strong"
                >
                  <div
                    className="h-0.5 w-full"
                    style={{
                      background:
                        workspace.primary_language === "java"
                          ? "linear-gradient(90deg, color-mix(in srgb, var(--color-amber) 70%, transparent), transparent)"
                          : "linear-gradient(90deg, color-mix(in srgb, var(--color-accent) 70%, transparent), transparent)",
                    }}
                  />
                  <div className="flex flex-1 flex-col p-5">
                    <div className="flex items-start gap-3">
                      <div className="rounded-xl border border-line bg-white/[0.03] p-2.5 text-slate-400">
                        {workspace.source_type === "git" ? (
                          <FolderGit2 className="h-4.5 w-4.5" />
                        ) : (
                          <HardDrive className="h-4.5 w-4.5" />
                        )}
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <h2 className="truncate text-[14px] font-medium text-slate-100">
                            {workspace.name}
                          </h2>
                          <StatusBadge
                            status={indexedWorkspace ? workspace.status || "ready" : "none"}
                          />
                        </div>
                        <div className="mt-1 truncate font-mono text-[10.5px] text-slate-600">
                          {workspace.root_path}
                        </div>
                      </div>
                    </div>

                    <div className="mt-3 flex flex-wrap items-center gap-1.5">
                      <Badge tone="border-accent/20 bg-accent/[0.06] text-accent-soft">
                        {languageLabel(workspace.primary_language)}
                      </Badge>
                      {workspace.languages.slice(1, 4).map((language) => (
                        <Badge key={language}>{language}</Badge>
                      ))}
                      {workspace.git_branch ? (
                        <span className="font-mono text-[9.5px] text-slate-600">
                          {workspace.git_branch}
                        </span>
                      ) : null}
                    </div>

                    {workspace.error_message ? (
                      <div className="mt-3 rounded-lg border border-rose/20 bg-rose/[0.05] px-2.5 py-2 text-[10.5px] leading-relaxed text-rose/80">
                        {workspace.error_message}
                      </div>
                    ) : null}

                    <div className="mt-4 flex items-center gap-3 font-mono text-[9.5px] text-slate-600">
                      <span className="inline-flex items-center gap-1">
                        <Database className="h-3 w-3" />
                        {indexedWorkspace ? t("ws.indexReady") : t("ws.noIndex")}
                      </span>
                      <span>·</span>
                      <span>{workspace.source_type}</span>
                      <span>·</span>
                      <span>{timeAgo(workspace.last_opened_at ?? workspace.created_at)}</span>
                    </div>

                    <div className="mt-4 flex items-center gap-2 border-t border-line pt-3">
                      <Button
                        size="sm"
                        variant="primary"
                        className="flex-1"
                        onClick={() => navigate(`/w/${workspace.id}/overview`)}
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

        <section className="panel grid gap-0 overflow-hidden sm:grid-cols-3">
          {[
            {
              icon: HardDrive,
              title: t("ws.featureLocalTitle"),
              body: t("ws.featureLocalBody"),
            },
            {
              icon: Layers,
              title: t("ws.featureAstTitle"),
              body: t("ws.featureAstBody"),
            },
            {
              icon: Sparkles,
              title: t("ws.featureAgentTitle"),
              body: t("ws.featureAgentBody"),
            },
          ].map((item, index) => (
            <div
              key={item.title}
              className={`flex items-start gap-3 p-5 ${index > 0 ? "sm:border-l border-line" : ""}`}
            >
              <item.icon className="mt-0.5 h-4 w-4 shrink-0 text-accent/70" />
              <div>
                <div className="text-[12px] font-medium text-slate-200">{item.title}</div>
                <p className="mt-1 text-[11px] leading-relaxed text-slate-500">{item.body}</p>
              </div>
            </div>
          ))}
        </section>

        <div className="flex items-center justify-between rounded-lg border border-line bg-white/[0.015] px-4 py-2.5">
          <span className="font-mono text-[10px] text-slate-600">
            {t("ws.registered", { count: items.length, indexed })}
          </span>
          <Link
            to={items[0] ? `/w/${items[0].id}/overview` : "/workspaces"}
            className="text-[10.5px] text-slate-500 transition hover:text-accent"
          >
            {t("ws.recent")}
          </Link>
        </div>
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
