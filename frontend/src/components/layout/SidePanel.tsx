import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronRight,
  Copy,
  FileCode2,
  FlaskConical,
  Folder,
  FolderOpen,
  GitBranch,
  Plus,
  Search as SearchIcon,
  Trash2,
  Workflow,
} from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { FileTree } from "@/components/code/FileTree";
import { SymbolPane } from "@/components/code/SymbolPane";
import { DocsView } from "@/features/docs/DocsView";
import { StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Field";
import { PaneHeader } from "@/components/ui/PaneHeader";
import { PageLoading, Spinner } from "@/components/ui/Spinner";
import type { SideView } from "@/components/layout/ActivityBar";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { GitChange, Workspace, Worktree } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";

export function SidePanel({
  workspace,
  view,
  width,
}: {
  workspace?: Workspace;
  view: SideView;
  width: number;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const workspaceId = workspace?.id;
  const params = new URLSearchParams(location.search);
  const activePath = params.get("path") ?? undefined;
  const [explorerTab, setExplorerTab] = useState<"files" | "outline">("files");

  const openFile = (path: string, line?: number) => {
    if (!workspaceId) return;
    const query = line ? `?path=${encodeURIComponent(path)}&line=${line}` : `?path=${encodeURIComponent(path)}`;
    navigate(`/w/${workspaceId}/code${query}`);
  };

  const openDiff = (path: string, base?: string) => {
    if (!workspaceId) return;
    const query = `?path=${encodeURIComponent(path)}&diff=1${
      base ? `&base=${encodeURIComponent(base)}` : ""
    }`;
    navigate(`/w/${workspaceId}/code${query}`);
  };

  return (
    <aside
      className="flex min-h-0 shrink-0 flex-col overflow-hidden rounded-xl border border-line bg-ink-900/30"
      style={{ width }}
    >
      <PaneHeader
        title={
          view === "explorer"
            ? undefined
            : t(
                view === "search"
                  ? "search.title"
                  : view === "docs"
                    ? "nav.docs"
                    : view === "scm"
                      ? "nav.sourceControl"
                      : view === "tests"
                        ? "nav.tests"
                        : "nav.runs",
              )
        }
        tabs={
          view === "explorer"
            ? {
                value: explorerTab,
                ariaLabel: t("nav.explorer"),
                options: [
                  { value: "files", label: t("panel.files") },
                  { value: "outline", label: t("ex.outline") },
                ],
                onChange: (value) =>
                  setExplorerTab(value === "outline" ? "outline" : "files"),
              }
            : undefined
        }
      />

      <div className="min-h-0 flex-1 overflow-hidden">
        {!workspaceId ? (
          <p className="px-3 py-4 text-meta text-slate-600">{t("panel.noWorkspace")}</p>
        ) : view === "explorer" ? (
          explorerTab === "outline" ? (
            <SymbolPane
              workspaceId={workspaceId}
              path={activePath}
              hasIndex={Boolean(workspace?.active_index_job_id)}
              onOpen={openFile}
            />
          ) : (
            <div className="h-full overflow-y-auto py-1">
              <FileTree workspaceId={workspaceId} activePath={activePath} onOpen={openFile} />
            </div>
          )
        ) : view === "search" ? (
          <SearchView workspaceId={workspaceId} onOpen={openFile} />
        ) : view === "docs" ? (
          <DocsView workspaceId={workspaceId} />
        ) : view === "scm" ? (
          <ScmView workspaceId={workspaceId} onOpen={openFile} onOpenDiff={openDiff} />
        ) : view === "tests" ? (
          <TestsView workspaceId={workspaceId} />
        ) : (
          <RunsView workspaceId={workspaceId} />
        )}
      </div>
    </aside>
  );
}

function SearchView({
  workspaceId,
  onOpen,
}: {
  workspaceId: string;
  onOpen: (path: string, line?: number) => void;
}) {
  const { t } = useI18n();
  const [term, setTerm] = useState("");
  const [debounced, setDebounced] = useState("");

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(term.trim()), 260);
    return () => clearTimeout(timer);
  }, [term]);

  const results = useQuery({
    queryKey: ["side-search", workspaceId, debounced],
    queryFn: () => api.searchCode(workspaceId, debounced, 20),
    enabled: debounced.length > 1,
  });

  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-line p-2">
        <div className="relative">
          <SearchIcon className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-600" />
          <Input
            value={term}
            onChange={(event) => setTerm(event.target.value)}
            placeholder={t("ex.searchKb")}
            className="h-8 pl-8 text-meta"
          />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-1">
        {results.isFetching ? (
          <div className="flex items-center gap-2 px-2 py-3 text-micro text-slate-500">
            <Spinner className="h-3 w-3" /> {t("ex.retrieving")}
          </div>
        ) : debounced.length > 1 && !results.data?.length ? (
          <p className="px-2 py-3 text-micro text-slate-600">{t("ex.noHits")}</p>
        ) : null}
        {(results.data ?? []).map((hit) => (
          <button
            key={hit.chunk_id}
            type="button"
            onClick={() => onOpen(hit.path, hit.start_line)}
            className="group mb-0.5 w-full rounded-md px-2 py-1.5 text-left transition hover:bg-white/[0.04]"
          >
            <div className="flex items-center gap-1.5">
              <FileCode2 className="h-3 w-3 shrink-0 text-accent/60" />
              <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-300">
                {hit.path}:{hit.start_line}
              </span>
              <ChevronRight className="h-3 w-3 shrink-0 text-slate-600 opacity-0 transition group-hover:opacity-100" />
            </div>
            {hit.symbol_name ? (
              <div className="truncate font-mono text-tiny text-slate-600">{hit.symbol_name}</div>
            ) : null}
          </button>
        ))}
      </div>
    </div>
  );
}

