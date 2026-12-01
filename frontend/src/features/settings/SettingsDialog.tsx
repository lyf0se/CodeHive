import { useRef, useState, type ChangeEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  Archive,
  ArrowLeft,
  ArrowUpRight,
  Braces,
  Brain,
  Check,
  Copy,
  Database,
  FileCode2,
  FolderGit2,
  GitFork,
  Layers,
  MessageSquare,
  Pencil,
  Plug,
  Plus,
  RefreshCw,
  Search,
  Shield,
  ShieldCheck,
  Sliders,
  Sparkles,
  Trash2,
  Upload,
  Wand2,
  X,
} from "lucide-react";
import { toast } from "sonner";

import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Input, Label, Textarea } from "@/components/ui/Field";
import { Markdown } from "@/components/ui/Markdown";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Conversation, Workspace } from "@/lib/types";
import { cn, formatDateTime, formatNumber, timeAgo } from "@/lib/utils";
import { useWorkspaceStore } from "@/store/workspace";
import { useSettingsStore, type SettingsSection } from "@/store/settings";
import { AiSettingsPanel } from "./AiSettingsPanel";
import { AppSettingsRows } from "./AppSettingsRows";
import { MemorySection } from "./MemorySection";
import { SecuritySection } from "./SecuritySection";

const NAV_GROUPS: {
  groupLabel: string;
  items: { key: SettingsSection; labelKey: string; icon: typeof Sliders }[];
}[] = [
  {
    groupLabel: "工作台",
    items: [
      { key: "general", labelKey: "set.nav.general", icon: Sliders },
      { key: "knowledge", labelKey: "set.nav.knowledge", icon: Database },
    ],
  },
  {
    groupLabel: "智能引擎",
    items: [
      { key: "ai", labelKey: "set.nav.ai", icon: Sparkles },
      { key: "memory", labelKey: "set.nav.memory", icon: Brain },
      { key: "skills", labelKey: "set.nav.skills", icon: Wand2 },
      { key: "mcp", labelKey: "set.nav.mcp", icon: Plug },
    ],
  },
  {
    groupLabel: "治理与归档",
    items: [
      { key: "security", labelKey: "set.nav.security", icon: Shield },
      { key: "sessions", labelKey: "set.nav.sessions", icon: Archive },
    ],
  },
];

/**
 * 设置中心弹窗与独立设置页容器：
 * 严格保持左侧导航（settings-nav）与右侧内容区（settings-content）各自独立滚动。
 */
