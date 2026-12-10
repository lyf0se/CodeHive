import { useEffect, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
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
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Label } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { ApiError, api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { cn } from "@/lib/utils";

type Tab = "local" | "git";

const EXAMPLES = [
  { label: "spring-petclinic", url: "https://github.com/spring-projects/spring-petclinic.git" },
  { label: "fastapi", url: "https://github.com/fastapi/fastapi.git" },
  { label: "flask", url: "https://github.com/pallets/flask.git" },
];

function isFilesystemRootPath(value: string): boolean {
  const trimmed = value.trim();
  return /^[A-Za-z]:[\\/]?$/.test(trimmed) || trimmed === "/";
}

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
  const [pathInput, setPathInput] = useState("");
  const [gitUrl, setGitUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [trustDialogOpen, setTrustDialogOpen] = useState(false);
  const [trustParent, setTrustParent] = useState(false);
  const [trustExec, setTrustExec] = useState(true);
  const [trustExecTouched, setTrustExecTouched] = useState(false);

  useEffect(() => {
    if (!open) return;
    setTab("local");
    setName("");
    setBrowsePath("");
    setPathInput("");
    setGitUrl("");
    setBranch("");
    setError(null);
    setTrustDialogOpen(false);
    setTrustParent(false);
    setTrustExec(true);
    setTrustExecTouched(false);
  }, [open]);

  // 本地模式下默认直接浏览本机磁盘与主目录；服务端模式下后端会自动安全降级为允许根目录。
  const listing = useQuery({
    queryKey: ["fs-list", browsePath, "all"],
    queryFn: () => api.fsList(browsePath || undefined, "all"),
    enabled: open && tab === "local",
    placeholderData: keepPreviousData,
  });

  const canBrowseAll = listing.data?.can_browse_all ?? false;

  useEffect(() => {
    if (listing.data) {
      setPathInput(listing.data.path);
    }
  }, [listing.data]);

  const create = useMutation({
    mutationFn: async (opts?: { trustRoot?: boolean; trustParent?: boolean }) => {
      const workspace =
        tab === "local"
          ? await api.createLocalWorkspace({
              path: listing.data?.path ?? browsePath,
              name: name.trim() || undefined,
              trust_root: opts?.trustRoot ?? false,
              trust_parent: opts?.trustParent ?? false,
            })
          : await api.cloneWorkspace({
              git_url: gitUrl.trim(),
              branch: branch.trim() || undefined,
              name: name.trim() || undefined,
            });

      let trustFailed = false;
      if (trustExec) {
        try {
          await api.setExecTrust(workspace.id, true);
        } catch {
          trustFailed = true;
        }
      }

      let indexed = true;
      try {
        await api.startIndex(workspace.id);
      } catch {
        indexed = false;
      }
      return { workspace, indexed, trustFailed };
    },
    onSuccess: ({ workspace, indexed, trustFailed }) => {
      queryClient.setQueryData<Workspace[]>(["workspaces"], (prev) =>
        prev
          ? [workspace, ...prev.filter((item) => item.id !== workspace.id)]
          : [workspace],
      );
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["overview"] });
      queryClient.invalidateQueries({ queryKey: ["fs-roots"] });
      queryClient.invalidateQueries({ queryKey: ["fs-list"] });
      queryClient.invalidateQueries({ queryKey: ["exec-trust", workspace.id] });
      queryClient.invalidateQueries({ queryKey: ["skills", workspace.id] });
      queryClient.invalidateQueries({ queryKey: ["mcp", workspace.id] });
      toast.success(t("dialog.toastConnected", { name: workspace.name }), {
        description: indexed ? t("dialog.toastQueued") : t("dialog.toastIndexFailed"),
      });
      if (trustFailed) {
        toast.warning(t("dialog.execTrustFailed"));
      }
      setTrustDialogOpen(false);
      onOpenChange(false);
      navigate(`/w/${workspace.id}/code`);
    },
    onError: (mutationError: Error) => {
      if (
        mutationError instanceof ApiError &&
        mutationError.code === "untrusted_workspace_root" &&
        canBrowseAll
      ) {
        setError(null);
        setTrustParent(false);
        setTrustDialogOpen(true);
        return;
      }
      setError(mutationError.message);
      setTrustDialogOpen(false);
      toast.error(t("dialog.toastFailed"), { description: mutationError.message });
    },
  });

  const currentPath = listing.data?.path ?? browsePath;
  const parent = listing.data?.parent ?? null;
  const isFsRoot = Boolean(listing.data?.is_fs_root);
  const isTrusted = listing.data?.trusted ?? true;
  const canNavigateUp = Boolean(parent) || Boolean(currentPath);
  const canTrustParent = Boolean(parent && !isFilesystemRootPath(parent));

  const canSubmit =
    tab === "local"
      ? Boolean(currentPath) && !isFsRoot && !listing.isError && !listing.isLoading
      : gitUrl.trim().startsWith("https://");

  const handleJumpPath = () => {
    setError(null);
    setBrowsePath(pathInput.trim());
  };

  const handleGoUp = () => {
    setError(null);
    if (parent) {
      setBrowsePath(parent);
      return;
    }
    if (currentPath) {
      setBrowsePath("");
    }
  };

  const handleConnect = () => {
    setError(null);
    if (tab === "local" && listing.data && listing.data.trusted === false) {
      setTrustParent(false);
      setTrustDialogOpen(true);
      return;
    }
    create.mutate({ trustRoot: false, trustParent: false });
  };

  return (
    <>
      <Modal
        open={open && !trustDialogOpen}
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
              onClick={handleConnect}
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
          <div className="grid grid-cols-2 gap-1 rounded-lg border border-line bg-[var(--surface-sunken)] p-1">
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
                  if (!trustExecTouched) {
                    setTrustExec(item.key === "local");
                  }
                }}
                className={cn(
                  "flex cursor-pointer items-center justify-center gap-1.5 rounded-lg py-1.5 text-ui font-medium transition-colors",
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
            <div className="overflow-hidden rounded-lg border border-line">
              <div className="flex items-center gap-2 border-b border-line bg-[var(--surface-sunken)] px-2.5 py-2">
                <button
                  type="button"
                  aria-label="上一级目录"
                  disabled={!canNavigateUp}
                  onClick={handleGoUp}
                  className="cursor-pointer rounded-md p-1 text-slate-400 transition-colors hover:bg-[var(--surface-active)] hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-30"
                >
                  <ArrowLeft className="h-3.5 w-3.5" />
                </button>

                {canBrowseAll ? (
                  <form
                    className="flex min-w-0 flex-1 items-center gap-1.5"
                    onSubmit={(event) => {
                      event.preventDefault();
                      handleJumpPath();
                    }}
                  >
                    <input
                      type="text"
                      value={pathInput}
                      onChange={(event) => setPathInput(event.target.value)}
                      placeholder={t("dialog.pathPlaceholder")}
                      spellCheck={false}
                      className="min-w-0 flex-1 rounded-md border border-transparent bg-[var(--surface-base)] px-2 py-1 font-mono text-micro text-slate-200 placeholder:text-slate-600 focus:border-accent/45 focus:outline-none"
                    />
                    <Button type="submit" size="sm" variant="ghost" className="h-6 px-2 text-micro">
                      {t("dialog.goPath")}
                    </Button>
                  </form>
                ) : (
                  <div className="min-w-0 flex-1 truncate rounded-md bg-[var(--surface-sunken)] px-2 py-1 font-mono text-micro text-slate-400">
                    {listing.isLoading
                      ? t("dialog.reading")
                      : currentPath || t("dialog.choose")}
                  </div>
                )}

                {listing.isFetching && !listing.isLoading ? (
                  <Spinner className="h-3 w-3 text-slate-500" />
                ) : null}
              </div>

              <div className="h-64 overflow-y-auto bg-[var(--surface-sunken)]">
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
                        onClick={() => {
                          setError(null);
                          setBrowsePath(entry.path);
                        }}
                        className="group flex w-full cursor-pointer items-center gap-2.5 px-3 py-2 text-left transition-colors hover:bg-[var(--surface-hover)]"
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
                          <ChevronRight className="h-3.5 w-3.5 text-slate-700 transition-colors group-hover:text-slate-400" />
                        ) : null}
                      </button>
                    ))}
                  </div>
                ) : (
                  <div className="flex h-full flex-col items-center justify-center gap-1.5 text-center">
                    <FolderOpen className="h-6 w-6 text-slate-700" />
                    <span className="text-meta text-slate-500">{t("dialog.noSubdirs")}</span>
                    {currentPath && !isFsRoot ? (
                      <span className="text-micro text-slate-600">{t("dialog.useCurrent")}</span>
                    ) : null}
                  </div>
                )}
              </div>

              <div className="flex items-center gap-2 border-t border-line bg-[var(--surface-sunken)] px-2.5 py-2">
                <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-500">
                  {currentPath || t("dialog.choose")}
                </span>
                {currentPath ? (
                  isFsRoot ? (
                    <span className="inline-flex items-center gap-1 text-micro text-rose/90">
                      <ShieldAlert className="h-3 w-3" />
                      {t("dialog.fsRootBlocked")}
                    </span>
                  ) : isTrusted ? (
                    <span className="inline-flex items-center gap-1 text-micro text-mint">
                      <Check className="h-3 w-3" />
                      {t("dialog.useAsRoot")}
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 text-micro text-amber">
                      <ShieldAlert className="h-3 w-3" />
                      {t("dialog.untrustedAsRoot")}
                    </span>
                  )
                ) : null}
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
                    className="cursor-pointer rounded-lg border border-line bg-[var(--surface-sunken)] px-2.5 py-1 font-mono text-micro text-slate-400 transition-colors hover:border-accent/40 hover:text-accent-soft"
                  >
                    {example.label}
                  </button>
                ))}
              </div>
              <div className="flex items-center gap-2 rounded-lg border border-line bg-[var(--surface-sunken)] px-2.5 py-2">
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

          <label
            data-testid="exec-trust-checkbox-card"
            className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-line bg-[var(--surface-sunken)] px-3 py-2.5 text-meta transition-colors hover:border-line-strong"
          >
            <input
              type="checkbox"
              data-testid="exec-trust-checkbox"
              checked={trustExec}
              onChange={(event) => {
                setTrustExec(event.target.checked);
                setTrustExecTouched(true);
              }}
              className="mt-0.5 h-3.5 w-3.5 shrink-0 rounded border-line bg-[var(--surface-base)] accent-accent"
            />
            <span className="min-w-0 flex-1">
              <span className="flex items-center gap-1.5 font-medium text-slate-200">
                {trustExec ? (
                  <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-mint" />
                ) : (
                  <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-amber" />
                )}
                <span>{t("dialog.execTrustTitle")}</span>
              </span>
              <span className="mt-0.5 block text-micro leading-relaxed text-slate-400">
                {t("dialog.execTrustDesc")}
              </span>
            </span>
          </label>

          {error ? (
            <div className="rounded-lg border border-rose/25 bg-rose/[0.06] px-3 py-2 text-meta leading-relaxed text-rose/90">
              {error}
            </div>
          ) : null}
        </div>
      </Modal>

      <Modal
        open={open && trustDialogOpen}
        onOpenChange={(value) => {
          if (!create.isPending) setTrustDialogOpen(value);
        }}
        title={t("dialog.trustTitle")}
        description={t("dialog.trustDesc")}
        className="max-w-lg"
        footer={
          <>
            <Button
              variant="ghost"
              disabled={create.isPending}
              onClick={() => setTrustDialogOpen(false)}
            >
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              disabled={create.isPending}
              onClick={() => create.mutate({ trustRoot: true, trustParent })}
            >
              {create.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Check className="h-3.5 w-3.5" />
              )}
              {create.isPending ? t("dialog.creating") : t("dialog.trustConfirm")}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="rounded-lg border border-amber/30 bg-amber/[0.07] px-3 py-2.5 font-mono text-micro text-slate-100 break-all">
            {currentPath}
          </div>
          <p className="text-meta leading-relaxed text-slate-400">{t("dialog.trustScopeNote")}</p>
          {canTrustParent && parent ? (
            <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-line bg-[var(--surface-sunken)] px-3 py-2.5 text-meta text-slate-300 transition-colors hover:border-line-strong">
              <input
                type="checkbox"
                checked={trustParent}
                onChange={(event) => setTrustParent(event.target.checked)}
                className="mt-0.5 h-3.5 w-3.5 rounded border-line bg-[var(--surface-base)] accent-accent"
              />
              <span className="min-w-0 flex-1 break-all leading-relaxed">
                {t("dialog.trustParentLabel", { parent })}
              </span>
            </label>
          ) : null}
        </div>
      </Modal>
    </>
  );
}

export default AddWorkspaceDialog;
