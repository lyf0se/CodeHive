import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, Container, Cpu, Lock, RefreshCw, ShieldCheck } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { SandboxStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

/** 设置中心「安全」分组下的执行沙箱模式切换卡片。 */
export function SandboxModeSection() {
  const { t } = useI18n();
  const queryClient = useQueryClient();

  const sandbox = useQuery({
    queryKey: ["sandbox-status"],
    queryFn: () => api.sandboxStatus(),
  });

  const switchMode = useMutation({
    mutationFn: (mode: "subprocess" | "docker") => api.setSandboxMode(mode),
    onSuccess: (next: SandboxStatus) => {
      queryClient.setQueryData(["sandbox-status"], next);
      toast.success(
        next.mode === "docker" ? t("sandbox.switchedDocker") : t("sandbox.switchedHost"),
      );
    },
    onError: (err: Error) => {
      toast.error(t("sandbox.switchFailed"), { description: err.message });
    },
  });

  const data = sandbox.data;
  const activeMode = data?.mode === "docker" ? "docker" : "subprocess";
  const canSwitch = data?.can_switch !== false;
  const dockerReady = Boolean(data?.docker_available ?? (activeMode === "docker" && data?.full));
  const dockerReason = data?.docker_reason || data?.reason || "";

  const options: Array<{
    mode: "subprocess" | "docker";
    icon: typeof Cpu;
    title: string;
    desc: string;
  }> = [
    {
      mode: "subprocess",
      icon: Cpu,
      title: t("sandbox.hostTitle"),
      desc: t("sandbox.hostDesc"),
    },
    {
      mode: "docker",
      icon: Container,
      title: t("sandbox.dockerTitle"),
      desc: t("sandbox.dockerDesc"),
    },
  ];

  return (
    <section className="panel p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="mono-label">{t("sandbox.sectionTitle")}</span>
        <div className="flex items-center gap-2">
          {data ? (
            <span
              className={cn(
                "inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-micro",
                activeMode === "docker" && data.full
                  ? "border-mint/30 bg-mint/10 text-mint"
                  : "border-amber/30 bg-amber/10 text-amber",
              )}
            >
              <span
                className={cn(
                  "h-1.5 w-1.5 rounded-full",
                  activeMode === "docker" && data.full ? "bg-mint" : "bg-amber",
                )}
              />
              {activeMode === "docker"
                ? data.full
                  ? t("sandbox.dockerLabel")
                  : t("sandbox.dockerUnavailableLabel")
                : t("sandbox.hostLabel")}
            </span>
          ) : null}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            loading={sandbox.isFetching}
            onClick={() => void sandbox.refetch()}
          >
            <RefreshCw className="h-3 w-3" />
            {t("sandbox.recheck")}
          </Button>
        </div>
      </div>

      <p className="mt-2 text-meta leading-relaxed text-slate-400">{t("sandbox.sectionDesc")}</p>

      {!canSwitch ? (
        <p className="mt-3 flex items-center gap-2 rounded-lg border border-amber/30 bg-amber/[0.07] px-3 py-2 text-meta text-amber">
          <Lock className="h-3.5 w-3.5 shrink-0" />
          <span>{t("sandbox.serverLocked")}</span>
        </p>
      ) : null}

      <div className="mt-3.5 grid gap-3 sm:grid-cols-2">
        {options.map((opt) => {
          const selected = activeMode === opt.mode;
          const Icon = opt.icon;
          return (
            <button
              key={opt.mode}
              type="button"
              aria-pressed={selected}
              disabled={!canSwitch || switchMode.isPending}
              onClick={() => {
                if (!selected) switchMode.mutate(opt.mode);
              }}
              className={cn(
                "flex cursor-pointer items-start gap-3 rounded-lg border p-3.5 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60",
                selected
                  ? "border-accent/50 bg-accent/[0.09]"
                  : "border-line bg-[var(--surface-sunken)] hover:border-line-strong",
              )}
            >
              <span
                className={cn(
                  "mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border",
                  selected
                    ? "border-accent/40 bg-accent/15 text-accent-soft"
                    : "border-line bg-[var(--surface-hover)] text-slate-400",
                )}
              >
                <Icon className="h-4 w-4" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-ui font-semibold text-slate-100">{opt.title}</span>
                  {selected ? <Check className="h-3.5 w-3.5 shrink-0 text-accent-soft" /> : null}
                </div>
                <p className="mt-1 text-micro leading-relaxed text-slate-400">{opt.desc}</p>
              </div>
            </button>
          );
        })}
      </div>

      {data ? (
        <div
          className={cn(
            "mt-3 flex items-center gap-2 rounded-lg border px-3 py-2 text-micro",
            dockerReady
              ? "border-mint/25 bg-mint/[0.06] text-mint"
              : "border-amber/25 bg-amber/[0.06] text-amber",
          )}
        >
          {dockerReady ? (
            <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
          ) : (
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          )}
          <span className="min-w-0 flex-1 break-all">
            {dockerReady
              ? t("sandbox.dockerReady")
              : t("sandbox.dockerNotReady", { reason: dockerReason || "unknown" })}
          </span>
        </div>
      ) : null}
    </section>
  );
}