export function SettingsDialog({
  workspace,
  standalone = false,
}: {
  workspace?: Workspace;
  standalone?: boolean;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const setCurrentWorkspace = useWorkspaceStore((state) => state.setCurrentWorkspace);
  const { open, section, setSection, closeSettings } = useSettingsStore();
  const workspaceId = workspace?.id;
  const active = standalone ? Boolean(workspace) : open && Boolean(workspace);

  const [confirmOpen, setConfirmOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Conversation | null>(null);

  const stats = useQuery({
    queryKey: ["index", workspaceId],
    queryFn: () => api.indexStats(workspaceId!),
    enabled: Boolean(workspaceId) && active,
  });
  const jobs = useQuery({
    queryKey: ["index-jobs", workspaceId],
    queryFn: () => api.indexJobs(workspaceId!),
    enabled: Boolean(workspaceId) && active,
  });
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    enabled: active,
  });
  const skills = useQuery({
    queryKey: ["skills", workspaceId],
    queryFn: () => api.skills(workspaceId!),
    enabled: Boolean(workspaceId) && active && section === "skills",
  });
  const mcpServers = useQuery({
    queryKey: ["mcp", workspaceId],
    queryFn: () => api.mcpServers(workspaceId!),
    enabled: Boolean(workspaceId) && active && section === "mcp",
  });
  const archived = useQuery({
    queryKey: ["conversations-archived", workspaceId],
    queryFn: () => api.conversations(workspaceId!, true),
    enabled: Boolean(workspaceId) && active && section === "sessions",
  });

  const reindex = useMutation({
    mutationFn: () => api.startIndex(workspaceId!),
    onSuccess: () => {
      toast.success(t("set.indexStarted"));
      queryClient.invalidateQueries({ queryKey: ["index-jobs", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["index", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.indexFailed"), { description: error.message }),
  });

  const remove = useMutation({
    mutationFn: () => api.deleteWorkspace(workspaceId!),
    onSuccess: () => {
      toast.success(t("set.removed"));
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      setCurrentWorkspace(null);
      closeSettings();
      window.location.assign("/workspaces");
    },
    onError: (error: Error) => toast.error(t("set.removeFailed"), { description: error.message }),
  });

  const restoreSession = useMutation({
    mutationFn: (id: string) => api.archiveConversation(workspaceId!, id, false),
    onSuccess: () => {
      toast.success(t("set.sessionRestored"));
      queryClient.invalidateQueries({ queryKey: ["conversations-archived", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.sessionFailed"), { description: error.message }),
  });

  const purgeArchived = useMutation({
    mutationFn: () => api.purgeArchived(workspaceId!, 30),
    onSuccess: (data) => {
      toast.success(t("set.purged", { count: data.deleted }));
      queryClient.invalidateQueries({ queryKey: ["conversations-archived", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.sessionFailed"), { description: error.message }),
  });

  const deleteSession = useMutation({
    mutationFn: (id: string) => api.deleteConversation(workspaceId!, id),
    onSuccess: () => {
      toast.success(t("set.sessionDeleted"));
      setDeleteTarget(null);
      queryClient.invalidateQueries({ queryKey: ["conversations-archived", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.sessionFailed"), { description: error.message }),
  });

  if (!workspace) {
    if (standalone) return <PageLoading label={t("common.loading")} />;
    return null;
  }

  const body = (
    <div
      className={cn(
        "flex flex-col gap-0 md:flex-row",
        standalone ? "h-full min-h-0" : "h-[min(82vh,800px)]",
      )}
    >
      {/* 左侧分组导航（独立滚动容器） */}
      <nav
        data-testid="settings-nav"
        className="flex shrink-0 gap-1 overflow-x-auto overscroll-contain border-b border-line bg-ink-900/55 p-2.5 md:h-full md:w-56 md:min-h-0 md:flex-col md:overflow-x-visible md:overflow-y-auto md:border-b-0 md:border-r md:p-3"
      >
        <div className="mb-2 hidden items-center gap-2 rounded-xl border border-line bg-ink-950/50 px-2.5 py-2 md:flex">
          <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg border border-accent/25 bg-accent/10 text-accent">
            <FolderGit2 className="h-3.5 w-3.5" />
          </span>
          <div className="min-w-0 flex-1">
            <div className="truncate text-[12px] font-semibold text-slate-100">
              {workspace.name}
            </div>
            <div className="truncate font-mono text-[10px] text-slate-500">
              {workspace.primary_language || "workspace"}
            </div>
          </div>
        </div>

        <div className="flex gap-1 md:flex-col md:gap-3">
          {NAV_GROUPS.map((group) => (
            <div key={group.groupLabel} className="flex gap-1 md:flex-col md:gap-0.5">
              <div className="hidden px-2.5 pb-1 pt-1 font-mono text-[10px] uppercase tracking-[0.12em] text-slate-500 md:block">
                {group.groupLabel}
              </div>
              {group.items.map((item) => {
                const activeItem = section === item.key;
                return (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => setSection(item.key)}
                    aria-current={activeItem ? "page" : undefined}
                    className={cn(
                      "relative flex shrink-0 cursor-pointer items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[12.5px] transition",
                      activeItem
                        ? "bg-accent/12 font-medium text-accent-soft"
                        : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200",
                    )}
                  >
                    {activeItem ? (
                      <span
                        aria-hidden="true"
                        className="absolute left-0 top-2 bottom-2 hidden w-0.5 rounded-r-full bg-accent md:block"
                      />
                    ) : null}
                    <item.icon className="h-3.5 w-3.5 shrink-0" />
                    <span>{t(item.labelKey)}</span>
                  </button>
                );
              })}
            </div>
          ))}
        </div>

        {!standalone ? (
          <button
            type="button"
            onClick={closeSettings}
            className="mt-auto hidden cursor-pointer rounded-lg px-2.5 py-1.5 text-left text-meta text-slate-500 transition hover:bg-white/[0.04] hover:text-slate-200 md:block"
          >
            {t("common.close")}
          </button>
        ) : null}
      </nav>

      {/* 右侧内容画布（独立滚动容器） */}
      <div
        data-testid="settings-content"
        className="workbench-dot-grid min-h-0 flex-1 overflow-y-auto overscroll-contain p-4 sm:p-6"
      >
        {section === "general" ? (
          <div className="space-y-4">
            <AppSettingsRows />

            <section className="panel border-rose/25 p-5">
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-rose" />
                <span className="mono-label text-rose/85">{t("set.danger")}</span>
              </div>
              <div className="mt-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <p className="max-w-xl text-meta leading-relaxed text-slate-400">{t("set.removeBody")}</p>
                <Button variant="danger" onClick={() => setConfirmOpen(true)}>
                  <Trash2 className="h-3.5 w-3.5" />
                  {t("set.removeWorkspace")}
                </Button>
              </div>
            </section>
          </div>
        ) : section === "ai" ? (
          <AiSettingsPanel workspaceId={workspaceId} />
        ) : section === "memory" ? (
          <MemorySection workspaceId={workspaceId!} />
        ) : section === "skills" ? (
          <SkillsSection workspaceId={workspaceId!} skills={skills.data ?? []} loading={skills.isLoading} />
        ) : section === "mcp" ? (
          <McpSection workspaceId={workspaceId!} servers={mcpServers.data ?? []} loading={mcpServers.isLoading} />
        ) : section === "security" ? (
          <SecuritySection workspaceId={workspaceId!} />
        ) : section === "sessions" ? (
          <SessionsSection
            sessions={archived.data ?? []}
            loading={archived.isLoading}
            onRestore={(id) => restoreSession.mutate(id)}
            onDelete={(session) => setDeleteTarget(session)}
            onPurge={() => {
              if (window.confirm(t("set.purgeConfirm"))) purgeArchived.mutate();
            }}
          />
        ) : section === "knowledge" ? (
          <div className="space-y-4">
            {/* 顶部索引概览与四连紧凑遥测带 */}
            <section className="panel overflow-hidden">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3.5">
                <div className="flex items-center gap-2.5">
                  <span className="flex h-8 w-8 items-center justify-center rounded-lg border border-accent/25 bg-accent/10 text-accent">
                    <Database className="h-4 w-4" />
                  </span>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="mono-label">{t("set.kb")}</span>
                    <span className="rounded border border-line bg-ink-950/60 px-2 py-0.5 font-mono text-[10.5px] text-slate-400">
                      snapshot {stats.data?.index_job_id?.slice(0, 8) ?? "—"}
                    </span>
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <StatusBadge status={workspace.active_index_job_id ? stats.data?.status ?? "ready" : "none"} />
                  <Button size="sm" variant="primary" loading={reindex.isPending} onClick={() => reindex.mutate()}>
                    <RefreshCw className="h-3.5 w-3.5" />
                    {workspace.active_index_job_id ? t("set.rebuild") : t("set.build")}
                  </Button>
                </div>
              </div>

              <div className="grid grid-cols-2 divide-x divide-y divide-line bg-ink-950/35 sm:grid-cols-4 sm:divide-y-0">
                {[
                  { label: t("set.files"), value: stats.data?.files ?? 0, icon: FileCode2 },
                  { label: t("set.symbols"), value: stats.data?.symbols ?? 0, icon: Braces },
                  { label: t("set.chunks"), value: stats.data?.chunks ?? 0, icon: Layers },
                  { label: t("set.relations"), value: stats.data?.relations ?? 0, icon: GitFork },
                ].map((item) => (
                  <div key={item.label} className="px-4 py-3.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="mono-label">{item.label}</span>
                      <item.icon className="h-3.5 w-3.5 text-slate-500" />
                    </div>
                    <div className="mt-1.5 font-mono text-2xl font-semibold tracking-tight tabular-nums text-slate-100">
                      {formatNumber(item.value)}
                    </div>
                  </div>
                ))}
              </div>
            </section>

            {/* 下方非对称 Bento 布局：左栏运行状态与索引流水，右栏安全边界清单 */}
            <div className="grid gap-4 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
              <div className="space-y-4">
                <section className="panel p-4">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Activity className="h-3.5 w-3.5 text-accent" />
                      <span className="mono-label">{t("set.runtime")}</span>
                    </div>
                    <span className="rounded border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                      {health.data?.status === "ok" ? "ONLINE" : health.isLoading ? "SYNC" : "OFFLINE"}
                    </span>
                  </div>
                  <div className="mt-3 grid gap-2.5 sm:grid-cols-2">
                    <HealthTile
                      label={t("set.backend")}
                      value={health.data?.status === "ok" ? "online" : health.isLoading ? "checking…" : "offline"}
                      ok={health.data?.status === "ok"}
                    />
                    <HealthTile
                      label={t("set.database")}
                      value={health.data?.database ?? "unknown"}
                      ok={["ok", "up", "healthy"].includes((health.data?.database ?? "").toLowerCase())}
                    />
                    <HealthTile
                      label={t("set.llmGateway")}
                      value={
                        health.data?.llm_configured
                          ? `${health.data?.llm_model || "configured"}`
                          : t("common.notConfigured")
                      }
                      ok={Boolean(health.data?.llm_configured)}
                      neutral={!health.data?.llm_configured}
                    />
                    <HealthTile
                      label={t("set.embedding")}
                      value={`${health.data?.embedding_model || health.data?.embedding_provider || "unknown"}`}
                      ok
                    />
                  </div>
                </section>

                <section className="panel p-4">
                  <div className="flex items-center justify-between gap-2">
                    <span className="mono-label">{t("set.recentJobs")}</span>
                    {jobs.data?.length ? (
                      <span className="rounded border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                        {jobs.data.length}
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-3 space-y-2">
                    {(jobs.data ?? []).slice(0, 4).map((job) => {
                      const pct =
                        job.file_count > 0
                          ? Math.min(100, Math.round((job.indexed_file_count / job.file_count) * 100))
                          : 0;
                      const isDone = job.status.toLowerCase() === "completed";
                      return (
                        <div
                          key={job.id}
                          className="rounded-xl border border-line/80 bg-ink-950/40 px-3 py-2.5"
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <StatusBadge status={job.status} />
                            <span className="font-mono text-micro text-slate-300">
                              {job.indexed_file_count}/{job.file_count} files · {job.symbol_count} symbols
                            </span>
                            <span className="ml-auto font-mono text-tiny text-slate-500">
                              {timeAgo(job.created_at)}
                            </span>
                          </div>
                          <div className="mt-2 h-1 w-full overflow-hidden rounded-full bg-white/[0.06]">
                            <div
                              className={cn(
                                "h-full rounded-full transition-all",
                                isDone ? "bg-mint" : "bg-accent",
                              )}
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                    {!jobs.data?.length ? (
                      <div className="rounded-xl border border-dashed border-line px-3 py-4 text-center text-meta text-slate-500">
                        {t("set.noJobs")}
                      </div>
                    ) : null}
                  </div>
                </section>
              </div>

              <section className="panel p-4">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-3.5 w-3.5 text-mint" />
                  <span className="mono-label">{t("set.security")}</span>
                  <span className="ml-auto rounded border border-mint/25 bg-mint/10 px-1.5 py-0.5 font-mono text-[10px] tracking-wider text-mint">
                    LOCAL-FIRST
                  </span>
                </div>
                <ol className="mt-3 divide-y divide-line/60">
                  {[t("set.sec1"), t("set.sec2"), t("set.sec3"), t("set.sec4"), t("set.sec5"), t("set.sec6")].map(
                    (item, index) => (
                      <li key={item} className="flex items-start gap-2.5 py-2.5 first:pt-0 last:pb-0">
                        <span className="mt-0.5 shrink-0 font-mono text-[10px] font-semibold text-mint/80">
                          {String(index + 1).padStart(2, "0")}
                        </span>
                        <span className="text-meta leading-relaxed text-slate-300">{item}</span>
                      </li>
                    ),
                  )}
                </ol>
              </section>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );

  const confirmRemove = (
    <Modal
      open={confirmOpen}
      onOpenChange={setConfirmOpen}
      title={t("set.removeConfirmTitle")}
      description={t("set.removeConfirmDesc")}
      footer={
        <>
          <Button variant="ghost" onClick={() => setConfirmOpen(false)}>
            {t("common.cancel")}
          </Button>
          <Button variant="danger" loading={remove.isPending} onClick={() => remove.mutate()}>
            <Trash2 className="h-3.5 w-3.5" />
            {t("set.removeName", { name: workspace.name })}
          </Button>
        </>
      }
    >
      <p className="text-ui leading-relaxed text-slate-400">
        {t("set.removeConfirmBody", { path: workspace.root_path })}
      </p>
    </Modal>
  );

  const confirmDeleteSession = (
    <Modal
      open={Boolean(deleteTarget)}
      onOpenChange={(value) => !value && setDeleteTarget(null)}
      title={t("set.deleteSessionTitle")}
      description={t("set.deleteSessionBody")}
      footer={
        <>
          <Button variant="ghost" onClick={() => setDeleteTarget(null)}>
            {t("common.cancel")}
          </Button>
          <Button
            variant="danger"
            loading={deleteSession.isPending}
            onClick={() => deleteTarget && deleteSession.mutate(deleteTarget.id)}
          >
            <Trash2 className="h-3.5 w-3.5" />
            {t("set.deleteForever")}
          </Button>
        </>
      }
    >
      {deleteTarget ? (
        <p className="text-ui leading-relaxed text-slate-400">{deleteTarget.title}</p>
      ) : null}
    </Modal>
  );

  if (standalone) {
    return (
      <div className="h-full overflow-y-auto">
        <div className="mx-auto flex h-full max-w-[1200px] flex-col">
          <div className="flex items-center justify-between px-4 pb-2 pt-4 sm:px-6">
            <h1 className="text-xl font-semibold tracking-tight text-slate-100">{t("set.title")}</h1>
          </div>
          <div className="min-h-0 flex-1">{body}</div>
        </div>
        {confirmRemove}
        {confirmDeleteSession}
      </div>
    );
  }

  return (
    <>
      <Modal
        open={open && Boolean(workspace)}
        onOpenChange={(value) => !value && closeSettings()}
        title={t("set.title")}
        bodyClassName="p-0 overflow-hidden"
        className="max-w-[1160px]"
      >
        {body}
      </Modal>
      {confirmRemove}
      {confirmDeleteSession}
    </>
  );
}

/** 技能工坊：总览画廊、详情文档查看与全幅新建/编辑工坊三态视图。 */
function SkillsSection({
  workspaceId,
  skills,
  loading,
}: {
  workspaceId: string;
  skills: { name: string; description: string; source: string }[];
  loading: boolean;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [view, setView] = useState<"gallery" | "detail" | "editor">("gallery");
  const [sourceFilter, setSourceFilter] = useState<"all" | "project" | "user">("all");
  const [query, setQuery] = useState("");
  const [detailTab, setDetailTab] = useState<"preview" | "source">("preview");
  const [copiedPath, setCopiedPath] = useState(false);

  const [selected, setSelected] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [body, setBody] = useState("");
  const [tools, setTools] = useState("");
  const [context, setContext] = useState("");
  const [content, setContent] = useState("");
  const [overwrite, setOverwrite] = useState(false);
  const [editing, setEditing] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  const detail = useQuery({
    queryKey: ["skill", workspaceId, selected],
    queryFn: () => api.skill(workspaceId, selected!),
    enabled: Boolean(selected),
  });

  const resetForm = () => {
    setEditing(false);
    setName("");
    setDescription("");
    setBody("");
    setTools("");
    setContext("");
    setContent("");
    setOverwrite(false);
  };

  const create = useMutation({
    mutationFn: () =>
      api.createSkill(workspaceId, {
        name: name.trim(),
        description: description.trim(),
        body,
        allowed_tools: tools
          .split(/[,\s]+/)
          .map((item) => item.trim())
          .filter(Boolean),
        context: context.trim(),
        content,
        overwrite,
      }),
    onSuccess: (data) => {
      toast.success(t("set.skillCreated"));
      resetForm();
      setSelected(data.name);
      setDetailTab("preview");
      setView("detail");
      queryClient.invalidateQueries({ queryKey: ["skills", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.skillFailed"), { description: error.message }),
  });

  const update = useMutation({
    mutationFn: () =>
      api.updateSkill(workspaceId, selected!, {
        name: name.trim() !== selected ? name.trim() : undefined,
        description,
        body,
        allowed_tools: tools
          .split(/[,\s]+/)
          .map((item) => item.trim())
          .filter(Boolean),
        context: context.trim(),
        content,
      }),
    onSuccess: (data) => {
      toast.success(t("set.skillUpdated"));
      resetForm();
      setSelected(data.name);
      setDetailTab("preview");
      setView("detail");
      queryClient.invalidateQueries({ queryKey: ["skills", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["skill", workspaceId, data.name] });
    },
    onError: (error: Error) => toast.error(t("set.skillFailed"), { description: error.message }),
  });

  const remove = useMutation({
    mutationFn: () => api.deleteSkill(workspaceId, selected!),
    onSuccess: () => {
      toast.success(t("set.skillDeleted"));
      setDeleteOpen(false);
      setSelected(null);
      resetForm();
      setView("gallery");
      queryClient.invalidateQueries({ queryKey: ["skills", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.skillFailed"), { description: error.message }),
  });

  const openDetail = (skillName: string) => {
    setSelected(skillName);
    setDetailTab("preview");
    setCopiedPath(false);
    setView("detail");
  };

  const openCreate = () => {
    resetForm();
    setSelected(null);
    setView("editor");
  };

  const startEdit = () => {
    if (!detail.data) return;
    setName(detail.data.name);
    setDescription(cleanSkillDesc(detail.data.description));
    setBody(detail.data.body);
    setTools(detail.data.allowed_tools.join(", "));
    setContext(detail.data.context);
    setContent("");
    setEditing(true);
    setView("editor");
  };

  const onFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    setContent(text);
    if (!name) setName(file.name.replace(/\.md$/i, ""));
    event.target.value = "";
  };

  const copyPath = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedPath(true);
      window.setTimeout(() => setCopiedPath(false), 1600);
    } catch {
      toast.error(t("common.copy"));
    }
  };

  const projectCount = skills.filter((item) => item.source === "project").length;
  const userCount = skills.filter((item) => item.source === "user").length;
  const q = query.trim().toLowerCase();
  const filteredSkills = skills.filter((skill) => {
    if (sourceFilter !== "all" && skill.source !== sourceFilter) return false;
    if (!q) return true;
    const cleaned = cleanSkillDesc(skill.description).toLowerCase();
    return skill.name.toLowerCase().includes(q) || cleaned.includes(q);
  });

  const deleteModal = (
    <Modal
      open={deleteOpen}
      onOpenChange={setDeleteOpen}
      title={t("set.skillDeleteTitle")}
      description={t("set.skillDeleteBody")}
      footer={
        <>
          <Button variant="ghost" onClick={() => setDeleteOpen(false)}>
            {t("common.cancel")}
          </Button>
          <Button variant="danger" loading={remove.isPending} onClick={() => remove.mutate()}>
            <Trash2 className="h-3.5 w-3.5" />
            {t("set.skillDelete")}
          </Button>
        </>
      }
    >
      <p className="font-mono text-ui text-slate-400">/{selected}</p>
    </Modal>
  );

  if (view === "detail" && selected) {
    const detailDesc = cleanSkillDesc(detail.data?.description);
    return (
      <div className="space-y-4">
        <section className="panel flex flex-wrap items-center gap-2.5 px-4 py-3">
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setView("gallery");
              setEditing(false);
            }}
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            返回技能列表
          </Button>
          <span className="hidden h-4 w-px bg-line sm:inline-block" aria-hidden="true" />
          <span className="rounded-md border border-accent/30 bg-accent/10 px-2.5 py-0.5 font-mono text-ui font-medium text-accent-soft">
            /{selected}
          </span>
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <div className="flex items-center rounded-lg border border-line bg-ink-950/60 p-0.5">
              {(["preview", "source"] as const).map((tab) => (
                <button
                  key={tab}
                  type="button"
                  onClick={() => setDetailTab(tab)}
                  className={cn(
                    "cursor-pointer rounded-md px-2.5 py-1 text-micro transition",
                    detailTab === tab
                      ? "bg-accent/15 font-medium text-accent-soft"
                      : "text-slate-400 hover:text-slate-200",
                  )}
                >
                  {tab === "preview" ? "预览" : "源码"}
                </button>
              ))}
            </div>
            {detail.data?.source === "project" ? (
              <>
                <Button size="sm" variant="secondary" onClick={startEdit}>
                  <Pencil className="h-3 w-3" />
                  {t("set.skillEdit")}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  className="hover:text-rose"
                  onClick={() => setDeleteOpen(true)}
                  title={t("set.skillDelete")}
                >
                  <Trash2 className="h-3 w-3" />
                </Button>
              </>
            ) : (
              <span className="rounded-md border border-line bg-white/[0.03] px-2 py-1 text-micro text-slate-400">
                {t("set.skillReadonly")}
              </span>
            )}
          </div>
        </section>

        <section className="panel p-5">
          {detail.isLoading ? (
            <PageLoading label={t("common.loading")} />
          ) : detail.data ? (
            <div className="space-y-4">
              {detailDesc ? (
                <p className="text-[13.5px] leading-relaxed text-slate-200">{detailDesc}</p>
              ) : null}

              <div className="flex flex-wrap items-center gap-1.5">
                <Badge tone="border-accent/25 bg-accent/10 text-accent-soft">{detail.data.source}</Badge>
                {detail.data.allowed_tools.length ? (
                  detail.data.allowed_tools.map((tool) => <Badge key={tool}>{tool}</Badge>)
                ) : (
                  <Badge>{t("set.skillToolsValue")}</Badge>
                )}
                {detail.data.context ? <Badge>{detail.data.context}</Badge> : null}
              </div>

              <div className="flex items-center gap-2 rounded-lg border border-line bg-ink-950/50 px-3 py-1.5 font-mono text-micro text-slate-400">
                <span className="shrink-0 text-slate-500">{t("set.skillPath")}:</span>
                <span className="min-w-0 flex-1 truncate" title={detail.data.path}>
                  {detail.data.path}
                </span>
                <button
                  type="button"
                  onClick={() => copyPath(detail.data.path)}
                  className="inline-flex shrink-0 cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-slate-300 transition hover:bg-white/[0.06] hover:text-slate-100"
                >
                  {copiedPath ? <Check className="h-3 w-3 text-mint" /> : <Copy className="h-3 w-3" />}
                  {copiedPath ? t("common.copied") : t("common.copy")}
                </button>
              </div>

              {detailTab === "preview" ? (
                <div className="max-h-[420px] overflow-y-auto rounded-xl border border-line bg-ink-950/40 p-5">
                  <Markdown
                    content={detail.data.body}
                    className="text-ui leading-[1.75] text-slate-200"
                  />
                </div>
              ) : (
                <pre className="max-h-[420px] overflow-auto whitespace-pre-wrap rounded-xl border border-line bg-terminal p-4 font-mono text-micro leading-relaxed text-slate-300">
                  {detail.data.body}
                </pre>
              )}
            </div>
          ) : null}
        </section>

        {deleteModal}
      </div>
    );
  }

  if (view === "editor") {
    return (
      <div className="space-y-4">
        <section className="panel flex flex-wrap items-center gap-2.5 px-4 py-3">
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              const targetView = editing && selected ? "detail" : "gallery";
              resetForm();
              setView(targetView);
            }}
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            {editing && selected ? "返回详情" : "返回技能列表"}
          </Button>
          <span className="hidden h-4 w-px bg-line sm:inline-block" aria-hidden="true" />
          <span className="mono-label">{editing ? t("set.skillEdit") : t("set.skillNew")}</span>
          <input ref={fileRef} type="file" accept=".md,text/markdown" className="hidden" onChange={onFile} />
          <Button variant="secondary" size="sm" className="ml-auto" onClick={() => fileRef.current?.click()}>
            <Upload className="h-3.5 w-3.5" />
            {t("set.skillUpload")}
          </Button>
        </section>

        <section className="panel p-5 space-y-4">
          <p className="text-micro text-slate-400">{t("set.skillsHint")}</p>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label>{t("set.skillName")}</Label>
              <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={64} />
            </div>
            <div>
              <Label>{t("set.skillDescription")}</Label>
              <Input value={description} onChange={(event) => setDescription(event.target.value)} />
            </div>
            <div>
              <Label>{t("set.skillTools")}</Label>
              <Input value={tools} onChange={(event) => setTools(event.target.value)} placeholder="Read, Grep" />
            </div>
            <div>
              <Label>{t("set.skillContext")}</Label>
              <Input value={context} onChange={(event) => setContext(event.target.value)} placeholder="fork" />
            </div>
          </div>

          <div>
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <Label className="mb-0">{t("set.skillBody")}</Label>
              <span className="font-mono text-[11px] text-slate-400">
                {content ? `已导入 ${content.length} 字符` : `${body.length} 字符`}
              </span>
            </div>
            <Textarea
              value={body}
              onChange={(event) => setBody(event.target.value)}
              rows={11}
              className="font-mono text-micro leading-relaxed"
              placeholder="# 技能指令内容..."
            />
          </div>

          <div className="flex flex-wrap items-center gap-3 border-t border-line pt-4">
            {!editing ? (
              <label className="flex cursor-pointer items-center gap-1.5 text-meta text-slate-400">
                <input
                  type="checkbox"
                  checked={overwrite}
                  onChange={(event) => setOverwrite(event.target.checked)}
                  className="h-3.5 w-3.5 accent-[var(--color-accent)]"
                />
                {t("set.skillOverwrite")}
              </label>
            ) : null}
            <Button
              variant="ghost"
              className="ml-auto"
              onClick={() => {
                const targetView = editing && selected ? "detail" : "gallery";
                resetForm();
                setView(targetView);
              }}
            >
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              loading={create.isPending || update.isPending}
              disabled={!name.trim() || (!body.trim() && !content.trim())}
              onClick={() => (editing ? update.mutate() : create.mutate())}
            >
              {editing ? t("set.skillSave") : t("set.skillCreate")}
            </Button>
          </div>
        </section>

        {deleteModal}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <section className="panel flex flex-wrap items-center gap-2.5 p-3.5">
        <div className="flex items-center gap-2">
          <Wand2 className="h-4 w-4 text-accent" />
          <span className="mono-label">{t("set.nav.skills")}</span>
          <span className="rounded border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
            {skills.length}
          </span>
        </div>

        <div className="flex items-center rounded-lg border border-line bg-ink-950/60 p-0.5">
          {[
            { key: "all" as const, label: `全部 (${skills.length})` },
            { key: "project" as const, label: `项目 (${projectCount})` },
            { key: "user" as const, label: `用户 (${userCount})` },
          ].map((tab) => (
            <button
              key={tab.key}
              type="button"
              onClick={() => setSourceFilter(tab.key)}
              className={cn(
                "cursor-pointer rounded-md px-2.5 py-1 text-micro transition",
                sourceFilter === tab.key
                  ? "bg-accent/15 font-medium text-accent-soft"
                  : "text-slate-400 hover:text-slate-200",
              )}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="relative min-w-[180px] flex-1 sm:ml-auto sm:max-w-[240px]">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
          <input
            type="text"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索技能名称或描述…"
            className="h-8 w-full rounded-lg border border-line bg-ink-950/60 pl-8 pr-7 text-meta text-slate-200 placeholder:text-slate-500 focus:border-accent/50 focus:outline-none"
          />
          {query ? (
            <button
              type="button"
              onClick={() => setQuery("")}
              className="absolute right-2 top-1/2 -translate-y-1/2 cursor-pointer text-slate-500 hover:text-slate-200"
              aria-label="清空搜索"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          ) : null}
        </div>

        <Button size="sm" variant="primary" onClick={openCreate}>
          <Plus className="h-3.5 w-3.5" />
          {t("set.skillNew")}
        </Button>
      </section>

      {loading ? (
        <PageLoading label={t("common.loading")} />
      ) : !skills.length ? (
        <EmptyState
          icon={Wand2}
          title={t("set.skillEmpty")}
          description={t("set.skillsHint")}
          action={
            <Button size="sm" variant="primary" onClick={openCreate}>
              <Plus className="h-3.5 w-3.5" />
              {t("set.skillNew")}
            </Button>
          }
        />
      ) : !filteredSkills.length ? (
        <EmptyState
          icon={Search}
          title="未找到匹配的技能"
          description="尝试更换搜索关键词或切换来源筛选"
          action={
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                setQuery("");
                setSourceFilter("all");
              }}
            >
              重置筛选
            </Button>
          }
        />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {filteredSkills.map((skill) => {
            const desc = cleanSkillDesc(skill.description);
            const isProject = skill.source === "project";
            return (
              <button
                key={skill.name}
                type="button"
                onClick={() => openDetail(skill.name)}
                className="group flex flex-col justify-between rounded-xl border border-line bg-ink-900/60 p-4 text-left transition hover:border-accent/40 hover:bg-ink-900"
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-[13px] font-semibold text-slate-100 group-hover:text-accent-soft">
                      /{skill.name}
                    </span>
                    <span
                      className={cn(
                        "shrink-0 rounded border px-1.5 py-0.5 font-mono text-[10px]",
                        isProject
                          ? "border-accent/30 bg-accent/10 text-accent-soft"
                          : "border-line bg-white/[0.03] text-slate-400",
                      )}
                    >
                      {skill.source}
                    </span>
                  </div>
                  <p
                    className={cn(
                      "mt-2 line-clamp-2 min-h-[2.4em] text-meta leading-relaxed",
                      desc ? "text-slate-300" : "italic text-slate-500",
                    )}
                  >
                    {desc || "点击查看完整技能指令"}
                  </p>
                </div>

                <div className="mt-3 flex items-center justify-between border-t border-line/60 pt-2.5 text-tiny text-slate-500">
                  <span>{isProject ? "项目可编辑" : "只读"}</span>
                  <span className="inline-flex items-center gap-1 font-mono text-slate-400 transition group-hover:text-accent-soft">
                    查看详情
                    <ArrowUpRight className="h-3 w-3 transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
                  </span>
                </div>
              </button>
            );
          })}
        </div>
      )}

      {deleteModal}
    </div>
  );
}

/** MCP 连接器中心：连接器卡片网格 + 新增/编辑表单。 */
function McpSection({
  workspaceId,
  servers,
  loading,
}: {
  workspaceId: string;
  servers: {
    name: string;
    command: string;
    url: string;
    transport: string;
    enabled: boolean;
    require_approval: boolean;
    args: string[];
    env_keys: string[];
    tools: { name: string; description: string }[];
    error: string;
  }[];
  loading: boolean;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [url, setUrl] = useState("");
  const [env, setEnv] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [requireApproval, setRequireApproval] = useState(true);
  const [overwrite, setOverwrite] = useState(false);
  const [editingName, setEditingName] = useState<string | null>(null);

  const parseEnv = (value: string) =>
    Object.fromEntries(
      value
        .split("\n")
        .map((line) => line.split("="))
        .filter((pair) => pair[0]?.trim())
        .map((pair) => [pair[0].trim(), pair.slice(1).join("=").trim()]),
    );

  const editServer = (server: {
    name: string;
    command: string;
    url: string;
    args: string[];
    enabled: boolean;
    require_approval: boolean;
  }) => {
    setEditingName(server.name);
    setName(server.name);
    setCommand(server.command);
    setArgs(server.args.join(" "));
    setUrl(server.url);
    setEnv("");
    setEnabled(server.enabled);
    setRequireApproval(server.require_approval);
  };

  const resetForm = () => {
    setEditingName(null);
    setName("");
    setCommand("");
    setArgs("");
    setUrl("");
    setEnv("");
    setEnabled(true);
    setRequireApproval(true);
    setOverwrite(false);
  };

  const create = useMutation({
    mutationFn: () =>
      api.createMcpServer(workspaceId, {
        name: name.trim(),
        command: command.trim(),
        args: args
          .split(/\s+/)
          .map((item) => item.trim())
          .filter(Boolean),
        url: url.trim(),
        env: Object.fromEntries(
          env
            .split("\n")
            .map((line) => line.split("="))
            .filter((pair) => pair[0]?.trim())
            .map((pair) => [pair[0].trim(), pair.slice(1).join("=").trim()]),
        ),
        enabled,
        require_approval: requireApproval,
        overwrite,
      }),
    onSuccess: () => {
      toast.success(t("set.mcpCreated"));
      setName("");
      setCommand("");
      setArgs("");
      setUrl("");
      setEnv("");
      setOverwrite(false);
      setRequireApproval(true);
      queryClient.invalidateQueries({ queryKey: ["mcp", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.mcpFailed"), { description: error.message }),
  });

  const update = useMutation({
    mutationFn: () =>
      api.updateMcpServer(workspaceId, editingName!, {
        command: command.trim(),
        args: args
          .split(/\s+/)
          .map((item) => item.trim())
          .filter(Boolean),
        url: url.trim(),
        enabled,
        require_approval: requireApproval,
        ...(env.trim() ? { env: parseEnv(env) } : {}),
      }),
    onSuccess: () => {
      toast.success(t("set.mcpUpdated"));
      resetForm();
      queryClient.invalidateQueries({ queryKey: ["mcp", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.mcpFailed"), { description: error.message }),
  });

  const removeServer = useMutation({
    mutationFn: (server: string) => api.deleteMcpServer(workspaceId, server),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["mcp", workspaceId] }),
    onError: (error: Error) => toast.error(t("set.mcpFailed"), { description: error.message }),
  });

  return (
    <div className="space-y-4">
      <section className="panel p-5">
        <div className="flex items-center gap-2">
          <Plug className="h-4 w-4 text-accent" />
          <span className="mono-label">{t("set.nav.mcp")}</span>
          <span className="ml-auto rounded border border-line bg-white/[0.03] px-2 py-0.5 font-mono text-[10px] text-slate-400">
            {servers.length}
          </span>
        </div>
        <p className="mt-1 text-micro text-slate-400">{t("set.mcpHint")}</p>
        {loading ? (
          <PageLoading label={t("common.loading")} />
        ) : servers.length ? (
          <div className="mt-4 grid gap-3 md:grid-cols-2">
            {servers.map((server) => (
              <div
                key={server.name}
                className="flex flex-col rounded-xl border border-line bg-ink-950/45 p-4 transition hover:border-line-strong"
              >
                <div className="flex items-center gap-2">
                  <span
                    className={cn(
                      "h-2 w-2 shrink-0 rounded-full",
                      server.error ? "bg-rose" : server.enabled ? "bg-mint" : "bg-slate-600",
                    )}
                  />
                  <span className="truncate font-mono text-ui font-semibold text-slate-100">
                    {server.name}
                  </span>
                  <Badge>{server.transport}</Badge>
                  <div className="ml-auto flex items-center gap-0.5">
                    <Button
                      size="icon"
                      variant="ghost"
                      title={t("set.mcpEdit")}
                      onClick={() => editServer(server)}
                    >
                      <Pencil className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      size="icon"
                      variant="ghost"
                      className="hover:text-rose"
                      title={t("set.mcpDelete")}
                      onClick={() => removeServer.mutate(server.name)}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>

                <div className="mt-2.5 truncate rounded-lg border border-line bg-terminal px-2.5 py-1.5 font-mono text-micro text-slate-300">
                  {server.url || [server.command, ...server.args].join(" ")}
                </div>

                <div className="mt-2.5 flex flex-wrap gap-1.5">
                  {server.enabled ? (
                    <Badge tone="border-mint/30 bg-mint/10 text-mint">{t("set.mcpEnable")}</Badge>
                  ) : null}
                  {server.require_approval ? (
                    <Badge tone="border-amber/30 bg-amber/10 text-amber">{t("set.mcpRequireApproval")}</Badge>
                  ) : null}
                </div>

                {server.env_keys.length ? (
                  <div className="mt-2 font-mono text-tiny text-slate-500">
                    {t("set.mcpEnvKeys")}: {server.env_keys.join(", ")}
                  </div>
                ) : null}

                <div className="mt-2.5 flex flex-wrap gap-1 border-t border-line/60 pt-2.5">
                  {server.tools.length ? (
                    server.tools.slice(0, 8).map((tool) => <Badge key={tool.name}>{tool.name}</Badge>)
                  ) : (
                    <span className="text-tiny text-slate-500">{t("set.mcpNoTools")}</span>
                  )}
                </div>
                {server.error ? (
                  <p className="mt-2 rounded-md border border-rose/25 bg-rose/10 px-2 py-1 text-tiny text-rose">
                    {server.error}
                  </p>
                ) : null}
              </div>
            ))}
          </div>
        ) : (
          <div className="mt-4">
            <EmptyState icon={Plug} title={t("set.mcpEmpty")} />
          </div>
        )}
      </section>

      <section className="panel p-5">
        <div className="mono-label">{editingName ? t("set.mcpEdit") : t("set.mcpAdd")}</div>
        <div className="mt-3.5 grid gap-3 sm:grid-cols-2">
          <div>
            <Label>{t("set.mcpName")}</Label>
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              maxLength={64}
              disabled={Boolean(editingName)}
            />
          </div>
          <div>
            <Label>{t("set.mcpCommand")}</Label>
            <Input value={command} onChange={(event) => setCommand(event.target.value)} placeholder="npx" />
          </div>
          <div>
            <Label>{t("set.mcpArgs")}</Label>
            <Input value={args} onChange={(event) => setArgs(event.target.value)} placeholder="-y @scope/server" />
          </div>
          <div>
            <Label>{t("set.mcpUrl")}</Label>
            <Input value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://..." />
          </div>
        </div>
        <div className="mt-3">
          <Label>{t("set.mcpEnv")}</Label>
          <Textarea
            value={env}
            onChange={(event) => setEnv(event.target.value)}
            rows={3}
            placeholder={editingName ? t("set.mcpEnvKeep") : undefined}
          />
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-line pt-3.5">
          <label className="flex cursor-pointer items-center gap-1.5 text-meta text-slate-400">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => setEnabled(event.target.checked)}
              className="h-3.5 w-3.5 accent-[var(--color-accent)]"
            />
            {t("set.mcpEnable")}
          </label>
          <label className="flex cursor-pointer items-center gap-1.5 text-meta text-slate-400">
            <input
              type="checkbox"
              checked={requireApproval}
              onChange={(event) => setRequireApproval(event.target.checked)}
              className="h-3.5 w-3.5 accent-[var(--color-accent)]"
            />
            {t("set.mcpRequireApproval")}
          </label>
          {!editingName ? (
            <label className="flex cursor-pointer items-center gap-1.5 text-meta text-slate-400">
              <input
                type="checkbox"
                checked={overwrite}
                onChange={(event) => setOverwrite(event.target.checked)}
                className="h-3.5 w-3.5 accent-[var(--color-accent)]"
              />
              {t("set.skillOverwrite")}
            </label>
          ) : null}
          {editingName ? (
            <Button variant="ghost" className="ml-auto" onClick={resetForm}>
              {t("common.cancel")}
            </Button>
          ) : null}
          <Button
            variant="primary"
            className={editingName ? "" : "ml-auto"}
            loading={create.isPending || update.isPending}
            disabled={!name.trim() || (!command.trim() && !url.trim())}
            onClick={() => (editingName ? update.mutate() : create.mutate())}
          >
            {editingName ? t("set.mcpSave") : t("set.mcpAdd")}
          </Button>
        </div>
      </section>
    </div>
  );
}

/** 归档会话库：清晰展示已归档对话，支持恢复与彻底删除。 */
function SessionsSection({
  sessions,
  loading,
  onRestore,
  onDelete,
  onPurge,
}: {
  sessions: Conversation[];
  loading: boolean;
  onRestore: (id: string) => void;
  onDelete: (session: Conversation) => void;
  onPurge: () => void;
}) {
  const { t } = useI18n();

  return (
    <section className="panel p-5">
      <div className="flex items-center gap-2">
        <Archive className="h-4 w-4 text-accent" />
        <div className="mono-label">{t("set.nav.sessions")}</div>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={onPurge}>
          {t("set.purgeArchived")}
        </Button>
      </div>
      <p className="mt-1 text-micro text-slate-400">{t("set.sessionsHint")}</p>
      {loading ? (
        <PageLoading label={t("common.loading")} />
      ) : sessions.length ? (
        <div className="mt-4 space-y-2">
          {sessions.map((session) => (
            <div
              key={session.id}
              className="flex items-center gap-3 rounded-xl border border-line bg-ink-950/45 px-3.5 py-2.5 transition hover:border-line-strong"
            >
              <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-line bg-white/[0.03] text-slate-400">
                <MessageSquare className="h-3.5 w-3.5" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="truncate text-[13px] font-medium text-slate-200">{session.title}</div>
                <div className="font-mono text-tiny text-slate-500">
                  {formatDateTime(session.archived_at ?? session.updated_at)}
                </div>
              </div>
              <Button size="sm" variant="secondary" onClick={() => onRestore(session.id)}>
                {t("set.restore")}
              </Button>
              <Button size="sm" variant="danger" onClick={() => onDelete(session)}>
                <Trash2 className="h-3 w-3" />
                {t("set.deleteForever")}
              </Button>
            </div>
          ))}
        </div>
      ) : (
        <div className="mt-4">
          <EmptyState icon={Archive} title={t("set.sessionsEmpty")} />
        </div>
      )}
    </section>
  );
}

/** 清理 YAML 多行折叠标识（如 `>`、`|-` 等），避免前端展示裸占位符。 */
function cleanSkillDesc(raw?: string | null): string {
  const text = (raw ?? "").trim();
  if (!text || /^[>|][+-]?$/.test(text)) return "";
  return text;
}

/** 运行时健康状态紧凑磁贴。 */
function HealthTile({
  label,
  value,
  ok,
  neutral,
}: {
  label: string;
  value: string;
  ok: boolean;
  neutral?: boolean;
}) {
  return (
    <div className="rounded-xl border border-line bg-ink-950/45 px-3 py-2.5">
      <div className="flex items-center gap-2">
        <span
          className={cn(
            "h-2 w-2 shrink-0 rounded-full",
            neutral ? "bg-slate-500" : ok ? "bg-mint" : "bg-rose",
          )}
        />
        <span className="truncate text-micro text-slate-400">{label}</span>
      </div>
      <div
        className="mt-1.5 truncate font-mono text-meta font-medium uppercase tracking-wide text-slate-100"
        title={value}
      >
        {value}
      </div>
    </div>
  );
}