function TestsView({ workspaceId }: { workspaceId: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const tests = useQuery({
    queryKey: ["side-tests", workspaceId],
    queryFn: () => api.listTests(workspaceId),
    refetchInterval: 5000,
  });

  if (tests.isLoading) return <PageLoading label={t("common.loading")} />;

  return (
    <div className="h-full overflow-y-auto p-1">
      {(tests.data ?? []).length ? (
        (tests.data ?? []).map((run) => (
          <button
            key={run.id}
            type="button"
            onClick={() => navigate(`/w/${workspaceId}/tests`)}
            className="mb-0.5 flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left transition hover:bg-white/[0.04]"
          >
            <StatusBadge status={run.status} />
            <span className="min-w-0 flex-1">
              <span className="block truncate font-mono text-micro text-slate-300">
                {run.command || t("nav.tests")}
              </span>
              <span className="mt-0.5 flex items-center gap-1.5 font-mono text-tiny text-slate-600">
                <FlaskConical className="h-2.5 w-2.5" />
                {timeAgo(run.created_at)}
                {run.summary?.passed ? ` · ${run.summary.passed} passed` : ""}
              </span>
            </span>
          </button>
        ))
      ) : (
        <p className="px-2 py-3 text-micro text-slate-600">{t("panel.noTests")}</p>
      )}
    </div>
  );
}

function RunsView({ workspaceId }: { workspaceId: string }) {
  const navigate = useNavigate();

  return (
    <div className="h-full overflow-y-auto p-3 space-y-4">
      <div className="rounded-xl border border-accent/20 bg-accent/[0.04] p-3 space-y-2">
        <div className="flex items-center gap-1.5 font-semibold text-meta text-slate-200">
          <Workflow className="h-4 w-4 text-accent" />
          <span>智能体与沙箱工作台</span>
        </div>
        <p className="text-micro text-slate-400 leading-relaxed">
          CodeHive 采用基于 Chat 对话的流式多智能体与执行沙箱体系，保障代码研发的高效与安全。
        </p>
      </div>

      <div className="space-y-2.5">
        <div className="rounded-lg border border-line bg-ink-950/60 p-2.5 space-y-1">
          <div className="flex items-center gap-1.5 text-tiny font-semibold text-purple-400">
            <span className="h-1.5 w-1.5 rounded-full bg-purple-400" />
            <span>多智能体并发 (Subagents)</span>
          </div>
          <p className="text-micro text-slate-400">
            Explorer 探索架构、Locator 精确定位、Verifier 校验方案，在独立上下文并行分析。
          </p>
        </div>

        <div className="rounded-lg border border-line bg-ink-950/60 p-2.5 space-y-1">
          <div className="flex items-center gap-1.5 text-tiny font-semibold text-emerald-400">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
            <span>受限测试沙箱 (TestSandbox)</span>
          </div>
          <p className="text-micro text-slate-400">
            使用独立子进程执行自动化测试，避免代码改动破坏既有逻辑。
          </p>
        </div>

        <div className="rounded-lg border border-line bg-ink-950/60 p-2.5 space-y-1">
          <div className="flex items-center gap-1.5 text-tiny font-semibold text-accent-soft">
            <span className="h-1.5 w-1.5 rounded-full bg-accent-soft" />
            <span>补丁门禁与落盘 (ApplyGate)</span>
          </div>
          <p className="text-micro text-slate-400">
            内存补丁预览，用户审批后原子落盘并支持安全回滚。
          </p>
        </div>
      </div>

      <Button
        variant="primary"
        size="sm"
        className="w-full"
        onClick={() => navigate(`/w/${workspaceId}/code`)}
      >
        进入 AI 助手对话
      </Button>
    </div>
  );
}

interface ChangeTreeNode {
  name: string;
  path: string;
  children: Map<string, ChangeTreeNode>;
  change?: GitChange;
}

function buildChangeTree(changes: GitChange[]): ChangeTreeNode {
  const root: ChangeTreeNode = { name: "", path: "", children: new Map() };
  for (const change of changes) {
    const parts = change.path.split("/").filter(Boolean);
    let node = root;
    let current = "";
    parts.forEach((part, index) => {
      current = current ? `${current}/${part}` : part;
      let child = node.children.get(part);
      if (!child) {
        child = { name: part, path: current, children: new Map() };
        node.children.set(part, child);
      }
      node = child;
      if (index === parts.length - 1) node.change = change;
    });
  }
  return root;
}

function ScmChangeRow({
  change,
  label,
  statusText,
  level = 0,
  base,
  onOpen,
  onOpenDiff,
}: {
  change: GitChange;
  label: string;
  statusText: (status: string) => string;
  level?: number;
  base: string;
  onOpen: (path: string) => void;
  onOpenDiff: (path: string, base?: string) => void;
}) {
  const { t } = useI18n();
  const additions = change.additions ?? 0;
  const deletions = change.deletions ?? 0;
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onOpenDiff(change.path, base || undefined)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onOpenDiff(change.path, base || undefined);
        }
      }}
      title={t("scm.viewDiff")}
      className="group mb-0.5 flex w-full cursor-pointer items-center gap-2 rounded-md py-1 pr-1.5 text-left transition hover:bg-white/[0.04]"
      style={{ paddingLeft: `${6 + level * 12}px` }}
    >
      <span
        title={`${change.status} · ${statusText(change.status)}`}
        className={cn(
          "w-4 shrink-0 text-center font-mono text-tiny",
          change.status.includes("D")
            ? "text-rose"
            : change.status.includes("A")
              ? "text-mint"
              : "text-amber",
        )}
      >
        {change.status}
      </span>
      <span
        className="min-w-0 flex-1 truncate font-mono text-micro text-slate-300"
        title={change.old_path ? `${change.old_path} → ${change.path}` : change.path}
      >
        {label}
      </span>
      {additions || deletions ? (
        <span className="flex shrink-0 items-center gap-1 font-mono text-tiny">
          <span className="text-mint">+{additions}</span>
          <span className="text-rose">-{deletions}</span>
        </span>
      ) : null}
      <button
        type="button"
        aria-label={t("scm.openFile")}
        title={t("scm.openFile")}
        disabled={change.status.includes("D")}
        onClick={(event) => {
          event.stopPropagation();
          onOpen(change.path);
        }}
        className={cn(
          "shrink-0 rounded p-0.5 text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100 disabled:cursor-not-allowed disabled:opacity-0",
          !additions && !deletions && "ml-auto",
        )}
      >
        <FileCode2 className="h-3 w-3" />
      </button>
    </div>
  );
}

