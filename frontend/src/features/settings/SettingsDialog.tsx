import { useEffect, useRef, useState, type ChangeEvent, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  Boxes,
  Check,
  FolderGit2,
  GitBranch,
  HardDrive,
  Languages,
  Monitor,
  Moon,
  Pencil,
  RefreshCw,
  Save,
  ShieldCheck,
  Sun,
  Trash2,
  Upload,
} from "lucide-react";
import { toast } from "sonner";

import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input, Label, Textarea } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n, LOCALE_OPTIONS } from "@/i18n";
import { api } from "@/lib/api";
import { getApiToken, setApiToken } from "@/lib/auth";
import type { Conversation, Workspace } from "@/lib/types";
import { cn, formatDateTime, formatNumber, languageLabel, timeAgo } from "@/lib/utils";
import { THEME_MODES, useThemeStore } from "@/store/theme";
import {
  CODE_FONT_MAX,
  CODE_FONT_MIN,
  TYPE_SCALES,
  presetCodeFont,
  useTypeScaleStore,
} from "@/store/typeScale";
import { useWorkspaceStore } from "@/store/workspace";
import { SEND_BEHAVIORS, useSendBehavior } from "@/store/sendBehavior";
import { useSettingsStore, type SettingsSection } from "@/store/settings";
import { AiSettingsPanel } from "./AiSettingsPanel";
import { MemorySection } from "./MemorySection";

const THEME_ICONS = { system: Monitor, light: Sun, dark: Moon } as const;
const LOCALE_ICONS = { zh: Languages, en: Languages } as const;

const NAV: { key: SettingsSection; labelKey: string }[] = [
  { key: "general", labelKey: "set.nav.general" },
  { key: "appearance", labelKey: "set.nav.appearance" },
  { key: "chat", labelKey: "set.nav.chat" },
  { key: "ai", labelKey: "set.nav.ai" },
  { key: "memory", labelKey: "set.nav.memory" },
  { key: "skills", labelKey: "set.nav.skills" },
  { key: "mcp", labelKey: "set.nav.mcp" },
  { key: "sessions", labelKey: "set.nav.sessions" },
  { key: "knowledge", labelKey: "set.nav.knowledge" },
  { key: "about", labelKey: "set.nav.about" },
];

