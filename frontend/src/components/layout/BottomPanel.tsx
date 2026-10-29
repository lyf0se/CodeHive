import { useQuery } from "@tanstack/react-query";
import { ExternalLink, X } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { StatusBadge } from "@/components/ui/Badge";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";

export function BottomPanel({
  workspaceId,
  height,
  onClose,
}: {
  workspaceId: string;
  height: number;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const tests = useQuery({
    queryKey: ["panel-tests", workspaceId],
    queryFn: () => api.listTests(workspaceId),
    refetchInterval: 5_000,
  });
  const latest = tests.data?.[0];

  return (
    <section
      className="flex min-h-0 shrink-0 flex-col overflow-hidden rounded-xl border border-line bg-ink-950"
      style={{ height }}
    >
      <div className="flex h-8 shrink-0 items-center gap-2 border-b border-line px-2.5">
        <span className="mono-label">{t("panel.output")}</span>
        {latest ? <StatusBadge status={latest.status} /> : null}
        {latest ? (
          <span className="truncate font-mono text-[9.5px] text-slate-600">{latest.command}</span>
        ) : null}
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            title={t("panel.openTests")}
            onClick={() => navigate(`/w/${workspaceId}/tests`)}
            className="rounded p-1 text-slate-600 transition hover:text-slate-300"
          >
            <ExternalLink className="h-3 w-3" />
          </button>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-slate-600 transition hover:text-slate-300"
            aria-label={t("common.close")}
          >
            <X className="h-3 w-3" />
          </button>
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-auto bg-terminal p-3">
        {latest ? (
          <pre className="whitespace-pre-wrap font-mono text-[10.5px] leading-[1.7] text-slate-300">
            {latest.stdout || latest.stderr || t("panel.noOutput")}
          </pre>
        ) : (
          <p className="font-mono text-[10.5px] text-slate-600">{t("panel.noRun")}</p>
        )}
      </div>
    </section>
  );
}
