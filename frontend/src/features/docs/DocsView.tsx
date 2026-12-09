import { useQuery } from "@tanstack/react-query";
import { FileText } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { FileNode } from "@/lib/types";

function markdownFiles(node?: FileNode | null): FileNode[] {
  return (node?.children ?? []).filter(
    (item) => item.type === "file" && /\.(md|mdx)$/i.test(item.path),
  );
}

function fileNamed(nodes: FileNode[] | undefined, name: string): FileNode | undefined {
  return nodes?.find((item) => item.type === "file" && item.name === name);
}

/** 文档侧栏：AGENT.md / memory（进入上下文）与 docs/*.md（项目文档）。 */
export function DocsView({ workspaceId }: { workspaceId: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const root = useQuery({
    queryKey: ["tree", workspaceId, ""],
    queryFn: () => api.tree(workspaceId, "", 1),
  });
  const docs = useQuery({
    queryKey: ["tree", workspaceId, "docs"],
    queryFn: () => api.tree(workspaceId, "docs", 1),
    retry: false,
  });
  const codehive = useQuery({
    queryKey: ["tree", workspaceId, ".codehive"],
    queryFn: () => api.tree(workspaceId, ".codehive", 1),
    retry: false,
  });

  const rootFiles = root.data?.children ?? [];
  const codehiveFiles = codehive.data?.children ?? [];
  const contextDocs = [
    fileNamed(rootFiles, "AGENT.md"),
    fileNamed(codehiveFiles, "AGENT.md"),
    fileNamed(codehiveFiles, "memory.md"),
  ].filter((item): item is FileNode => Boolean(item));
  const projectDocs = [
    fileNamed(rootFiles, "README.md"),
    fileNamed(rootFiles, "SPEC.md"),
    ...markdownFiles(docs.data),
  ].filter((item): item is FileNode => Boolean(item));

  const open = (path: string) => {
    navigate(
      `/w/${workspaceId}/code?path=${encodeURIComponent(path)}&view=doc`,
    );
  };

  const section = (
    title: string,
    items: FileNode[],
    context: boolean,
  ) =>
    items.length ? (
      <section className="mb-3">
        <div className="mono-label px-1 pb-1">{title}</div>
        {items.map((item) => (
          <button
            key={item.path}
            type="button"
            onClick={() => open(item.path)}
            className="group mb-0.5 flex w-full items-center gap-2 rounded-md px-1.5 py-1.5 text-left transition-colors hover:bg-[var(--surface-hover)]"
          >
            <FileText className="h-3.5 w-3.5 shrink-0 text-slate-500" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-micro text-slate-300">
                {item.name}
              </span>
              <span className="block truncate font-mono text-micro text-slate-600">
                {item.path}
              </span>
            </span>
            {context ? (
              <span className="shrink-0 rounded border border-accent/25 bg-accent/10 px-1 py-0.5 font-mono text-micro text-accent-soft">
                {t("docs.inContext")}
              </span>
            ) : null}
          </button>
        ))}
      </section>
    ) : null;

  return (
    <div className="h-full overflow-y-auto p-2">
      {section(t("docs.context"), contextDocs, true)}
      {section(t("docs.project"), projectDocs, false)}
      {!contextDocs.length && !projectDocs.length ? (
        <p className="px-1.5 py-3 text-micro text-slate-600">{t("docs.empty")}</p>
      ) : null}
    </div>
  );
}
