import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Search, Sparkles } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { Badge } from "@/components/ui/Badge";
import { Input } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";

export function SearchDialog({
  open,
  onOpenChange,
  workspaceId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspaceId?: string;
}) {
  const [term, setTerm] = useState("");
  const [debounced, setDebounced] = useState("");
  const navigate = useNavigate();
  const { t } = useI18n();

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(term.trim()), 260);
    return () => clearTimeout(timer);
  }, [term]);

  useEffect(() => {
    if (!open) {
      setTerm("");
      setDebounced("");
    }
  }, [open]);

  const results = useQuery({
    queryKey: ["code-search", workspaceId, debounced],
    queryFn: () => api.searchCode(workspaceId!, debounced, 12),
    enabled: open && Boolean(workspaceId) && debounced.length > 1,
  });

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title={t("search.title")}
      description={t("search.description")}
      className="max-w-2xl"
    >
      <div className="relative">
        <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
        <Input
          autoFocus
          value={term}
          onChange={(event) => setTerm(event.target.value)}
          placeholder={t("search.placeholder")}
          className="h-11 pl-9"
        />
      </div>

      <div className="mt-3 min-h-32">
        {results.isFetching ? (
          <div className="flex items-center gap-2 py-8 text-xs text-slate-500">
            <Spinner className="h-3.5 w-3.5" />
            {t("search.searching")}
          </div>
        ) : null}

        {!results.isFetching && debounced.length > 1 && results.data?.length === 0 ? (
          <div className="py-8 text-center text-xs text-slate-500">
            {t("search.empty")}
          </div>
        ) : null}

        <div className="space-y-1">
          {results.data?.map((hit) => (
            <button
              key={hit.chunk_id}
              onClick={() => {
                navigate(
                  `/w/${workspaceId}/code?path=${encodeURIComponent(hit.path)}&line=${hit.start_line}`,
                );
                onOpenChange(false);
              }}
              className="group relative w-full rounded-lg px-3 py-2.5 text-left transition-colors hover:bg-[var(--surface-hover)]"
            >
              {/* 悬浮指示条：与文件树、命令面板同一套语言 */}
              <span
                aria-hidden="true"
                className="pointer-events-none absolute inset-y-2 left-0 w-[2px] origin-center scale-y-0 rounded-r-full bg-accent transition-transform duration-150 group-hover:scale-y-100"
              />
              <div className="flex items-center gap-2">
                <span className="truncate font-mono text-meta text-accent">
                  {hit.path}:{hit.start_line}-{hit.end_line}
                </span>
                {hit.symbol_name ? (
                  <span className="truncate font-mono text-micro text-slate-500">
                    {hit.symbol_name}
                  </span>
                ) : null}
                <span className="ml-auto shrink-0 font-mono text-micro text-slate-600">
                  {hit.score.toFixed(3)}
                </span>
                <ArrowRight className="h-3.5 w-3.5 shrink-0 text-slate-600 transition-colors group-hover:translate-x-0.5 group-hover:text-accent" />
              </div>
              <p className="mt-1 line-clamp-2 whitespace-pre-wrap text-meta leading-relaxed text-slate-500">
                {hit.preview}
              </p>
              <div className="mt-1.5 flex items-center gap-1">
                {hit.sources.map((source) => (
                  <Badge key={source} className="px-1.5 py-0 text-micro">
                    {source}
                  </Badge>
                ))}
              </div>
            </button>
          ))}
        </div>
      </div>

      {debounced.length <= 1 ? (
        <div className="mt-3 flex items-center gap-2 border-t border-line pt-3 text-meta text-slate-600">
          <Sparkles className="h-3.5 w-3.5 text-accent/60" />
          {t("search.hint")}
        </div>
      ) : null}
    </Modal>
  );
}