function ScmChangeTree({
  node,
  level,
  statusText,
  base,
  onOpen,
  onOpenDiff,
}: {
  node: ChangeTreeNode;
  level: number;
  statusText: (status: string) => string;
  base: string;
  onOpen: (path: string) => void;
  onOpenDiff: (path: string, base?: string) => void;
}) {
  const children = [...node.children.values()].sort((a, b) => {
    const aDir = a.change ? 1 : 0;
    const bDir = b.change ? 1 : 0;
    return aDir - bDir || a.name.localeCompare(b.name);
  });
  return (
    <>
      {children.map((child) =>
        child.change ? (
          <ScmChangeRow
            key={child.path}
            change={child.change}
            label={child.name}
            statusText={statusText}
            level={level}
            base={base}
            onOpen={onOpen}
            onOpenDiff={onOpenDiff}
          />
        ) : (
          <div key={child.path}>
            <div
              className="flex items-center gap-1.5 py-0.5 font-mono text-tiny text-slate-500"
              style={{ paddingLeft: `${6 + level * 12}px` }}
            >
              <Folder className="h-3 w-3 shrink-0 text-accent/60" />
              <span className="truncate">{child.name}</span>
            </div>
            <ScmChangeTree
              node={child}
              level={level + 1}
              statusText={statusText}
              base={base}
              onOpen={onOpen}
              onOpenDiff={onOpenDiff}
            />
          </div>
        ),
      )}
    </>
  );
}

