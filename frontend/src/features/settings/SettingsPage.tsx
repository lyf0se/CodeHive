import { useEffect, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { LucideIcon } from "lucide-react";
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
  RefreshCw,
  Save,
  ShieldCheck,
  Sun,
  Trash2,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input, Label } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { LOCALE_OPTIONS, useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn, formatDateTime, formatNumber, languageLabel, timeAgo } from "@/lib/utils";
import { THEME_MODES, useThemeStore } from "@/store/theme";
import { useWorkspaceStore } from "@/store/workspace";
import { AiSettingsPanel } from "./AiSettingsPanel";

const THEME_ICONS = { system: Monitor, light: Sun, dark: Moon } as const;
const LOCALE_ICONS = { zh: Languages, en: Languages } as const;

export default function SettingsPage() {
  const { t, locale, setLocale } = useI18n();
  const { workspace } = useWorkspaceContext();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const themeMode = useThemeStore((state) => state.mode);
  const setThemeMode = useThemeStore((state) => state.setMode);
  const setCurrentWorkspace = useWorkspaceStore((state) => state.setCurrentWorkspace);
  const [name, setName] = useState(workspace?.name ?? "");
  const [confirmOpen, setConfirmOpen] = useState(false);
  const workspaceId = workspace?.id;

  useEffect(() => {
    if (workspace) setName(workspace.name);
  }, [workspace]);

  const stats = useQuery({
    queryKey: ["index", workspaceId],
    queryFn: () => api.indexStats(workspaceId!),
    enabled: Boolean(workspaceId),
  });
  const jobs = useQuery({
    queryKey: ["index-jobs", workspaceId],
    queryFn: () => api.indexJobs(workspaceId!),
    enabled: Boolean(workspaceId),
    refetchInterval: (query) => {
      const latest = query.state.data?.[0];
      return latest && ["pending", "running"].includes(latest.status) ? 2000 : false;
    },
  });
  const health = useQuery({ queryKey: ["health"], queryFn: api.health });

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
      navigate("/workspaces");
    },
    onError: (error: Error) => toast.error(t("set.removeFailed"), { description: error.message }),
  });

  if (!workspace) return <PageLoading label={t("common.loading")} />;

  const data = stats.data;
  const hasIndex = Boolean(workspace.active_index_job_id);
  const relationTotal = data?.relations ?? 0;

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[1120px] space-y-4 p-4 sm:p-6">
        <div>
          <div className="mono-label">Workspace & runtime</div>
          <h1 className="mt-1 text-xl font-semibold tracking-tight text-slate-100">{t("set.title")}</h1>
          <p className="mt-1 text-xs text-slate-500">{t("set.subtitle")}</p>
        </div>

        <AiSettingsPanel workspaceId={workspaceId} />

        <section className="panel p-5">
          <div>
            <div className="mono-label">{t("set.appearance")}</div>
            <p className="mt-1 text-xs text-slate-500">{t("set.appearanceHint")}</p>
          </div>
          <div className="mt-4 grid gap-2 sm:grid-cols-3">
            {THEME_MODES.map((option) => {
              const Icon = THEME_ICONS[option.value];
              const active = themeMode === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => setThemeMode(option.value)}
                  aria-pressed={active}
                  className={cn(
                    "flex items-center gap-2.5 rounded-xl border px-3 py-3 text-left transition",
                    active
                      ? "border-accent/40 bg-accent/[0.08] text-accent-soft"
                      : "border-line bg-white/[0.02] text-slate-400 hover:border-line-strong hover:text-slate-200",
                  )}
                >
                  <Icon className="h-4 w-4 shrink-0" />
                  <span className="min-w-0 flex-1">
                    <span className="block text-[12px] font-medium">{t(option.labelKey)}</span>
                    <span className="block font-mono text-[9px] uppercase tracking-[0.08em] opacity-70">
                      {t(option.hintKey)}
                    </span>
                  </span>
                  {active ? <Check className="h-3.5 w-3.5 shrink-0" /> : null}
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
                const active = locale === option.value;
                return (
                  <button
                    key={option.value}
                    type="button"
                    onClick={() => setLocale(option.value)}
                    aria-pressed={active}
                    className={cn(
                      "flex items-center gap-2.5 rounded-xl border px-3 py-3 text-left transition",
                      active
                        ? "border-accent/40 bg-accent/[0.08] text-accent-soft"
                        : "border-line bg-white/[0.02] text-slate-400 hover:border-line-strong hover:text-slate-200",
                    )}
                  >
                    <Icon className="h-4 w-4 shrink-0" />
                    <span className="min-w-0 flex-1">
                      <span className="block text-[12px] font-medium">{t(option.labelKey)}</span>
                      <span className="block font-mono text-[9px] uppercase tracking-[0.08em] opacity-70">
                        {t(option.hintKey)}
                      </span>
                    </span>
                    {active ? <Check className="h-3.5 w-3.5 shrink-0" /> : null}
                  </button>
                );
              })}
            </div>
          </div>
        </section>

        <div className="grid gap-4 lg:grid-cols-2">
          <section className="panel p-5">
            <div className="mono-label">{t("set.general")}</div>
            <div className="mt-3">
              <Label hint="1–120">{t("set.displayName")}</Label>
              <div className="flex gap-2">
                <Input
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  maxLength={120}
                />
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
                <span className="break-all font-mono text-[10.5px]">{workspace.root_path}</span>
              </DetailRow>
              <DetailRow
                icon={workspace.source_type === "git" ? FolderGit2 : HardDrive}
                label={t("set.source")}
              >
                <span className="font-mono text-[10.5px] uppercase">{workspace.source_type}</span>
              </DetailRow>
              {workspace.git_url ? (
                <DetailRow icon={GitBranch} label={t("set.repository")}>
                  <a
                    href={workspace.git_url}
                    target="_blank"
                    rel="noreferrer"
                    className="break-all font-mono text-[10.5px] text-accent/80 hover:text-accent"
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
                    <span className="text-[11px] text-slate-600">{t("set.noLanguages")}</span>
                  )}
                </div>
              </DetailRow>
              <DetailRow icon={Activity} label={t("set.registered")}>
                <span className="font-mono text-[10.5px]">
                  {formatDateTime(workspace.created_at)}
                </span>
              </DetailRow>
            </div>
          </section>

          <section className="panel p-5">
            <div className="flex items-center justify-between">
              <span className="mono-label">{t("set.kb")}</span>
              <StatusBadge status={hasIndex ? data?.status ?? "ready" : "none"} />
            </div>

            <div className="mt-4 grid grid-cols-2 gap-2.5">
              {[
                { label: t("set.files"), value: data?.files ?? 0 },
                { label: t("set.symbols"), value: data?.symbols ?? 0 },
                { label: t("set.chunks"), value: data?.chunks ?? 0 },
                { label: t("set.relations"), value: data?.relations ?? 0 },
              ].map((item) => (
                <div key={item.label} className="rounded-lg border border-line bg-white/[0.02] p-3">
                  <div className="mono-label">{item.label}</div>
                  <div className="mt-1 font-mono text-lg text-slate-100">
                    {formatNumber(item.value)}
                  </div>
                </div>
              ))}
            </div>

            {relationTotal ? (
              <div className="mt-3">
                <div className="mb-1.5 flex items-center justify-between text-[10px] text-slate-500">
                  <span>{t("set.resolution")}</span>
                  <span className="font-mono">
                    {Math.round(((data?.resolved ?? 0) / relationTotal) * 100)}% resolved
                  </span>
                </div>
                <div className="flex h-1.5 overflow-hidden rounded-full bg-white/[0.04]">
                  <div
                    className="h-full bg-mint"
                    style={{ width: `${((data?.resolved ?? 0) / relationTotal) * 100}%` }}
                  />
                  <div
                    className="h-full bg-amber"
                    style={{ width: `${((data?.ambiguous ?? 0) / relationTotal) * 100}%` }}
                  />
                  <div
                    className="h-full bg-rose/70"
                    style={{ width: `${((data?.unresolved ?? 0) / relationTotal) * 100}%` }}
                  />
                </div>
              </div>
            ) : null}

            <div className="mt-4 flex items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                loading={reindex.isPending}
                onClick={() => reindex.mutate()}
              >
                <RefreshCw className="h-3.5 w-3.5" />
                {hasIndex ? t("set.rebuild") : t("set.build")}
              </Button>
              <span className="font-mono text-[9.5px] text-slate-600">
                snapshot {data?.index_job_id?.slice(0, 8) ?? "—"}
              </span>
            </div>

            <div className="mt-4 border-t border-line pt-3">
              <div className="mono-label mb-1.5">{t("set.recentJobs")}</div>
              <div className="space-y-1">
                {(jobs.data ?? []).slice(0, 4).map((job) => (
                  <div key={job.id} className="flex items-center gap-2 py-0.5">
                    <StatusBadge status={job.status} />
                    <span className="font-mono text-[10px] text-slate-500">
                      {job.indexed_file_count}/{job.file_count} · {job.symbol_count} symbols
                    </span>
                    <span className="ml-auto font-mono text-[9px] text-slate-700">
                      {timeAgo(job.created_at)}
                    </span>
                  </div>
                ))}
                {!jobs.data?.length ? (
                  <span className="text-[11px] text-slate-600">{t("set.noJobs")}</span>
                ) : null}
              </div>
            </div>
          </section>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <section className="panel p-5">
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
              <HealthRow
                label={t("set.buildVersion")}
                value={`v${health.data?.version ?? "0.1.0"} · ${health.data?.env ?? "dev"}`}
                ok
              />
            </div>
            {!health.data?.llm_configured ? (
              <p className="mt-3 rounded-lg border border-amber/20 bg-amber/[0.05] px-3 py-2 text-[10.5px] leading-relaxed text-amber/80">
                {t("set.llmMissing")}
              </p>
            ) : null}
          </section>

          <section className="panel p-5">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-mint" />
              <span className="mono-label">{t("set.security")}</span>
            </div>
            <ul className="mt-3 space-y-2">
              {[t("set.sec1"), t("set.sec2"), t("set.sec3"), t("set.sec4"), t("set.sec5"), t("set.sec6")].map(
                (item) => (
                  <li key={item} className="flex gap-2 text-[11px] leading-relaxed text-slate-400">
                    <Check className="mt-0.5 h-3 w-3 shrink-0 text-mint/70" />
                    {item}
                  </li>
                ),
              )}
            </ul>
          </section>
        </div>

        <section className="panel border-rose/20 p-5">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-rose" />
            <span className="mono-label text-rose/80">{t("set.danger")}</span>
          </div>
          <div className="mt-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="max-w-xl text-[11px] leading-relaxed text-slate-500">{t("set.removeBody")}</p>
            <Button variant="danger" onClick={() => setConfirmOpen(true)}>
              <Trash2 className="h-3.5 w-3.5" />
              {t("set.removeWorkspace")}
            </Button>
          </div>
        </section>
      </div>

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
        <p className="text-[12px] leading-relaxed text-slate-400">
          {t("set.removeConfirmBody", { path: workspace.root_path })}
        </p>
      </Modal>
    </div>
  );
}

function DetailRow({
  icon: Icon,
  label,
  children,
}: {
  icon: LucideIcon;
  label: string;
  children: ReactNode;
}) {
  return (
    <div className="flex items-start gap-2.5">
      <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-600" />
      <div className="min-w-0 flex-1">
        <div className="text-[10px] uppercase tracking-[0.08em] text-slate-600">{label}</div>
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
      <span className="text-[11px] text-slate-400">{label}</span>
      <span className="ml-auto font-mono text-[10px] uppercase tracking-wide text-slate-500">
        {value}
      </span>
    </div>
  );
}
