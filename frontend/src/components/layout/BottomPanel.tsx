import { useQuery } from "@tanstack/react-query";
import { ExternalLink, X } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { StatusBadge } from "@/components/ui/Badge";
import { PaneHeader, PaneHeaderButton } from "@/components/ui/PaneHeader";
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
      <PaneHeader
        title={t("panel.output")}
        meta={
          latest ? (
            <>
              <StatusBadge status={latest.status} />
              <span className="min-w-0 flex-1 truncate font-mono text-tiny text-slate-600">
                {latest.command}
              </span>
            </>
          ) : undefined
        }
        actions={
          <>
            <PaneHeaderButton
              label={t("panel.openTests")}
              onClick={() => navigate(`/w/${workspaceId}/tests`)}
            >
              <ExternalLink className="h-3 w-3" />
            </PaneHeaderButton>
            <PaneHeaderButton label={t("common.close")} onClick={onClose}>
              <X className="h-3 w-3" />
            </PaneHeaderButton>
          </>
        }
      />

      <div className="min-h-0 flex-1 overflow-auto bg-terminal p-3">
        {latest ? (
          <pre className="whitespace-pre-wrap font-mono text-micro leading-[1.7] text-slate-300">
            {latest.stdout || latest.stderr || t("panel.noOutput")}
          </pre>
        ) : (
          <p className="font-mono text-micro text-slate-600">{t("panel.noRun")}</p>
        )}
      </div>
    </section>
  );
}
