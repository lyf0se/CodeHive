import { useState } from "react";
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
import type { FileNode } from "@/lib/types";
import { cn } from "@/lib/utils";

function iconFor(node: FileNode, open: boolean) {
  if (node.type === "dir") {
    return open ? (
      <FolderOpen className="h-3.5 w-3.5 text-accent/70" />
    ) : (
      <Folder className="h-3.5 w-3.5 text-accent/50" />
    );
  }
  const extension = node.name.split(".").pop()?.toLowerCase();
  if (extension === "py") return <FileCode2 className="h-3.5 w-3.5 text-cyan-400/80" />;
  if (extension === "java") return <Coffee className="h-3.5 w-3.5 text-amber-400/80" />;
  if (extension === "json") return <Braces className="h-3.5 w-3.5 text-violet-400/70" />;
  if (["md", "txt"].includes(extension ?? ""))
    return <FileText className="h-3.5 w-3.5 text-slate-500" />;
  if (["xml", "yml", "yaml", "toml"].includes(extension ?? ""))
    return <Settings2 className="h-3.5 w-3.5 text-slate-500" />;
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

  if (root.isLoading) {
    return (
      <div className="flex items-center gap-2 px-3 py-4 text-[11px] text-slate-500">
        <Loader2 className="h-3 w-3 animate-spin" />
        {t("tree.loading")}
      </div>
    );
  }
  if (root.isError) {
    return <div className="px-3 py-4 text-[11px] text-rose">{(root.error as Error).message}</div>;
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
  level,
}: {
  node: FileNode;
  workspaceId: string;
  activePath?: string;
  onOpen: (path: string) => void;
  level: number;
}) {
  const [open, setOpen] = useState(level === 0 && node.path.split("/").length <= 2);
  const isDir = node.type === "dir";
  const active = !isDir && node.path === activePath;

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
          "group flex w-full items-center gap-1.5 py-[5px] pr-2 text-left text-[12px] transition-colors",
          active
            ? "bg-accent/[0.09] text-accent-soft"
            : "text-slate-400 hover:bg-white/[0.035] hover:text-slate-200",
        )}
        style={{ paddingLeft: `${8 + level * 13}px` }}
        title={node.path}
      >
        {isDir ? (
          <ChevronRight
            className={cn(
              "h-3 w-3 shrink-0 text-slate-600 transition-transform",
              open && "rotate-90",
            )}
          />
        ) : (
          <span className="w-3 shrink-0" />
        )}
        {iconFor(node, open)}
        <span className="truncate">{node.name}</span>
        {isDir && children.isFetching ? (
          <Loader2 className="ml-auto h-3 w-3 animate-spin text-slate-600" />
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
              level={level + 1}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}