export function SettingsDialog({
  workspace,
  standalone = false,
}: {
  workspace?: Workspace;
  standalone?: boolean;
}) {
  const { t, locale, setLocale } = useI18n();
  const queryClient = useQueryClient();
  const themeMode = useThemeStore((state) => state.mode);
  const setThemeMode = useThemeStore((state) => state.setMode);
  const typeScale = useTypeScaleStore((state) => state.scale);
  const setTypeScale = useTypeScaleStore((state) => state.setScale);
  const codeFontSize = useTypeScaleStore((state) => state.codeFontSize);
  const setCodeFontSize = useTypeScaleStore((state) => state.setCodeFontSize);
  const sendBehavior = useSendBehavior((state) => state.behavior);
  const setSendBehavior = useSendBehavior((state) => state.setBehavior);
  const followCodeFont = codeFontSize === null;
  const effectiveCodeFont = codeFontSize ?? presetCodeFont(typeScale);
  const setCurrentWorkspace = useWorkspaceStore((state) => state.setCurrentWorkspace);
  const { open, section, setSection, closeSettings } = useSettingsStore();
  const workspaceId = workspace?.id;
  const active = standalone ? Boolean(workspace) : open && Boolean(workspace);

  const [name, setName] = useState(workspace?.name ?? "");
  const [tokenValue, setTokenValue] = useState(getApiToken());
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Conversation | null>(null);

  useEffect(() => {
    if (workspace) setName(workspace.name);
  }, [workspace]);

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

  const rename = useMutation({
    mutationFn: () => api.renameWorkspace(workspaceId!, name.trim()),
    onSuccess: () => {
      toast.success(t("set.nameSaved"));
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
    },
    onError: (error: Error) => toast.error(t("set.nameFailed"), { description: error.message }),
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
    <div className="flex min-h-[520px] flex-col gap-0 md:flex-row">
      <nav className="flex shrink-0 gap-1 overflow-x-auto border-b border-line p-2 md:w-48 md:flex-col md:overflow-visible md:border-b-0 md:border-r">
        {NAV.map((item) => (
          <button
            key={item.key}
            type="button"
            onClick={() => setSection(item.key)}
            aria-current={section === item.key ? "page" : undefined}
            className={cn(
              "shrink-0 rounded-lg px-2.5 py-1.5 text-left text-meta transition",
              section === item.key
                ? "bg-accent/10 text-accent-soft"
                : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200",
            )}
          >
            {t(item.labelKey)}
          </button>
        ))}
        {!standalone ? (
          <button
            type="button"
            onClick={closeSettings}
            className="mt-auto hidden rounded-lg px-2.5 py-1.5 text-left text-meta text-slate-600 hover:text-slate-300 md:block"
          >
            {t("common.close")}
          </button>
        ) : null}
      </nav>

      <div className="min-h-0 flex-1 overflow-y-auto p-4 sm:p-5">
        {section === "general" ? (
          <div className="space-y-4">
            <section className="panel p-4">
              <div className="mono-label">{t("set.general")}</div>
              <div className="mt-3">
                <Label hint="1–120">{t("set.displayName")}</Label>
                <div className="flex gap-2">
                  <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={120} />
                  <Button
                    variant="secondary"
                    loading={rename.isPending}
                    disabled={!name.trim() || name.trim() === workspace.name}
                    onClick={() => rename.mutate()}
                  >
                    <Save className="h-3.5 w-3.5" />
                    {t("common.save")}
                  </Button>
                </div>
              </div>
              <div className="mt-4 space-y-2.5 border-t border-line pt-4">
                <DetailRow icon={HardDrive} label={t("set.rootPath")}>
                  <span className="break-all font-mono text-micro">{workspace.root_path}</span>
                </DetailRow>
                <DetailRow
                  icon={workspace.source_type === "git" ? FolderGit2 : HardDrive}
                  label={t("set.source")}
                >
                  <span className="font-mono text-micro uppercase">{workspace.source_type}</span>
                </DetailRow>
                {workspace.git_url ? (
                  <DetailRow icon={GitBranch} label={t("set.repository")}>
                    <a
                      href={workspace.git_url}
                      target="_blank"
                      rel="noreferrer"
                      className="break-all font-mono text-micro text-accent/80 hover:text-accent"
                    >
                      {workspace.git_url}
                    </a>
                  </DetailRow>
                ) : null}
                <DetailRow icon={Boxes} label={t("set.languages")}>
                  <div className="flex flex-wrap gap-1">
                    {workspace.languages.length ? (
                      workspace.languages.map((language) => (
                        <Badge key={language}>{languageLabel(language)}</Badge>
                      ))
                    ) : (
                      <span className="text-meta text-slate-600">{t("set.noLanguages")}</span>
                    )}
                  </div>
                </DetailRow>
                <DetailRow icon={Activity} label={t("set.registered")}>
                  <span className="font-mono text-micro">{formatDateTime(workspace.created_at)}</span>
                </DetailRow>
              </div>
            </section>

            <section className="panel p-4">
              <div className="mono-label">{t("set.apiToken")}</div>
              <p className="mt-1 text-micro leading-relaxed text-slate-600">
                {t("set.apiTokenHint")}
              </p>
              <div className="mt-2 flex gap-2">
                <Input
                  type="password"
                  value={tokenValue}
                  onChange={(event) => setTokenValue(event.target.value)}
                  placeholder="API_TOKEN"
                />
                <Button
                  variant="secondary"
                  onClick={() => {
                    setApiToken(tokenValue);
                    toast.success(t("set.apiTokenSaved"));
                  }}
                >
                  {t("common.save")}
                </Button>
                <Button
                  variant="ghost"
                  onClick={() => {
                    setTokenValue("");
                    setApiToken("");
                    toast.success(t("set.apiTokenCleared"));
                  }}
                >
                  {t("set.apiTokenClear")}
                </Button>
              </div>
            </section>

            <section className="panel border-rose/20 p-4">
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-rose" />
                <span className="mono-label text-rose/80">{t("set.danger")}</span>
              </div>
              <div className="mt-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <p className="max-w-xl text-meta leading-relaxed text-slate-500">{t("set.removeBody")}</p>
                <Button variant="danger" onClick={() => setConfirmOpen(true)}>
                  <Trash2 className="h-3.5 w-3.5" />
                  {t("set.removeWorkspace")}
                </Button>
              </div>
            </section>
          </div>
        ) : section === "appearance" ? (
          <div className="space-y-4">
            <section className="panel p-4">
              <div className="mono-label">{t("set.appearance")}</div>
              <p className="mt-1 text-xs text-slate-500">{t("set.appearanceHint")}</p>
              <div className="mt-3 grid gap-2 sm:grid-cols-3">
                {THEME_MODES.map((option) => {
                  const Icon = THEME_ICONS[option.value];
                  const isActive = themeMode === option.value;
                  return (
                    <button
                      key={option.value}
                      type="button"
                      onClick={() => setThemeMode(option.value)}
                      aria-pressed={isActive}
                      className={cn(
                        "flex items-center gap-2.5 rounded-xl border px-3 py-3 text-left transition",
                        isActive
                          ? "border-accent/40 bg-accent/[0.08] text-accent-soft"
                          : "border-line bg-white/[0.02] text-slate-400 hover:border-line-strong hover:text-slate-200",
                      )}
                    >
                      <Icon className="h-4 w-4 shrink-0" />
                      <span className="min-w-0 flex-1">
                        <span className="block text-ui font-medium">{t(option.labelKey)}</span>
                        <span className="block font-mono text-tiny uppercase tracking-[0.08em] opacity-70">
                          {t(option.hintKey)}
                        </span>
                      </span>
                      {isActive ? <Check className="h-3.5 w-3.5 shrink-0" /> : null}
                    </button>
                  );
                })}
              </div>
              <div className="mt-5 border-t border-line pt-4">
                <div className="mono-label">{t("set.language")}</div>
                <p className="mt-1 text-xs text-slate-500">{t("set.languageHint")}</p>
                <div className="mt-3 grid gap-2 sm:grid-cols-2">
                  {LOCALE_OPTIONS.map((option) => {
                    const Icon = LOCALE_ICONS[option.value];
                    const isActive = locale === option.value;
                    return (
                      <button
                        key={option.value}
                        type="button"
                        onClick={() => setLocale(option.value)}
                        aria-pressed={isActive}
                        className={cn(
                          "flex items-center gap-2.5 rounded-xl border px-3 py-3 text-left transition",
                          isActive
                            ? "border-accent/40 bg-accent/[0.08] text-accent-soft"
                            : "border-line bg-white/[0.02] text-slate-400 hover:border-line-strong hover:text-slate-200",
                        )}
                      >
                        <Icon className="h-4 w-4 shrink-0" />
                        <span className="text-ui font-medium">{t(option.labelKey)}</span>
                        {isActive ? <Check className="ml-auto h-3.5 w-3.5" /> : null}
                      </button>
                    );
                  })}
                </div>
              </div>
              <div className="mt-5 border-t border-line pt-4">
                <div className="mono-label">{t("set.typeScale")}</div>
                <p className="mt-1 text-xs text-slate-500">{t("set.typeScaleHint")}</p>
                <div className="mt-3 grid gap-2 sm:grid-cols-3">
                  {TYPE_SCALES.map((option) => {
                    const isActive = typeScale === option.value;
                    return (
                      <button
                        key={option.value}
                        type="button"
                        onClick={() => setTypeScale(option.value)}
                        aria-pressed={isActive}
                        className={cn(
                          "rounded-xl border px-3 py-3 text-left transition",
                          isActive
                            ? "border-accent/40 bg-accent/[0.08] text-accent-soft"
                            : "border-line bg-white/[0.02] text-slate-400 hover:border-line-strong hover:text-slate-200",
                        )}
                      >
                        <span className="block text-ui font-medium">
                          {t(option.labelKey)}
                        </span>
                        <span className="mt-0.5 block font-mono text-tiny uppercase tracking-[0.08em] opacity-70">
                          {t(option.hintKey)}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
              <div className="mt-5 border-t border-line pt-4">
                <div className="mono-label">{t("set.codeFont")}</div>
                <p className="mt-1 text-xs text-slate-500">{t("set.codeFontHint")}</p>
                <div className="mt-3 flex flex-wrap items-center gap-3">
                  <input
                    type="range"
                    min={CODE_FONT_MIN}
                    max={CODE_FONT_MAX}
                    step={0.5}
                    value={effectiveCodeFont}
                    onChange={(event) =>
                      setCodeFontSize(Number(event.target.value))
                    }
                    disabled={followCodeFont}
                    aria-label={t("set.codeFont")}
                    className="h-1.5 w-44 accent-[var(--color-accent)] disabled:opacity-40"
                  />
                  <span className="w-12 font-mono text-tiny text-slate-400">
                    {effectiveCodeFont}px
                  </span>
                  <label className="flex items-center gap-1.5 text-meta text-slate-500">
                    <input
                      type="checkbox"
                      checked={followCodeFont}
                      onChange={(event) =>
                        setCodeFontSize(
                          event.target.checked ? null : effectiveCodeFont,
                        )
                      }
                      className="h-3 w-3 accent-[var(--color-accent)]"
                    />
                    {t("set.codeFontFollow")}
                  </label>
                </div>
                <div
                  data-testid="code-font-preview"
                  className="mt-2 rounded-lg border border-line bg-ink-950/40 px-3 py-2 font-mono text-slate-300"
                  style={{
                    fontSize: `${effectiveCodeFont}px`,
                    lineHeight: 1.68,
                  }}
                >
                  <span className="text-accent-soft">const</span> answer ={" "}
                  <span className="text-amber">42</span>;
                </div>
              </div>
            </section>
          </div>
        ) : section === "chat" ? (
          <div className="space-y-4">
            <section className="panel p-4">
              <div className="mono-label">{t("set.chat")}</div>
              <p className="mt-1 text-xs text-slate-500">{t("set.chatHint")}</p>
              <div className="mt-3 grid gap-2 sm:grid-cols-2">
                {SEND_BEHAVIORS.map((option) => {
                  const isActive = sendBehavior === option.value;
                  return (
                    <button
                      key={option.value}
                      type="button"
                      onClick={() => setSendBehavior(option.value)}
                      aria-pressed={isActive}
                      className={cn(
                        "rounded-xl border px-3 py-3 text-left transition",
                        isActive
                          ? "border-accent/40 bg-accent/[0.08] text-accent-soft"
                          : "border-line bg-white/[0.02] text-slate-400 hover:border-line-strong hover:text-slate-200",
                      )}
                    >
                      <span className="flex items-center gap-2">
                        <span className="text-ui font-medium">{t(option.labelKey)}</span>
                        {isActive ? <Check className="ml-auto h-3.5 w-3.5" /> : null}
                      </span>
                      <span className="mt-0.5 block text-meta text-slate-500">
                        {t(option.hintKey)}
                      </span>
                    </button>
                  );
                })}
              </div>
              <p className="mt-4 border-t border-line pt-3 text-meta text-slate-500">
                {t("set.sendShortcutHint")}
              </p>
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
            <section className="panel p-4">
              <div className="flex items-center justify-between">
                <span className="mono-label">{t("set.kb")}</span>
                <StatusBadge status={workspace.active_index_job_id ? stats.data?.status ?? "ready" : "none"} />
              </div>
              <div className="mt-3 grid grid-cols-2 gap-2.5">
                {[
                  { label: t("set.files"), value: stats.data?.files ?? 0 },
                  { label: t("set.symbols"), value: stats.data?.symbols ?? 0 },
                  { label: t("set.chunks"), value: stats.data?.chunks ?? 0 },
                  { label: t("set.relations"), value: stats.data?.relations ?? 0 },
                ].map((item) => (
                  <div key={item.label} className="rounded-lg border border-line bg-white/[0.02] p-3">
                    <div className="mono-label">{item.label}</div>
                    <div className="mt-1 font-mono text-lg text-slate-100">{formatNumber(item.value)}</div>
                  </div>
                ))}
              </div>
              <div className="mt-4 flex items-center gap-2">
                <Button size="sm" variant="secondary" loading={reindex.isPending} onClick={() => reindex.mutate()}>
                  <RefreshCw className="h-3.5 w-3.5" />
                  {workspace.active_index_job_id ? t("set.rebuild") : t("set.build")}
                </Button>
                <span className="font-mono text-tiny text-slate-600">
                  snapshot {stats.data?.index_job_id?.slice(0, 8) ?? "—"}
                </span>
              </div>
              <div className="mt-4 border-t border-line pt-3">
                <div className="mono-label mb-1.5">{t("set.recentJobs")}</div>
                <div className="space-y-1">
                  {(jobs.data ?? []).slice(0, 4).map((job) => (
                    <div key={job.id} className="flex items-center gap-2 py-0.5">
                      <StatusBadge status={job.status} />
                      <span className="font-mono text-micro text-slate-500">
                        {job.indexed_file_count}/{job.file_count} · {job.symbol_count} symbols
                      </span>
                      <span className="ml-auto font-mono text-tiny text-slate-700">
                        {timeAgo(job.created_at)}
                      </span>
                    </div>
                  ))}
                  {!jobs.data?.length ? (
                    <span className="text-meta text-slate-600">{t("set.noJobs")}</span>
                  ) : null}
                </div>
              </div>
            </section>

            <div className="grid gap-4 lg:grid-cols-2">
              <section className="panel p-4">
                <div className="mono-label">{t("set.runtime")}</div>
                <div className="mt-3 space-y-2">
                  <HealthRow
                    label={t("set.backend")}
                    value={health.data?.status === "ok" ? "online" : health.isLoading ? "checking…" : "offline"}
                    ok={health.data?.status === "ok"}
                  />
                  <HealthRow
                    label={t("set.database")}
                    value={health.data?.database ?? "unknown"}
                    ok={health.data?.database === "ok"}
                  />
                  <HealthRow
                    label={t("set.llmGateway")}
                    value={
                      health.data?.llm_configured
                        ? `${health.data?.llm_model || "configured"}`
                        : t("common.notConfigured")
                    }
                    ok={Boolean(health.data?.llm_configured)}
                    neutral={!health.data?.llm_configured}
                  />
                  <HealthRow
                    label={t("set.embedding")}
                    value={`${health.data?.embedding_model || health.data?.embedding_provider || "unknown"}`}
                    ok
                  />
                </div>
              </section>
              <section className="panel p-4">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-mint" />
                  <span className="mono-label">{t("set.security")}</span>
                </div>
                <ul className="mt-3 space-y-2">
                  {[t("set.sec1"), t("set.sec2"), t("set.sec3"), t("set.sec4"), t("set.sec5"), t("set.sec6")].map(
                    (item) => (
                      <li key={item} className="flex gap-2 text-meta leading-relaxed text-slate-400">
                        <Check className="mt-0.5 h-3 w-3 shrink-0 text-mint/70" />
                        {item}
                      </li>
                    ),
                  )}
                </ul>
              </section>
            </div>
          </div>
        ) : (
          <section className="panel p-4">
            <div className="mono-label">{t("set.nav.about")}</div>
            <div className="mt-3 space-y-2">
              <HealthRow
                label={t("set.buildVersion")}
                value={`v${health.data?.version ?? "0.1.0"} · ${health.data?.env ?? "dev"}`}
                ok
              />
              <HealthRow label={t("set.backend")} value={health.data?.status ?? "unknown"} ok={health.data?.status === "ok"} />
              <HealthRow label={t("set.llmGateway")} value={health.data?.llm_model ?? "—"} ok={Boolean(health.data?.llm_configured)} />
              <HealthRow label={t("set.embedding")} value={health.data?.embedding_model ?? "—"} ok />
            </div>
          </section>
        )}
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
        <div className="mx-auto flex h-full max-w-[1120px] flex-col">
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
        bodyClassName="p-0"
        className="max-w-5xl"
      >
        {body}
      </Modal>
      {confirmRemove}
      {confirmDeleteSession}
    </>
  );
}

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
    onSuccess: () => {
      toast.success(t("set.skillCreated"));
      setName("");
      setDescription("");
      setBody("");
      setTools("");
      setContext("");
      setContent("");
      setOverwrite(false);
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
      setEditing(false);
      setSelected(data.name);
      setContent("");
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
      setEditing(false);
      queryClient.invalidateQueries({ queryKey: ["skills", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.skillFailed"), { description: error.message }),
  });

  const startEdit = () => {
    if (!detail.data) return;
    setName(detail.data.name);
    setDescription(detail.data.description);
    setBody(detail.data.body);
    setTools(detail.data.allowed_tools.join(", "));
    setContext(detail.data.context);
    setContent("");
    setEditing(true);
  };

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

  const onFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    setContent(text);
    if (!name) setName(file.name.replace(/\.md$/i, ""));
    event.target.value = "";
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[240px_1fr]">
      <section className="panel p-3">
        <div className="mono-label px-1 pb-2">{t("set.nav.skills")}</div>
        {loading ? (
          <PageLoading label={t("common.loading")} />
        ) : skills.length ? (
          <div className="space-y-0.5">
            {skills.map((skill) => (
              <button
                key={skill.name}
                type="button"
                onClick={() => setSelected(skill.name)}
                className={cn(
                  "flex w-full flex-col gap-0.5 rounded-md px-2 py-1.5 text-left transition hover:bg-white/[0.04]",
                  selected === skill.name && "bg-white/[0.06]",
                )}
              >
                <span className="font-mono text-meta text-slate-200">/{skill.name}</span>
                <span className="truncate text-micro text-slate-500">
                  {skill.description || "—"}
                </span>
              </button>
            ))}
          </div>
        ) : (
          <p className="px-1 py-2 text-meta text-slate-600">{t("set.skillEmpty")}</p>
        )}
      </section>

      <div className="space-y-4">
        {selected ? (
          <section className="panel p-4">
            <div className="flex items-center gap-2">
              <span className="mono-label">{t("set.skillDetail")}</span>
              <span className="font-mono text-ui text-slate-200">/{selected}</span>
              {detail.data?.source === "project" ? (
                <div className="ml-auto flex items-center gap-1">
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={startEdit}
                    disabled={editing}
                  >
                    <Pencil className="h-3 w-3" />
                    {t("set.skillEdit")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setDeleteOpen(true)}
                    title={t("set.skillDelete")}
                  >
                    <Trash2 className="h-3 w-3" />
                  </Button>
                </div>
              ) : (
                <span className="ml-auto text-micro text-slate-600">{t("set.skillReadonly")}</span>
              )}
              <button
                type="button"
                onClick={() => {
                  setSelected(null);
                  setEditing(false);
                }}
                className="text-micro text-slate-600 hover:text-slate-300"
              >
                {t("common.close")}
              </button>
            </div>
            {detail.isLoading ? (
              <PageLoading label={t("common.loading")} />
            ) : detail.data ? (
              <div className="mt-2 space-y-2">
                <p className="text-meta text-slate-400">{detail.data.description || "—"}</p>
                <div className="flex flex-wrap gap-1">
                  <Badge>{detail.data.source}</Badge>
                  {detail.data.allowed_tools.length ? (
                    detail.data.allowed_tools.map((tool) => <Badge key={tool}>{tool}</Badge>)
                  ) : (
                    <Badge>{t("set.skillToolsValue")}</Badge>
                  )}
                  {detail.data.context ? <Badge>{detail.data.context}</Badge> : null}
                </div>
                <div className="text-micro text-slate-600">
                  {t("set.skillPath")}: <span className="font-mono">{detail.data.path}</span>
                </div>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-ink-950/60 p-3 font-mono text-micro leading-relaxed text-slate-300">
                  {detail.data.body}
                </pre>
              </div>
            ) : null}
          </section>
        ) : null}

        <section className="panel p-4">
          <div className="mono-label">{editing ? t("set.skillEdit") : t("set.skillNew")}</div>
          <p className="mt-1 text-micro text-slate-600">{t("set.skillsHint")}</p>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <div>
              <Label>{t("set.skillName")}</Label>
              <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={64} />
            </div>
            <div>
              <Label>{t("set.skillDescription")}</Label>
              <Input value={description} onChange={(event) => setDescription(event.target.value)} />
            </div>
          </div>
          <div className="mt-3">
            <Label>{t("set.skillBody")}</Label>
            <Textarea value={body} onChange={(event) => setBody(event.target.value)} rows={5} />
          </div>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <div>
              <Label>{t("set.skillTools")}</Label>
              <Input value={tools} onChange={(event) => setTools(event.target.value)} placeholder="Read, Grep" />
            </div>
            <div>
              <Label>{t("set.skillContext")}</Label>
              <Input value={context} onChange={(event) => setContext(event.target.value)} placeholder="fork" />
            </div>
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <input ref={fileRef} type="file" accept=".md,text/markdown" className="hidden" onChange={onFile} />
            <Button variant="ghost" size="sm" onClick={() => fileRef.current?.click()}>
              <Upload className="h-3.5 w-3.5" />
              {t("set.skillUpload")}
            </Button>
            {content ? (
              <span className="font-mono text-micro text-slate-500">{content.length} chars</span>
            ) : null}
            {!editing ? (
              <label className="flex items-center gap-1.5 text-meta text-slate-500">
                <input
                  type="checkbox"
                  checked={overwrite}
                  onChange={(event) => setOverwrite(event.target.checked)}
                  className="h-3 w-3 accent-[var(--color-accent)]"
                />
                {t("set.skillOverwrite")}
              </label>
            ) : null}
            {editing ? (
              <Button variant="ghost" className="ml-auto" onClick={resetForm}>
                {t("common.cancel")}
              </Button>
            ) : null}
            <Button
              className={editing ? "" : "ml-auto"}
              loading={create.isPending || update.isPending}
              disabled={!name.trim() || (!body.trim() && !content.trim())}
              onClick={() => (editing ? update.mutate() : create.mutate())}
            >
              {editing ? t("set.skillSave") : t("set.skillCreate")}
            </Button>
          </div>
        </section>
      </div>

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
    </div>
  );
}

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
      <section className="panel p-4">
        <div className="mono-label">{t("set.nav.mcp")}</div>
        <p className="mt-1 text-micro text-slate-600">{t("set.mcpHint")}</p>
        {loading ? (
          <PageLoading label={t("common.loading")} />
        ) : servers.length ? (
          <div className="mt-3 space-y-2">
            {servers.map((server) => (
              <div key={server.name} className="rounded-lg border border-line bg-white/[0.02] p-3">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-ui text-slate-100">{server.name}</span>
                  <Badge>{server.transport}</Badge>
                  {server.enabled ? <Badge>{t("set.mcpEnable")}</Badge> : null}
                  {server.require_approval ? <Badge>{t("set.mcpRequireApproval")}</Badge> : null}
                  <div className="ml-auto flex items-center gap-1">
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
                      title={t("set.mcpDelete")}
                      onClick={() => removeServer.mutate(server.name)}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
                <div className="mt-1 break-all font-mono text-micro text-slate-500">
                  {server.url || [server.command, ...server.args].join(" ")}
                </div>
                {server.env_keys.length ? (
                  <div className="mt-1 font-mono text-tiny text-slate-600">
                    {t("set.mcpEnvKeys")}: {server.env_keys.join(", ")}
                  </div>
                ) : null}
                <div className="mt-1 flex flex-wrap gap-1">
                  {server.tools.length ? (
                    server.tools.slice(0, 8).map((tool) => <Badge key={tool.name}>{tool.name}</Badge>)
                  ) : (
                    <span className="text-tiny text-slate-600">{t("set.mcpNoTools")}</span>
                  )}
                </div>
                {server.error ? (
                  <p className="mt-1 text-tiny text-rose/80">{server.error}</p>
                ) : null}
              </div>
            ))}
          </div>
        ) : (
          <p className="mt-3 text-meta text-slate-600">{t("set.mcpEmpty")}</p>
        )}
      </section>

      <section className="panel p-4">
        <div className="mono-label">{editingName ? t("set.mcpEdit") : t("set.mcpAdd")}</div>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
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
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-1.5 text-meta text-slate-500">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => setEnabled(event.target.checked)}
              className="h-3 w-3 accent-[var(--color-accent)]"
            />
            {t("set.mcpEnable")}
          </label>
          <label className="flex items-center gap-1.5 text-meta text-slate-500">
            <input
              type="checkbox"
              checked={requireApproval}
              onChange={(event) => setRequireApproval(event.target.checked)}
              className="h-3 w-3 accent-[var(--color-accent)]"
            />
            {t("set.mcpRequireApproval")}
          </label>
          {!editingName ? (
            <label className="flex items-center gap-1.5 text-meta text-slate-500">
              <input
                type="checkbox"
                checked={overwrite}
                onChange={(event) => setOverwrite(event.target.checked)}
                className="h-3 w-3 accent-[var(--color-accent)]"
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
    <section className="panel p-4">
      <div className="flex items-center gap-2">
        <div className="mono-label">{t("set.nav.sessions")}</div>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={onPurge}>
          {t("set.purgeArchived")}
        </Button>
      </div>
      <p className="mt-1 text-micro text-slate-600">{t("set.sessionsHint")}</p>
      {loading ? (
        <PageLoading label={t("common.loading")} />
      ) : sessions.length ? (
        <div className="mt-3 space-y-1">
          {sessions.map((session) => (
            <div
              key={session.id}
              className="flex items-center gap-2 rounded-lg border border-line bg-white/[0.02] px-3 py-2"
            >
              <div className="min-w-0 flex-1">
                <div className="truncate text-meta text-slate-300">{session.title}</div>
                <div className="font-mono text-tiny text-slate-600">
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
        <p className="mt-3 text-meta text-slate-600">{t("set.sessionsEmpty")}</p>
      )}
    </section>
  );
}

function DetailRow({
  icon: Icon,
  label,
  children,
}: {
  icon: typeof HardDrive;
  label: string;
  children: ReactNode;
}) {
  return (
    <div className="flex items-start gap-2.5">
      <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-600" />
      <div className="min-w-0 flex-1">
        <div className="text-micro uppercase tracking-[0.08em] text-slate-600">{label}</div>
        <div className="mt-0.5 text-slate-400">{children}</div>
      </div>
    </div>
  );
}

function HealthRow({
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
    <div className="flex items-center gap-2 rounded-lg border border-line bg-white/[0.02] px-3 py-2">
      <span
        className={cn(
          "h-1.5 w-1.5 rounded-full",
          neutral ? "bg-slate-500" : ok ? "bg-mint" : "bg-rose",
        )}
      />
      <span className="text-meta text-slate-400">{label}</span>
      <span className="ml-auto font-mono text-micro uppercase tracking-wide text-slate-500">
        {value}
      </span>
    </div>
  );
}
