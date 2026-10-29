import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Braces,
  ChevronRight,
  Copy,
  FileCode2,
  FolderTree,
  Search,
  Sparkles,
} from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { CodeViewer } from "@/components/code/CodeViewer";
import { FileTree } from "@/components/code/FileTree";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Input } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PageLoading, Spinner } from "@/components/ui/Spinner";
import { Tabs } from "@/components/ui/Tabs";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { CodeSymbol } from "@/lib/types";
import { cn, formatBytes, languageLabel } from "@/lib/utils";

const KIND_TONE: Record<string, string> = {
  class: "text-violet border-violet/25 bg-violet/10",
  interface: "text-violet border-violet/25 bg-violet/10",
  enum: "text-amber border-amber/25 bg-amber/10",
  function: "text-accent border-accent/25 bg-accent/10",
  method: "text-cyan-300 border-cyan-400/25 bg-cyan-400/10",
  constructor: "text-cyan-300 border-cyan-400/25 bg-cyan-400/10",
  module: "text-slate-400 border-line bg-white/5",
};

export default function CodeExplorerPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const [params, setParams] = useSearchParams();
  const path = params.get("path") ?? "";
  const lineParam = Number(params.get("line") ?? 0);
  const line = Number.isFinite(lineParam) && lineParam > 0 ? lineParam : undefined;

  const [tab, setTab] = useState("symbols");
  const [selectedSymbol, setSelectedSymbol] = useState<CodeSymbol | null>(null);
  const [treeOpen, setTreeOpen] = useState(false);
  const [term, setTerm] = useState("");
  const [debounced, setDebounced] = useState("");

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(term.trim()), 280);
    return () => clearTimeout(timer);
  }, [term]);

  const workspaceId = workspace?.id;

  const file = useQuery({
    queryKey: ["file", workspaceId, path],
    queryFn: () => api.file(workspaceId!, path),
    enabled: Boolean(workspaceId && path),
    retry: false,
  });

  const symbols = useQuery({
    queryKey: ["symbols", workspaceId, path],
    queryFn: () => api.symbols(workspaceId!, path),
    enabled: Boolean(workspaceId && path && workspace?.active_index_job_id),
    retry: false,
  });

  const hits = useQuery({
    queryKey: ["explorer-search", workspaceId, debounced],
    queryFn: () => api.searchCode(workspaceId!, debounced, 10),
    enabled: Boolean(workspaceId && workspace?.active_index_job_id && debounced.length > 1),
    retry: false,
  });

  const openFile = (nextPath: string, nextLine?: number) => {
    setParams(nextLine ? { path: nextPath, line: String(nextLine) } : { path: nextPath });
    setTreeOpen(false);
  };

  const copyPath = async () => {
    await navigator.clipboard.writeText(path);
    toast.success(t("ex.pathCopied"));
  };

  return (
    <div className="flex h-full min-h-0">
      <aside className="hidden w-[268px] shrink-0 flex-col border-r border-line bg-ink-900/30 md:flex">
        <div className="flex h-10 shrink-0 items-center justify-between border-b border-line px-3">
          <span className="mono-label">Explorer</span>
          <span className="font-mono text-[9.5px] text-slate-600">
            {workspace?.primary_language ? languageLabel(workspace.primary_language) : ""}
          </span>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
          {workspaceId ? (
            <FileTree workspaceId={workspaceId} activePath={path} onOpen={openFile} />
          ) : null}
        </div>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        <div className="flex h-10 shrink-0 items-center gap-2 border-b border-line px-3">
          <button
            onClick={() => setTreeOpen(true)}
            className="rounded p-1 text-slate-500 hover:bg-white/5 md:hidden"
          >
            <FolderTree className="h-4 w-4" />
          </button>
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
                  {t("common.lines", { count: file.data.line_count })} · {formatBytes(file.data.size_bytes)}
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
                action={
                  <Button variant="secondary" onClick={() => setTab("search")}>
                    <Search className="h-3.5 w-3.5" />
                    {t("ex.searchCode")}
                  </Button>
                }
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

        <div className="flex h-7 shrink-0 items-center gap-4 border-t border-line bg-ink-900/50 px-3 font-mono text-[10px] text-slate-600">
          <span className="text-accent/70">{file.data?.language ?? "—"}</span>
          <span>{t("common.lines", { count: file.data?.line_count ?? 0 })}</span>
          <span className="truncate">{workspace?.name}</span>
          <span className="ml-auto flex items-center gap-1.5">
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                workspace?.active_index_job_id ? "bg-mint" : "bg-amber",
              )}
            />
            {workspace?.active_index_job_id ? t("ex.indexed") : t("ex.noActiveIndex")}
          </span>
        </div>
      </section>

      <aside className="hidden w-[330px] shrink-0 flex-col border-l border-line bg-ink-900/30 xl:flex">
        <div className="flex h-10 shrink-0 items-center justify-between border-b border-line px-3">
          <Tabs
            compact
            items={[
              { key: "symbols", label: t("ex.outline"), count: symbols.data?.length },
              { key: "search", label: t("ex.retrieval") },
            ]}
            value={tab}
            onChange={setTab}
          />
          {symbols.isFetching ? <Spinner className="h-3 w-3" /> : null}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto">
          {tab === "symbols" ? (
            <div>
              <SymbolOutline
                symbols={symbols.data ?? []}
                loading={symbols.isLoading}
                hasIndex={Boolean(workspace?.active_index_job_id)}
                hasFile={Boolean(path)}
                onSelect={(symbol) => {
                  setSelectedSymbol(symbol);
                  openFile(symbol.path, symbol.start_line);
                }}
              />
              {selectedSymbol && workspace?.active_index_job_id ? (
                <ImpactPanel
                  workspaceId={workspace.id}
                  symbol={selectedSymbol}
                  onOpen={openFile}
                />
              ) : null}
            </div>
          ) : (
            <div className="flex h-full flex-col">
              <div className="border-b border-line p-3">
                <div className="relative">
                  <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-600" />
                  <Input
                    value={term}
                    onChange={(event) => setTerm(event.target.value)}
                    placeholder={t("ex.searchKb")}
                    className="h-8 pl-8 text-[11.5px]"
                  />
                </div>
              </div>
              <div className="min-h-0 flex-1 overflow-y-auto p-2">
                {!workspace?.active_index_job_id ? (
                  <div className="px-2 py-6 text-center text-[11px] text-slate-500">
                    {t("ex.needIndex")}
                  </div>
                ) : hits.isFetching ? (
                  <div className="flex items-center gap-2 px-2 py-4 text-[11px] text-slate-500">
                    <Spinner className="h-3 w-3" /> {t("ex.retrieving")}
                  </div>
                ) : hits.data?.length ? (
                  <div className="space-y-1">
                    {hits.data.map((hit) => (
                      <button
                        key={hit.chunk_id}
                        onClick={() => openFile(hit.path, hit.start_line)}
                        className="w-full rounded-lg px-2.5 py-2 text-left transition hover:bg-white/[0.045]"
                      >
                        <div className="flex items-center gap-2">
                          <span className="truncate font-mono text-[10.5px] text-accent-soft">
                            {hit.path}:{hit.start_line}
                          </span>
                          <span className="ml-auto font-mono text-[9.5px] text-slate-600">
                            {hit.score.toFixed(3)}
                          </span>
                        </div>
                        {hit.symbol_name ? (
                          <div className="mt-0.5 truncate font-mono text-[10px] text-slate-500">
                            {hit.symbol_name}
                          </div>
                        ) : null}
                        <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-slate-500">
                          {hit.preview}
                        </p>
                      </button>
                    ))}
                  </div>
                ) : (
                  <div className="px-2 py-6 text-center text-[11px] text-slate-500">
                    {debounced.length > 1 ? t("ex.noHits") : t("ex.typeToSearch")}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </aside>

      <Modal
        open={treeOpen}
        onOpenChange={setTreeOpen}
        title={t("ex.files")}
        description={workspace?.root_path}
        className="md:hidden"
      >
        {workspaceId ? (
          <FileTree workspaceId={workspaceId} activePath={path} onOpen={openFile} />
        ) : null}
      </Modal>
    </div>
  );
}

function SymbolOutline({
  symbols,
  loading,
  hasIndex,
  hasFile,
  onSelect,
}: {
  symbols: CodeSymbol[];
  loading: boolean;
  hasIndex: boolean;
  hasFile: boolean;
  onSelect: (symbol: CodeSymbol) => void;
}) {
  const { t } = useI18n();
  if (!hasFile) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center">
        <Sparkles className="h-5 w-5 text-slate-600" />
        <div className="text-[11.5px] text-slate-500">{t("ex.symbolsEmpty")}</div>
      </div>
    );
  }
  if (!hasIndex) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center">
        <Sparkles className="h-5 w-5 text-amber/70" />
        <div className="text-[11.5px] text-slate-500">{t("ex.symbolsNeedIndex")}</div>
      </div>
    );
  }
  if (loading) {
    return (
      <div className="flex items-center gap-2 px-4 py-4 text-[11px] text-slate-500">
        <Spinner className="h-3 w-3" /> {t("ex.resolving")}
      </div>
    );
  }
  if (!symbols.length) {
    return <div className="px-4 py-6 text-center text-[11px] text-slate-500">{t("ex.noSymbols")}</div>;
  }
  return (
    <div className="p-2">
      {symbols.map((symbol) => (
        <button
          key={symbol.id}
          onClick={() => onSelect(symbol)}
          className="group w-full rounded-lg px-2.5 py-2 text-left transition hover:bg-white/[0.045]"
        >
          <div className="flex items-center gap-2">
            <span
              className={cn(
                "rounded border px-1 py-0 font-mono text-[8.5px] uppercase tracking-wide",
                KIND_TONE[symbol.kind] ?? KIND_TONE.module,
              )}
            >
              {symbol.kind}
            </span>
            <span className="truncate text-[12px] text-slate-200">{symbol.name}</span>
            <span className="ml-auto font-mono text-[9.5px] text-slate-600">
              L{symbol.start_line}
            </span>
          </div>
          {symbol.signature ? (
            <div className="mt-1 truncate font-mono text-[10px] text-slate-500">
              {symbol.signature}
            </div>
          ) : null}
        </button>
      ))}
    </div>
  );
}