export function ScmView({
  workspaceId,
  onOpen,
  onOpenDiff,
}: {
  workspaceId: string;
  onOpen: (path: string, line?: number) => void;
  onOpenDiff: (path: string, base?: string) => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [base, setBase] = useState("");
  const [layout, setLayout] = useState<"list" | "tree">("list");
  const [creatingWorktree, setCreatingWorktree] = useState(false);
  const [worktreeName, setWorktreeName] = useState("");
  const git = useQuery({
    queryKey: base ? ["git", workspaceId, base] : ["git", workspaceId],
    queryFn: () => api.gitStatus(workspaceId, base || undefined),
    refetchInterval: 15_000,
  });
  const worktrees = useQuery({
    queryKey: ["worktrees", workspaceId],
    queryFn: () => api.worktrees(workspaceId),
    refetchInterval: 15_000,
  });
  const createWorktree = useMutation({
    mutationFn: (name: string) => api.createWorktree(workspaceId, { name }),
    onSuccess: () => {
      toast.success(t("scm.worktreeCreated"));
      setCreatingWorktree(false);
      setWorktreeName("");
      queryClient.invalidateQueries({ queryKey: ["worktrees", workspaceId] });
    },
    onError: (error: Error) =>
      toast.error(t("scm.worktreeFailed"), { description: error.message }),
  });
  const removeWorktree = useMutation({
    mutationFn: (path: string) => api.removeWorktree(workspaceId, path, true),
    onSuccess: () => {
      toast.success(t("scm.worktreeRemoved"));
      queryClient.invalidateQueries({ queryKey: ["worktrees", workspaceId] });
    },
    onError: (error: Error) =>
      toast.error(t("scm.worktreeFailed"), { description: error.message }),
  });
  const openWorktree = useMutation({
    mutationFn: async (worktree: Worktree) => {
      const workspace = await api.openWorktree(workspaceId, worktree.path);
      if (!workspace.active_index_job_id) {
        try {
          await api.startIndex(workspace.id);
        } catch {
          /* 索引可以稍后手动建立 */
        }
      }
      return workspace;
    },
    onSuccess: (workspace) => {
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      toast.success(t("scm.worktreeOpened", { name: workspace.name }));
      navigate(`/w/${workspace.id}/code`);
    },
    onError: (error: Error) =>
      toast.error(t("scm.worktreeFailed"), { description: error.message }),
  });
  const copyWorktreePath = async (path: string) => {
    try {
      await navigator.clipboard.writeText(path);
      toast.success(t("scm.worktreeCopied"));
    } catch {
      toast.error(t("scm.worktreeFailed"));
    }
  };

  const statusText = (status: string) => {
    const key = status.trim() || "??";
    if (key === "??") return t("scm.status.untracked");
    if (key.includes("U") || key === "AA" || key === "DD") return t("scm.status.conflict");
    if (key[0] === "A") return t("scm.status.added");
    if (key[0] === "D") return t("scm.status.deleted");
    if (key[0] === "R" || key[0] === "C") return t("scm.status.renamed");
    return t("scm.status.modified");
  };

  if (git.isLoading) return <PageLoading label={t("common.loading")} />;
  const data = git.data;
  if (!data?.available) {
    return <p className="px-3 py-4 text-meta text-slate-600">{t("scm.unavailable")}</p>;
  }
  const tree = buildChangeTree(data.changes);

  return (
    <div className="h-full overflow-y-auto p-2">
      <div className="flex items-center gap-1.5 px-1 pb-2 font-mono text-micro text-slate-400">
        <GitBranch className="h-3 w-3" />
        <span className="truncate">{data.branch || "—"}</span>
        <span className="ml-auto shrink-0 text-slate-600">
          {t("scm.changes", { count: data.changes.length })}
        </span>
      </div>

      <div className="mb-1 flex items-center gap-1 px-1">
        <select
          value={base}
          onChange={(event) => setBase(event.target.value)}
          aria-label={t("scm.base")}
          className="h-6 max-w-[112px] rounded border border-line bg-ink-950/40 px-1 font-mono text-tiny text-slate-400 outline-none"
        >
          <option value="">{t("scm.baseWorking")}</option>
          <option value="HEAD">HEAD</option>
          <option value="origin/HEAD">{t("scm.baseRemote")}</option>
        </select>
        <div className="ml-auto flex items-center rounded border border-line bg-ink-950/40 p-0.5 font-mono text-tiny">
          <button
            type="button"
            aria-pressed={layout === "list"}
            onClick={() => setLayout("list")}
            className={cn(
              "rounded px-1.5 py-0.5 transition",
              layout === "list"
                ? "bg-white/[0.08] text-slate-200"
                : "text-slate-500 hover:text-slate-300",
            )}
          >
            {t("scm.viewList")}
          </button>
          <button
            type="button"
            aria-pressed={layout === "tree"}
            onClick={() => setLayout("tree")}
            className={cn(
              "rounded px-1.5 py-0.5 transition",
              layout === "tree"
                ? "bg-white/[0.08] text-slate-200"
                : "text-slate-500 hover:text-slate-300",
            )}
          >
            {t("scm.viewTree")}
          </button>
        </div>
      </div>

      {data.error ? (
        <p className="px-1 pb-2 font-mono text-tiny text-rose">{data.error}</p>
      ) : null}

      {data.changes.length ? (
        <p className="px-1 pb-1.5 font-mono text-tiny text-slate-600">{t("scm.legend")}</p>
      ) : null}

      {layout === "list"
        ? data.changes.map((change) => (
            <ScmChangeRow
              key={`${change.status}-${change.path}`}
              change={change}
              label={change.path}
              statusText={statusText}
              base={base}
              onOpen={onOpen}
              onOpenDiff={onOpenDiff}
            />
          ))
        : (
            <ScmChangeTree
              node={tree}
              level={0}
              statusText={statusText}
              base={base}
              onOpen={onOpen}
              onOpenDiff={onOpenDiff}
            />
          )}

      {!data.changes.length ? (
        <p className="px-1.5 py-2 text-micro text-slate-600">
          {base ? t("scm.cleanVs", { base }) : t("scm.clean")}
        </p>
      ) : null}

      <div className="mt-3 border-t border-line pt-2">
        <div className="flex items-center gap-1.5 px-1">
          <GitBranch className="h-3 w-3 text-accent/60" />
          <span className="mono-label">{t("scm.worktrees")}</span>
          <span className="font-mono text-tiny text-slate-600">
            {worktrees.data?.length ?? 0}
          </span>
          <button
            type="button"
            onClick={() => setCreatingWorktree((value) => !value)}
            title={t("scm.worktreeNew")}
            aria-label={t("scm.worktreeNew")}
            className="ml-auto rounded p-0.5 text-slate-600 transition hover:text-slate-200"
          >
            <Plus className="h-3 w-3" />
          </button>
        </div>

        {creatingWorktree ? (
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (worktreeName.trim()) createWorktree.mutate(worktreeName.trim());
            }}
            className="flex items-center gap-1 px-1 pt-1"
          >
            <Input
              autoFocus
              value={worktreeName}
              onChange={(event) => setWorktreeName(event.target.value)}
              placeholder={t("scm.worktreeName")}
              className="h-6 min-w-0 flex-1 text-tiny"
            />
            <Button
              type="submit"
              size="sm"
              variant="primary"
              loading={createWorktree.isPending}
              disabled={!worktreeName.trim()}
              className="h-6 px-2 text-tiny"
            >
              {t("scm.worktreeCreate")}
            </Button>
          </form>
        ) : null}

        {worktrees.isLoading ? (
          <div className="px-1 py-2">
            <Spinner />
          </div>
        ) : worktrees.data?.length ? (
          worktrees.data.map((worktree: Worktree) => (
            <div
              key={worktree.path}
              className="group flex items-start gap-1.5 rounded px-1 py-1 transition hover:bg-white/[0.03]"
            >
              <GitBranch className="mt-0.5 h-3 w-3 shrink-0 text-accent/60" />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1 font-mono text-tiny text-slate-300">
                  <span className="truncate">
                    {worktree.branch || t("scm.worktreeDetached")}
                  </span>
                  {worktree.primary ? (
                    <span className="shrink-0 rounded border border-line px-1 text-tiny text-slate-600">
                      {t("scm.worktreePrimary")}
                    </span>
                  ) : null}
                </div>
                <div
                  className="truncate font-mono text-tiny text-slate-600"
                  title={worktree.path}
                >
                  {worktree.path}
                </div>
              </div>
              {!worktree.primary ? (
                <button
                  type="button"
                  onClick={() => openWorktree.mutate(worktree)}
                  title={t("scm.worktreeOpen")}
                  aria-label={t("scm.worktreeOpen")}
                  className="rounded p-0.5 text-slate-600 opacity-0 transition hover:text-accent-soft focus-visible:opacity-100 group-hover:opacity-100"
                >
                  <FolderOpen className="h-3 w-3" />
                </button>
              ) : null}
              <button
                type="button"
                onClick={() => void copyWorktreePath(worktree.path)}
                title={t("scm.worktreeCopy")}
                aria-label={t("scm.worktreeCopy")}
                className="rounded p-0.5 text-slate-600 opacity-0 transition hover:text-slate-200 focus-visible:opacity-100 group-hover:opacity-100"
              >
                <Copy className="h-3 w-3" />
              </button>
              {!worktree.primary ? (
                <button
                  type="button"
                  onClick={() => {
                    const label = worktree.branch || worktree.name;
                    if (
                      window.confirm(
                        t("scm.worktreeRemoveConfirm", { name: label }),
                      )
                    ) {
                      removeWorktree.mutate(worktree.path);
                    }
                  }}
                  title={t("scm.worktreeRemove")}
                  aria-label={t("scm.worktreeRemove")}
                  className="rounded p-0.5 text-slate-600 opacity-0 transition hover:text-rose focus-visible:opacity-100 group-hover:opacity-100"
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              ) : null}
            </div>
          ))
        ) : (
          <p className="px-1.5 py-2 text-micro text-slate-600">
            {t("scm.worktreeEmpty")}
          </p>
        )}
      </div>

      <div className="mono-label mt-3 px-1 pb-1">{t("scm.commits")}</div>
      {data.commits.map((commit) => (
        <div key={commit.sha} className="flex items-start gap-2 px-1.5 py-1">
          <span className="shrink-0 font-mono text-tiny text-accent/70">{commit.sha}</span>
          <span className="min-w-0 flex-1 truncate text-micro text-slate-400">
            {commit.subject}
          </span>
        </div>
      ))}
    </div>
  );
}
