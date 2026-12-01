import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Check,
  ChevronRight,
  Folder,
  FolderGit2,
  FolderOpen,
  GitBranch,
  HardDrive,
  Loader2,
  Plus,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Label } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { cn } from "@/lib/utils";

type Tab = "local" | "git";

const EXAMPLES = [
  { label: "spring-petclinic", url: "https://github.com/spring-projects/spring-petclinic.git" },
  { label: "fastapi", url: "https://github.com/fastapi/fastapi.git" },
  { label: "flask", url: "https://github.com/pallets/flask.git" },
];

export function AddWorkspaceDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { t } = useI18n();
  const [tab, setTab] = useState<Tab>("local");
  const [name, setName] = useState("");
  const [browsePath, setBrowsePath] = useState("");
  const [gitUrl, setGitUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setTab("local");
    setName("");
    setBrowsePath("");
    setGitUrl("");
    setBranch("");
    setError(null);
  }, [open]);

  const roots = useQuery({
    queryKey: ["fs-roots"],
    queryFn: api.fsRoots,
    enabled: open,
  });

  const listing = useQuery({
    queryKey: ["fs-list", browsePath],
    queryFn: () => api.fsList(browsePath || undefined),
    enabled: open && tab === "local",
  });

  const create = useMutation({
    mutationFn: async () => {
      const workspace =
        tab === "local"
          ? await api.createLocalWorkspace({
              path: listing.data?.path ?? "",
              name: name.trim() || undefined,
            })
          : await api.cloneWorkspace({
              git_url: gitUrl.trim(),
              branch: branch.trim() || undefined,
              name: name.trim() || undefined,
            });

      let indexed = true;
      try {
        await api.startIndex(workspace.id);
      } catch {
        indexed = false;
      }
      return { workspace, indexed };
    },
    onSuccess: ({ workspace, indexed }) => {
      queryClient.setQueryData<Workspace[]>(["workspaces"], (prev) =>
        prev
          ? [workspace, ...prev.filter((item) => item.id !== workspace.id)]
          : [workspace],
      );
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["overview"] });
      toast.success(t("dialog.toastConnected", { name: workspace.name }), {
        description: indexed ? t("dialog.toastQueued") : t("dialog.toastIndexFailed"),
      });
      onOpenChange(false);
      navigate(`/w/${workspace.id}/code`);
    },
    onError: (mutationError: Error) => {
      setError(mutationError.message);
      toast.error(t("dialog.toastFailed"), { description: mutationError.message });
    },
  });

  const currentPath = listing.data?.path ?? browsePath;
  const parent = listing.data?.parent ?? null;
  const canSubmit =
    tab === "local" ? Boolean(currentPath) : gitUrl.trim().startsWith("https://");

  return (
    <Modal
      open={open}
      onOpenChange={(value) => {
        if (!create.isPending) onOpenChange(value);
      }}
      title={t("dialog.title")}
      description={t("dialog.desc")}
      className="max-w-2xl"
      footer={
        <>
          <Button variant="ghost" disabled={create.isPending} onClick={() => onOpenChange(false)}>
            {t("common.cancel")}
          </Button>
          <Button
            variant="primary"
            disabled={!canSubmit || create.isPending}
            onClick={() => {
              setError(null);
              create.mutate();
            }}
          >
            {create.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : tab === "local" ? (
              <Plus className="h-3.5 w-3.5" />
            ) : (
              <FolderGit2 className="h-3.5 w-3.5" />
            )}
            {create.isPending
              ? t("dialog.creating")
              : tab === "local"
                ? t("dialog.connect")
                : t("dialog.cloning")}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-1 rounded-xl border border-line bg-ink-950/60 p-1">
          {[
            { key: "local" as Tab, label: t("dialog.local"), icon: HardDrive },
            { key: "git" as Tab, label: t("dialog.git"), icon: GitBranch },
          ].map((item) => (
            <button
              key={item.key}
              type="button"
              disabled={create.isPending}
              onClick={() => {
                setTab(item.key);
                setError(null);
              }}
              className={cn(
                "flex cursor-pointer items-center justify-center gap-1.5 rounded-lg py-1.5 text-ui font-medium transition",
                tab === item.key
                  ? "bg-accent/15 text-accent-soft shadow-xs"
                  : "text-slate-400 hover:text-slate-200",
              )}
            >
              <item.icon className="h-3.5 w-3.5" />
              {item.label}
            </button>
          ))}
        </div>

        {tab === "local" ? (
          <div className="space-y-3">
            <div>
              <Label hint={t("dialog.rootsHint", { count: roots.data?.length ?? 0 })}>
                {t("dialog.roots")}
              </Label>
              <div className="flex flex-wrap gap-1.5">
                {(roots.data ?? []).map((root) => (
                  <button
                    key={root.path}
                    type="button"
                    onClick={() => setBrowsePath(root.path)}
                    className={cn(
                      "inline-flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1 font-mono text-micro transition",
                      currentPath.startsWith(root.path)
                        ? "border-accent/45 bg-accent/[0.1] text-accent-soft"
                        : "border-line bg-ink-950/40 text-slate-300 hover:border-line-strong",
                    )}
                  >
                    <Folder className="h-3 w-3" />
                    {root.label}
                  </button>
                ))}
                {!roots.isLoading && !roots.data?.length ? (
                  <span className="text-meta text-slate-600">{t("dialog.noRoots")}</span>
                ) : null}
              </div>
            </div>

            <div className="overflow-hidden rounded-xl border border-line">
              <div className="flex items-center gap-2 border-b border-line bg-white/[0.02] px-2.5 py-2">
                <button
                  type="button"
                  disabled={!parent}
                  onClick={() => setBrowsePath(parent ?? "")}
                  className="cursor-pointer rounded-md p-1 text-slate-400 transition hover:bg-white/[0.06] hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-30"
                >
                  <ArrowLeft className="h-3.5 w-3.5" />
                </button>
                <div className="min-w-0 flex-1 truncate rounded-md bg-ink-950/50 px-2 py-1 font-mono text-micro text-slate-400">
                  {listing.isLoading
                    ? t("dialog.reading")
                    : currentPath || t("dialog.choose")}
                </div>
                {listing.isFetching && !listing.isLoading ? (
                  <Spinner className="h-3 w-3 text-slate-500" />
                ) : null}
              </div>

              <div className="h-56 overflow-y-auto bg-ink-950/25">
                {listing.isLoading ? (
                  <div className="flex h-full items-center justify-center gap-2 text-meta text-slate-500">
                    <Spinner className="h-3.5 w-3.5" />
                    {t("dialog.reading")}
                  </div>
                ) : listing.isError ? (
                  <div className="flex h-full items-center justify-center px-4 text-center text-meta text-rose/80">
                    {listing.error instanceof Error ? listing.error.message : t("dialog.unreadable")}
                  </div>
                ) : listing.data?.entries.length ? (
                  <div className="divide-y divide-line/60">
                    {listing.data.entries.map((entry) => (
                      <button
                        key={entry.path}
                        type="button"
                        onClick={() => setBrowsePath(entry.path)}
                        className="group flex w-full cursor-pointer items-center gap-2.5 px-3 py-2 text-left transition hover:bg-white/[0.04]"
                      >
                        {browsePath === "" ? (
                          <HardDrive className="h-3.5 w-3.5 text-slate-500" />
                        ) : (
                          <Folder className="h-3.5 w-3.5 text-accent/50" />
                        )}
                        <span className="min-w-0 flex-1 truncate font-mono text-meta text-slate-300">
                          {entry.name}
                        </span>
                        {entry.has_children ? (
                          <ChevronRight className="h-3.5 w-3.5 text-slate-700 transition group-hover:text-slate-400" />
                        ) : null}
                      </button>
                    ))}
                  </div>
                ) : (
                  <div className="flex h-full flex-col items-center justify-center gap-1.5 text-center">
                    <FolderOpen className="h-6 w-6 text-slate-700" />
                    <span className="text-meta text-slate-500">{t("dialog.noSubdirs")}</span>
                    {currentPath ? (
                      <span className="text-micro text-slate-600">{t("dialog.useCurrent")}</span>
                    ) : null}
                  </div>
                )}
              </div>

              <div className="flex items-center gap-2 border-t border-line bg-white/[0.02] px-2.5 py-2">
                <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-500">
                  {currentPath || t("dialog.noSelection")}
                </span>
                <span className="inline-flex items-center gap-1 text-micro text-mint">
                  <Check className="h-3 w-3" />
                  {t("dialog.useAsRoot")}
                </span>
              </div>
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            <div>
              <Label hint={t("dialog.repoHint")}>{t("dialog.repoUrl")}</Label>
              <Input
                autoFocus
                value={gitUrl}
                onChange={(event) => setGitUrl(event.target.value)}
                placeholder="https://github.com/spring-projects/spring-petclinic.git"
                spellCheck={false}
              />
              <p className="mt-1.5 text-micro leading-relaxed text-slate-600">
                {t("dialog.repoNote")}
              </p>
            </div>
            <div>
              <Label hint={t("common.optional")}>{t("dialog.branch")}</Label>
              <Input
                value={branch}
                onChange={(event) => setBranch(event.target.value)}
                placeholder="main"
                spellCheck={false}
              />
            </div>
            <div className="flex flex-wrap gap-1.5">
              {EXAMPLES.map((example) => (
                <button
                  key={example.url}
                  type="button"
                  onClick={() => setGitUrl(example.url)}
                  className="cursor-pointer rounded-lg border border-line bg-ink-950/50 px-2.5 py-1 font-mono text-micro text-slate-400 transition hover:border-accent/40 hover:text-accent-soft"
                >
                  {example.label}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-2 rounded-lg border border-line bg-ink-950/40 px-2.5 py-2">
              <GitBranch className="h-3.5 w-3.5 text-slate-600" />
              <span className="font-mono text-micro text-slate-600">
                git clone --depth 1 {branch.trim() ? `--branch ${branch.trim()}` : ""}
              </span>
            </div>
          </div>
        )}

        <div>
          <Label hint={t("common.optional")}>{t("dialog.name")}</Label>
          <Input
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder={t("dialog.namePlaceholder")}
          />
        </div>

        {error ? (
          <div className="rounded-lg border border-rose/25 bg-rose/[0.06] px-3 py-2 text-meta leading-relaxed text-rose/90">
            {error}
          </div>
        ) : null}
      </div>
    </Modal>
  );
}

export default AddWorkspaceDialog;