function ImpactPanel({
  workspaceId,
  symbol,
  onOpen,
}: {
  workspaceId: string;
  symbol: CodeSymbol;
  onOpen: (path: string, line: number) => void;
}) {
  const { t } = useI18n();
  const [depth, setDepth] = useState(2);
  const impact = useQuery({
    queryKey: ["impact", workspaceId, symbol.id, depth],
    queryFn: () => api.symbolImpact(workspaceId, symbol.id, depth, "in"),
    staleTime: 30_000,
  });
  const nodes = impact.data?.nodes ?? [];

  return (
    <div className="border-t border-line px-3 py-3">
      <div className="flex items-center justify-between">
        <span className="mono-label">{t("ex.impact")}</span>
        <div className="flex items-center gap-1">
          {[1, 2].map((value) => (
            <button
              key={value}
              type="button"
              onClick={() => setDepth(value)}
              className={cn(
                "rounded border px-1.5 py-0.5 font-mono text-[9px] transition",
                depth === value
                  ? "border-accent/40 bg-accent/[0.08] text-accent-soft"
                  : "border-line text-slate-500 hover:text-slate-300",
              )}
            >
              d{value}
            </button>
          ))}
        </div>
      </div>
      <div className="mt-1 truncate font-mono text-[9.5px] text-slate-600">
        {symbol.qualified_name}
      </div>

      {impact.isLoading ? (
        <div className="flex items-center gap-2 py-3 text-[10.5px] text-slate-500">
          <Spinner className="h-3 w-3" /> {t("ex.impactLoading")}
        </div>
      ) : nodes.length ? (
        <div className="mt-2 space-y-0.5">
          {nodes.slice(0, 15).map((node) => (
            <button
              key={node.symbol_id}
              type="button"
              onClick={() => onOpen(node.path, node.start_line)}
              className="flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left transition hover:bg-white/[0.04]"
            >
              <span
                className={cn(
                  "h-1.5 w-1.5 shrink-0 rounded-full",
                  node.depth === 1 ? "bg-accent" : "bg-slate-600",
                )}
              />
              <span className="min-w-0 flex-1 truncate font-mono text-[10px] text-slate-300">
                {node.name}
              </span>
              <span className="shrink-0 font-mono text-[8.5px] text-slate-600">d{node.depth}</span>
            </button>
          ))}
          {nodes.length > 15 ? (
            <div className="px-1.5 pt-1 font-mono text-[9px] text-slate-600">
              +{nodes.length - 15}
            </div>
          ) : null}
        </div>
      ) : (
        <p className="py-3 text-[10.5px] text-slate-600">{t("ex.noImpact")}</p>
      )}

      {impact.data?.unresolved.length ? (
        <p className="mt-2 font-mono text-[9px] text-amber/80">
          {t("ex.unresolved", { count: impact.data.unresolved.length })}
        </p>
      ) : null}
    </div>
  );
}
