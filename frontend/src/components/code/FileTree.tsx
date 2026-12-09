import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Braces,
  ChevronRight,
  Coffee,
  FileCode2,
  FileText,
  Folder,
  FolderOpen,
  Loader2,
  Settings2,
} from "lucide-react";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { FileNode, GitChange } from "@/lib/types";
import { cn } from "@/lib/utils";

interface ChangeMaps {
  files: Map<string, string>;
  dirs: Map<string, string>;
}

function changeSeverity(status: string) {
  const key = status.trim() || "??";
  if (key.includes("U") || key === "AA" || key === "DD") return 3;
  if (key.startsWith("D")) return 2;
  if (key.startsWith("A") || key === "??") return 1;
  return 0;
}

/** 文件路径 → 状态；目录路径 → 子树内最高优先级的状态。 */
export function buildChangeMaps(changes: GitChange[]): ChangeMaps {
  const files = new Map<string, string>();
  const dirs = new Map<string, string>();
  for (const change of changes) {
    const status = change.status.trim() || "??";
    files.set(change.path, status);
    const parts = change.path.split("/");
    for (let index = 1; index < parts.length; index += 1) {
      const dir = parts.slice(0, index).join("/");
      const previous = dirs.get(dir);
      if (!previous || changeSeverity(status) > changeSeverity(previous)) {
        dirs.set(dir, status);
      }
    }
  }
  return { files, dirs };
}

function changeTextTone(status: string) {
  const key = status.trim() || "??";
  if (key.includes("U") || key === "AA" || key === "DD" || key.startsWith("D")) {
    return "text-rose";
  }
  if (key.startsWith("A") || key === "??") return "text-mint";
  return "text-amber";
}

function changeDotTone(status: string) {
  const key = status.trim() || "??";
  if (key.includes("U") || key === "AA" || key === "DD" || key.startsWith("D")) {
    return "bg-rose";
  }
  if (key.startsWith("A") || key === "??") return "bg-mint";
  return "bg-amber";
}

function iconFor(node: FileNode, open: boolean) {
  if (node.type === "dir") {
    return open ? (
      <FolderOpen className="h-3.5 w-3.5 text-accent/70" />
    ) : (
      <Folder className="h-3.5 w-3.5 text-accent/50" />
    );
  }
  const extension = node.name.split(".").pop()?.toLowerCase();
  if (extension === "py") return <FileCode2 className="h-3.5 w-3.5 text-cyan-400/85" />;
  if (["ts", "tsx"].includes(extension ?? ""))
    return <FileCode2 className="h-3.5 w-3.5 text-accent/85" />;
  if (["js", "jsx", "mjs"].includes(extension ?? ""))
    return <FileCode2 className="h-3.5 w-3.5 text-amber/85" />;
  if (extension === "java") return <Coffee className="h-3.5 w-3.5 text-amber/85" />;
  if (extension === "json") return <Braces className="h-3.5 w-3.5 text-violet/80" />;
  if (["md", "mdx", "txt"].includes(extension ?? ""))
    return <FileText className="h-3.5 w-3.5 text-slate-400" />;
  if (["xml", "yml", "yaml", "toml", "css"].includes(extension ?? ""))
    return <Settings2 className="h-3.5 w-3.5 text-slate-400" />;
  return <FileCode2 className="h-3.5 w-3.5 text-slate-500" />;
}

