import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Container, Lock, ShieldAlert, ShieldCheck, ShieldOff } from "lucide-react";
import { toast } from "sonner";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { SandboxModeSection } from "./SandboxModeSection";
import { TrustedRootsSection } from "./TrustedRootsSection";

const GUARDRAILS = [
  {
    icon: Lock,
    title: "路径沙箱边界",
  },
  {
    icon: ShieldAlert,
    title: "高危操作二次审批",
  },
  {
    icon: Container,
    title: "容器级强隔离",
  },
];

/** 工作区安全中心：执行信任开关与三层内置安全护栏说明。 */
export function SecuritySection({ workspaceId }: { workspaceId: string }) {
  const { t } = useI18n();
  const queryClient = useQueryClient();

  const trust = useQuery({
    queryKey: ["exec-trust", workspaceId],
    queryFn: () => api.execTrust(workspaceId),
  });

  const setTrust = useMutation({
    mutationFn: (trusted: boolean) => api.setExecTrust(workspaceId, trusted),
    onSuccess: () => {
      toast.success(t("set.trustSaved"));
      void queryClient.invalidateQueries({ queryKey: ["exec-trust", workspaceId] });
      // 信任状态影响 hooks/MCP/skills 的可见性，一并刷新。
      void queryClient.invalidateQueries({ queryKey: ["skills", workspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["mcp", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.trustFailed"), { description: error.message }),
  });

  const loading = trust.isLoading || setTrust.isPending;
  const localTrusted = trust.data?.trusted ?? false;
  const globalAllow = trust.data?.global_allow ?? false;
  const trusted = localTrusted || globalAllow;

  return (
    <div className="space-y-4">
      <section className="panel p-5">
        <div className="flex items-center justify-between gap-2">
          <span className="mono-label">{t("set.trustSection")}</span>
          <span
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-micro",
              trusted
                ? "border-mint/30 bg-mint/10 text-mint"
                : "border-amber/30 bg-amber/10 text-amber",
            )}
          >
            <span className={cn("h-1.5 w-1.5 rounded-full", trusted ? "bg-mint" : "bg-amber")} />
            {trusted ? "已信任工作区" : "严格保护模式"}
          </span>
        </div>

        <div className="mt-3.5 flex items-start gap-3.5 rounded-lg border border-line bg-[var(--surface-sunken)] p-4">
          <span
            className={cn(
              "mt-0.5 flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border",
              trusted
                ? "border-accent/30 bg-accent/[0.12] text-accent-soft"
                : "border-line bg-[var(--surface-hover)] text-slate-400",
            )}
          >
            {trusted ? <ShieldCheck className="h-5 w-5" /> : <ShieldOff className="h-5 w-5" />}
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex items-center justify-between gap-3">
              <span className="text-ui font-semibold text-slate-100">{t("set.trustExec")}</span>
              <button
                type="button"
                role="switch"
                aria-checked={localTrusted}
                disabled={loading || globalAllow}
                onClick={() => setTrust.mutate(!localTrusted)}
                className={cn(
                  "relative h-5 w-9 shrink-0 cursor-pointer rounded-full transition-colors disabled:cursor-not-allowed",
                  localTrusted ? "bg-accent/85" : "bg-slate-600/60",
                  loading && "opacity-60",
                )}
                aria-label={t("set.trustExec")}
              >
                <span
                  className={cn(
                    "absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-[color,background-color,border-color,transform,opacity]",
                    localTrusted ? "left-[1.15rem]" : "left-0.5",
                  )}
                />
              </button>
            </div>
            {globalAllow ? (
              <p className="mt-2.5 rounded-lg border border-amber/30 bg-amber/[0.07] px-3 py-2 text-meta text-amber">
                {t("set.trustGlobalAllow")}
              </p>
            ) : null}
          </div>
        </div>
      </section>

      <SandboxModeSection />

      <TrustedRootsSection />

      {/* 内置三层安全防线说明 */}
      <section className="grid gap-3 md:grid-cols-3">
        {GUARDRAILS.map((item) => (
          <div key={item.title} className="panel flex items-center gap-3 p-4">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-accent/25 bg-accent/10 text-accent">
              <item.icon className="h-4 w-4" />
            </div>
            <div className="text-ui font-semibold text-slate-100">{item.title}</div>
          </div>
        ))}
      </section>
    </div>
  );
}
