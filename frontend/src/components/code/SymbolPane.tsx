import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";

import { Spinner } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { CodeSymbol } from "@/lib/types";
import { cn } from "@/lib/utils";

const KIND_TONE: Record<string, string> = {
  class: "text-violet border-violet/25 bg-violet/10",
  interface: "text-violet border-violet/25 bg-violet/10",
  enum: "text-amber border-amber/25 bg-amber/10",
  function: "text-accent border-accent/25 bg-accent/10",
  method: "text-cyan-300 border-cyan-400/25 bg-cyan-400/10",
  constructor: "text-cyan-300 border-cyan-400/25 bg-cyan-400/10",
  module: "text-slate-400 border-line bg-white/5",
};

export function SymbolPane({
  workspaceId,
  path,
  hasIndex,
  onOpen,
}: {
  workspaceId: string;
  path?: string;
  hasIndex: boolean;
  onOpen: (path: string, line?: number) => void;
}) {
  const [selected, setSelected] = useState<CodeSymbol | null>(null);
  const symbols = useQuery({
    queryKey: ["symbols", workspaceId, path],
    queryFn: () => api.symbols(workspaceId, path!),
    enabled: Boolean(path && hasIndex),
    retry: false,
  });

  return (
    <div className="h-full overflow-y-auto">
      <SymbolOutline
        symbols={symbols.data ?? []}
        loading={symbols.isLoading}
        hasIndex={hasIndex}
        hasFile={Boolean(path)}
        onSelect={(symbol) => {
          setSelected(symbol);
          onOpen(symbol.path, symbol.start_line);
        }}
      />
      {selected ? (
        <ImpactPanel workspaceId={workspaceId} symbol={selected} onOpen={onOpen} />
      ) : null}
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
            <span className="ml-auto font-mono text-[9.5px] text-slate-600">L{symbol.start_line}</span>
          </div>
          {symbol.signature ? (
            <div className="mt-1 truncate font-mono text-[10px] text-slate-500">{symbol.signature}</div>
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
  onOpen: (path: string, line?: number) => void;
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
      <div className="mt-1 truncate font-mono text-[9.5px] text-slate-600">{symbol.qualified_name}</div>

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
            <div className="px-1.5 pt-1 font-mono text-[9px] text-slate-600">+{nodes.length - 15}</div>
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
