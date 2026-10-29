import { useQuery } from "@tanstack/react-query";
import { Braces, ChevronRight, Copy, FileCode2 } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { CodeViewer } from "@/components/code/CodeViewer";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn, formatBytes, languageLabel } from "@/lib/utils";

export default function CodeExplorerPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const [params, setParams] = useSearchParams();
  const path = params.get("path") ?? "";
  const lineParam = Number(params.get("line") ?? 0);
  const line = Number.isFinite(lineParam) && lineParam > 0 ? lineParam : undefined;
  const workspaceId = workspace?.id;

  const file = useQuery({
    queryKey: ["file", workspaceId, path],
    queryFn: () => api.file(workspaceId!, path),
    enabled: Boolean(workspaceId && path),
    retry: false,
  });

  const openFile = (nextPath: string, nextLine?: number) => {
    setParams(nextLine ? { path: nextPath, line: String(nextLine) } : { path: nextPath });
  };

  const copyPath = async () => {
    await navigator.clipboard.writeText(path);
    toast.success(t("ex.pathCopied"));
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-2 border-b border-line px-3">
        <FileCode2 className="hidden h-3.5 w-3.5 shrink-0 text-accent/70 sm:block" />
        <div className="flex min-w-0 items-center gap-0.5 overflow-hidden font-mono text-[11px]">
          {path ? (
            path.split("/").map((part, index, parts) => (
              <span key={`${part}-${index}`} className="flex min-w-0 items-center gap-0.5">
                <span
                  className={cn(
                    "truncate",
                    index === parts.length - 1 ? "text-slate-200" : "text-slate-500",
                  )}
                >
                  {part}
                </span>
                {index < parts.length - 1 ? (
                  <ChevronRight className="h-3 w-3 shrink-0 text-slate-700" />
                ) : null}
              </span>
            ))
          ) : (
            <span className="text-slate-600">{t("ex.selectFile")}</span>
          )}
        </div>

        <div className="ml-auto flex items-center gap-1.5">
          {file.data ? (
            <>
              <Badge>{languageLabel(file.data.language)}</Badge>
              <span className="hidden font-mono text-[10px] text-slate-600 sm:inline">
                {t("common.lines", { count: file.data.line_count })} ·{" "}
                {formatBytes(file.data.size_bytes)}
              </span>
              <Button size="icon" variant="ghost" onClick={copyPath} title={t("ex.copyPath")}>
                <Copy className="h-3.5 w-3.5" />
              </Button>
            </>
          ) : null}
        </div>
      </div>

      <div className="relative min-h-0 flex-1">
        {!path ? (
          <div className="flex h-full items-center justify-center p-6">
            <EmptyState
              icon={FileCode2}
              title={t("ex.openFile")}
              description={t("ex.openFileDesc")}
            />
          </div>
        ) : file.isLoading ? (
          <PageLoading label={t("ex.loadingSource")} />
        ) : file.isError ? (
          <div className="flex h-full items-center justify-center p-6">
            <EmptyState
              icon={Braces}
              title={t("ex.unreadable")}
              description={(file.error as Error).message}
            />
          </div>
        ) : file.data?.is_binary ? (
          <div className="flex h-full items-center justify-center p-6">
            <EmptyState icon={Braces} title={t("ex.binary")} description={t("ex.binaryDesc")} />
          </div>
        ) : (
          <CodeViewer
            content={file.data?.content ?? ""}
            language={file.data?.language ?? null}
            path={path}
            line={line}
          />
        )}
      </div>
    </div>
  );
}
