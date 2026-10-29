import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { FileCode2 } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { Input } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

export function QuickOpenDialog({
  open,
  onOpenChange,
  workspaceId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspaceId?: string;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [term, setTerm] = useState("");
  const [active, setActive] = useState(0);

  const results = useQuery({
    queryKey: ["quick-open", workspaceId, term],
    queryFn: () => api.files(workspaceId!, term, 40),
    enabled: open && Boolean(workspaceId),
    staleTime: 10_000,
  });

  useEffect(() => {
    if (open) {
      setTerm("");
      setActive(0);
    }
  }, [open]);

  useEffect(() => {
    setActive(0);
  }, [term]);

  const items = results.data ?? [];

  const choose = (path: string) => {
    if (!workspaceId) return;
    navigate(`/w/${workspaceId}/code?path=${encodeURIComponent(path)}`);
    onOpenChange(false);
  };

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title={t("quickOpen.title")}
      description={t("quickOpen.hint")}
      className="max-w-xl"
    >
      <div className="relative">
        <FileCode2 className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
        <Input
          autoFocus
          value={term}
          onChange={(event) => setTerm(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              setActive((value) => Math.min(value + 1, Math.max(items.length - 1, 0)));
            } else if (event.key === "ArrowUp") {
              event.preventDefault();
              setActive((value) => Math.max(value - 1, 0));
            } else if (event.key === "Enter" && items[active]) {
              event.preventDefault();
              choose(items[active].path);
            }
          }}
          placeholder={t("quickOpen.placeholder")}
          className="h-11 pl-9 font-mono text-[12px]"
          spellCheck={false}
        />
      </div>

      <div className="mt-2 max-h-72 overflow-y-auto">
        {results.isFetching ? (
          <div className="flex items-center gap-2 px-3 py-4 text-[11px] text-slate-500">
            <Spinner className="h-3.5 w-3.5" /> {t("quickOpen.searching")}
          </div>
        ) : items.length ? (
          items.map((item, index) => (
            <button
              key={item.path}
              type="button"
              onMouseEnter={() => setActive(index)}
              onClick={() => choose(item.path)}
              className={cn(
                "flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left transition",
                index === active ? "bg-accent/[0.08] text-accent-soft" : "text-slate-300 hover:bg-white/[0.04]",
              )}
            >
              <FileCode2 className="h-3 w-3 shrink-0 opacity-60" />
              <span className="min-w-0 flex-1 truncate font-mono text-[11px]">{item.path}</span>
              {item.language ? (
                <span className="shrink-0 font-mono text-[9px] uppercase text-slate-600">
                  {item.language}
                </span>
              ) : null}
            </button>
          ))
        ) : (
          <p className="px-3 py-4 text-[11px] text-slate-600">{t("quickOpen.empty")}</p>
        )}
      </div>
    </Modal>
  );
}
