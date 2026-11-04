import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck, ShieldOff } from "lucide-react";
import { toast } from "sonner";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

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
  const globalAllow = trust.data?.global_allow ?? false;
  const trusted = (trust.data?.trusted ?? false) || globalAllow;

  return (
    <div className="space-y-4">
      <section className="panel p-4">
        <div className="mono-label">{t("set.trustSection")}</div>
        <div className="mt-3 flex items-start gap-3 rounded-xl border border-line bg-white/[0.02] p-3">
          <span
            className={cn(
              "mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg",
              trusted ? "bg-accent/[0.12] text-accent-soft" : "bg-white/[0.04] text-slate-500",
            )}
          >
            {trusted ? <ShieldCheck className="h-4 w-4" /> : <ShieldOff className="h-4 w-4" />}
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex items-center justify-between gap-3">
              <span className="text-ui font-medium">{t("set.trustExec")}</span>
              <button
                type="button"
                role="switch"
                aria-checked={trusted}
                disabled={loading}
                onClick={() => setTrust.mutate(!trusted)}
                className={cn(
                  "relative h-5 w-9 shrink-0 rounded-full transition",
                  trusted ? "bg-accent/70" : "bg-slate-600/60",
                  loading && "opacity-60",
                )}
                aria-label={t("set.trustExec")}
              >
                <span
                  className={cn(
                    "absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all",
                    trusted ? "left-[1.15rem]" : "left-0.5",
                  )}
                />
              </button>
            </div>
            <p className="mt-1.5 text-meta leading-relaxed text-slate-500">
              {t("set.trustExecHint")}
            </p>
            {globalAllow ? (
              <p className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/[0.06] px-2.5 py-1.5 text-meta text-amber-300">
                {t("set.trustGlobalAllow")}
              </p>
            ) : null}
          </div>
        </div>
        <p className="mt-3 text-meta text-slate-500">{t("set.trustExecScope")}</p>
      </section>
    </div>
  );
}
