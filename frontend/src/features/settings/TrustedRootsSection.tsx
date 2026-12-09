import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Folder, FolderPlus, Lock, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Field";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { FsRoot } from "@/lib/types";
import { cn } from "@/lib/utils";

/** 设置中心「安全」分组下的信任根目录管理：查看来源、新增或移除本机信任目录。 */
export function TrustedRootsSection() {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [newPath, setNewPath] = useState("");
  const [error, setError] = useState<string | null>(null);

  const roots = useQuery({
    queryKey: ["fs-roots"],
    queryFn: api.fsRoots,
  });

  const modeProbe = useQuery({
    queryKey: ["fs-list", "", "roots"],
    queryFn: () => api.fsList(undefined, "roots"),
  });

  const serverReadonly = modeProbe.data?.can_browse_all === false;

  const addRoot = useMutation({
    mutationFn: (path: string) => api.addFsRoot(path),
    onSuccess: () => {
      setNewPath("");
      setError(null);
      toast.success(t("set.trustedRootsAdded"));
      void queryClient.invalidateQueries({ queryKey: ["fs-roots"] });
      void queryClient.invalidateQueries({ queryKey: ["fs-list"] });
    },
    onError: (err: Error) => {
      setError(err.message);
      toast.error(t("set.trustedRootsAddFailed"), { description: err.message });
    },
  });

  const removeRoot = useMutation({
    mutationFn: (path: string) => api.removeFsRoot(path),
    onSuccess: () => {
      setError(null);
      toast.success(t("set.trustedRootsRemoved"));
      void queryClient.invalidateQueries({ queryKey: ["fs-roots"] });
      void queryClient.invalidateQueries({ queryKey: ["fs-list"] });
    },
    onError: (err: Error) => {
      setError(err.message);
      toast.error(t("set.trustedRootsRemoveFailed"), { description: err.message });
    },
  });

  const handleAdd = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = newPath.trim();
    if (!trimmed) return;
    setError(null);
    addRoot.mutate(trimmed);
  };

  const sourceLabel = (source: FsRoot["source"]) => {
    if (source === "env") return t("set.rootSourceEnv");
    if (source === "builtin") return t("set.rootSourceBuiltin");
    return t("set.rootSourceTrusted");
  };

  const items = roots.data ?? [];

  return (
    <section className="panel p-5">
      <div className="flex items-center justify-between gap-2">
        <span className="mono-label">{t("set.trustedRootsTitle")}</span>
        <span className="font-mono text-micro text-slate-500">
          {t("dialog.rootsHint", { count: items.length })}
        </span>
      </div>
      <p className="mt-2 text-meta leading-relaxed text-slate-400">{t("set.trustedRootsDesc")}</p>

      {serverReadonly ? (
        <p className="mt-3 rounded-lg border border-amber/30 bg-amber/[0.07] px-3 py-2 text-meta text-amber">
          {t("set.trustedRootsServerMode")}
        </p>
      ) : null}

      <div className="mt-3.5 space-y-2">
        {items.length ? (
          items.map((root) => (
            <div
              key={root.path}
              className="flex items-center gap-3 rounded-lg border border-line bg-[var(--surface-sunken)] px-3.5 py-2.5"
            >
              <Folder className="h-4 w-4 shrink-0 text-accent/70" />
              <div className="min-w-0 flex-1">
                <div className="truncate font-mono text-meta text-slate-200">{root.path}</div>
              </div>
              <span
                className={cn(
                  "shrink-0 rounded-md border px-2 py-0.5 font-mono text-micro",
                  root.source === "trusted"
                    ? "border-mint/30 bg-mint/10 text-mint"
                    : "border-line bg-[var(--surface-hover)] text-slate-400",
                )}
              >
                {sourceLabel(root.source)}
              </span>
              {root.removable && !serverReadonly ? (
                <button
                  type="button"
                  aria-label={t("set.rootRemoveAction", { path: root.path })}
                  disabled={removeRoot.isPending}
                  onClick={() => removeRoot.mutate(root.path)}
                  className="cursor-pointer rounded-md p-1.5 text-slate-400 transition-colors hover:bg-rose/10 hover:text-rose disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              ) : (
                <span
                  title={t("set.rootReadonlyHint")}
                  className="inline-flex items-center gap-1 px-1 text-micro text-slate-500"
                >
                  <Lock className="h-3 w-3" />
                </span>
              )}
            </div>
          ))
        ) : (
          <div className="rounded-lg border border-dashed border-line bg-[var(--surface-sunken)] px-3.5 py-3 text-meta text-slate-500">
            {t("set.trustedRootsEmpty")}
          </div>
        )}
      </div>

      {!serverReadonly ? (
        <form onSubmit={handleAdd} className="mt-3.5 flex flex-col gap-2 sm:flex-row">
          <Input
            value={newPath}
            onChange={(event) => setNewPath(event.target.value)}
            placeholder={t("set.trustedRootsPlaceholder")}
            spellCheck={false}
            className="flex-1 font-mono text-meta"
          />
          <Button
            type="submit"
            size="sm"
            variant="secondary"
            loading={addRoot.isPending}
            disabled={!newPath.trim() || addRoot.isPending}
          >
            <FolderPlus className="h-3.5 w-3.5" />
            {addRoot.isPending ? t("set.trustedRootsAdding") : t("set.trustedRootsAdd")}
          </Button>
        </form>
      ) : null}

      {error ? (
        <div className="mt-2.5 rounded-lg border border-rose/25 bg-rose/[0.06] px-3 py-2 text-meta text-rose/90">
          {error}
        </div>
      ) : null}
    </section>
  );
}