export function FileTree({
  workspaceId,
  activePath,
  onOpen,
}: {
  workspaceId: string;
  activePath?: string;
  onOpen: (path: string) => void;
}) {
  const { t } = useI18n();
  const root = useQuery({
    queryKey: ["tree", workspaceId, ""],
    queryFn: () => api.tree(workspaceId, "", 1),
  });
  const git = useQuery({
    queryKey: ["git", workspaceId],
    queryFn: () => api.gitStatus(workspaceId),
    staleTime: 15_000,
    refetchInterval: 15_000,
  });
  const changes = useMemo(
    () => buildChangeMaps(git.data?.available ? git.data.changes : []),
    [git.data],
  );

  if (root.isLoading) {
    return (
      <div className="flex items-center gap-2 px-3 py-4 text-meta text-slate-500">
        <Loader2 className="h-3 w-3 animate-spin" />
        {t("tree.loading")}
      </div>
    );
  }
  if (root.isError) {
    return <div className="px-3 py-4 text-meta text-rose">{(root.error as Error).message}</div>;
  }

  return (
    <div className="py-1">
      {root.data?.children?.map((node) => (
        <TreeEntry
          key={node.path}
          node={node}
          workspaceId={workspaceId}
          activePath={activePath}
          onOpen={onOpen}
          changes={changes}
          level={0}
        />
      ))}
    </div>
  );
}

function TreeEntry({
  node,
  workspaceId,
  activePath,
  onOpen,
  changes,
  level,
}: {
  node: FileNode;
  workspaceId: string;
  activePath?: string;
  onOpen: (path: string) => void;
  changes: ChangeMaps;
  level: number;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(level === 0 && node.path.split("/").length <= 2);
  const isDir = node.type === "dir";
  const active = !isDir && node.path === activePath;
  const status = isDir ? changes.dirs.get(node.path) : changes.files.get(node.path);

  const children = useQuery({
    queryKey: ["tree", workspaceId, node.path],
    queryFn: () => api.tree(workspaceId, node.path, 1),
    enabled: isDir && open && node.children === null,
    staleTime: 30_000,
  });

  const nested = node.children ?? children.data?.children;

  return (
    <div>
      <button
        onClick={() => (isDir ? setOpen((value) => !value) : onOpen(node.path))}
        className={cn(
          "group relative flex w-full cursor-pointer items-center gap-1.5 py-[5px] pr-2 text-left text-ui transition-colors duration-150 scroll-list-item",
          active
            ? "bg-[var(--surface-selected)] font-medium text-accent-soft"
            : "text-slate-400 hover:bg-[var(--surface-hover)] hover:text-slate-200",
        )}
        style={{ paddingLeft: `${8 + level * 13}px` }}
        title={node.path}
      >
        {/*
          激活指示条：始终渲染，用 scaleY 做显隐过渡。
          旧写法只在激活时挂载，指示条出现/消失是瞬间跳变；
          transform 过渡走合成层，不触发布局。
        */}
        <span
          aria-hidden="true"
          className={cn(
            "pointer-events-none absolute inset-y-1 left-0 w-0.5 origin-center rounded-r-full bg-accent transition-transform duration-150",
            active ? "scale-y-100" : "scale-y-0",
          )}
        />
        {isDir ? (
          <ChevronRight
            className={cn(
              "h-3 w-3 shrink-0 text-slate-500 transition-transform duration-150",
              open && "rotate-90",
            )}
          />
        ) : (
          <span className="w-3 shrink-0" />
        )}
        {iconFor(node, open)}
        <span className="min-w-0 truncate">{node.name}</span>
        {status || (isDir && children.isFetching) ? (
          <span className="ml-auto flex shrink-0 items-center gap-1">
            {status ? (
              isDir ? (
                <span
                  className={cn("h-1.5 w-1.5 rounded-full", changeDotTone(status))}
                  title={t("tree.changed", { status })}
                />
              ) : (
                <span
                  className={cn("font-mono text-micro", changeTextTone(status))}
                  title={`${status} · ${node.path}`}
                >
                  {status}
                </span>
              )
            ) : null}
            {isDir && children.isFetching ? (
              <Loader2 className="h-3 w-3 animate-spin text-slate-500" />
            ) : null}
          </span>
        ) : null}
      </button>

      {isDir && open ? (
        <div>
          {nested?.map((child) => (
            <TreeEntry
              key={child.path}
              node={child}
              workspaceId={workspaceId}
              activePath={activePath}
              onOpen={onOpen}
              changes={changes}
              level={level + 1}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}
