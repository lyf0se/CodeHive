import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Boxes, Crown, GitBranch, Network } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { useWorkspaceContext } from "@/app/context";
import { Badge } from "@/components/ui/Badge";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { RepoMapEntry, RepoMapNode } from "@/lib/types";
import { cn } from "@/lib/utils";

export default function CodeMapPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const navigate = useNavigate();
  const workspaceId = workspace?.id;
  const map = useQuery({
    queryKey: ["repo-map", workspaceId],
    queryFn: () => api.repoMap(workspaceId!),
    enabled: Boolean(workspaceId),
  });

  if (!workspace) return <PageLoading label={t("common.loading")} />;
  if (map.isLoading) return <PageLoading label={t("common.loading")} />;

  const data = map.data;
  const open = (path: string, line?: number) => {
    if (!workspaceId) return;
    const suffix = line && line > 0 ? `&line=${line}` : "";
    navigate(`/w/${workspaceId}/code?path=${encodeURIComponent(path)}${suffix}`);
  };

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[1280px] space-y-4 p-4 sm:p-6">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-slate-100">
              {t("nav.map")}
            </h1>
            <p className="mt-1 text-sm text-slate-500">{t("map.subtitle")}</p>
          </div>
          {data?.available ? (
            <div className="flex flex-wrap gap-2">
              <Badge>{t("map.files", { count: data.stats.files ?? 0 })}</Badge>
              <Badge>{t("map.symbols", { count: data.stats.symbols ?? 0 })}</Badge>
              <Badge>{t("map.communitiesCount", { count: data.communities.length })}</Badge>
            </div>
          ) : null}
        </div>

        {!data?.available ? (
          <EmptyState
            icon={Network}
            title={t("map.empty")}
            description={t("map.emptyHint")}
          />
        ) : (
          <>
            <section className="space-y-3">
              <div className="flex items-center gap-2">
                <Boxes className="h-4 w-4 text-accent-soft" />
                <h2 className="text-sm font-medium text-slate-200">{t("map.communities")}</h2>
              </div>
              <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                {data.communities.map((community) => (
                  <div key={community.id} className="panel p-4">
                    <div className="flex items-start justify-between gap-2">
                      <div className="font-mono text-xs text-slate-200">{community.label}</div>
                      <Badge>{t("map.files", { count: community.files })}</Badge>
                    </div>
                    <div className="mt-1 text-meta text-slate-500">
                      {t("map.symbols", { count: community.symbols })}
                    </div>
                    <div className="mt-3 flex flex-wrap gap-1.5">
                      {community.examples.length ? (
                        community.examples.map((example) => (
                          <span
                            key={example}
                            className="rounded-md border border-line bg-white/[0.03] px-2 py-0.5 font-mono text-micro text-slate-400"
                          >
                            {example}
                          </span>
                        ))
                      ) : (
                        <span className="text-meta text-slate-600">{t("map.noExamples")}</span>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </section>

            <div className="grid gap-4 lg:grid-cols-3">
              <MapList
                title={t("map.godNodes")}
                icon={<Crown className="h-4 w-4 text-amber" />}
                items={data.god_nodes}
                onOpen={open}
                renderMeta={(node) => t("map.degree", { count: node.degree })}
                t={t}
              />
              <MapList
                title={t("map.entryPoints")}
                icon={<GitBranch className="h-4 w-4 text-mint" />}
                items={data.entry_points}
                onOpen={open}
                renderMeta={(node) =>
                  node.route ? `${node.route} · ${node.kind}` : String(node.kind)
                }
                t={t}
              />
              <section className="panel p-4">
                <div className="flex items-center gap-2">
                  <GitBranch className="h-4 w-4 text-rose" />
                  <h2 className="text-sm font-medium text-slate-200">{t("map.cycles")}</h2>
                </div>
                {data.cycles.length ? (
                  <ul className="mt-3 space-y-2">
                    {data.cycles.map((cycle, index) => (
                      <li key={index} className="rounded-lg border border-line/70 p-2">
                        <div className="font-mono text-meta leading-relaxed text-slate-400">
                          {cycle.files.join(" → ")}
                        </div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="mt-3 text-meta text-slate-500">{t("map.noCycles")}</p>
                )}
              </section>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function MapList<T extends RepoMapNode>({
  title,
  icon,
  items,
  onOpen,
  renderMeta,
  t,
}: {
  title: string;
  icon: ReactNode;
  items: T[];
  onOpen: (path: string, line?: number) => void;
  renderMeta: (node: T) => string;
  t: (key: string, values?: Record<string, string | number>) => string;
}) {
  return (
    <section className="panel p-4">
      <div className="flex items-center gap-2">
        {icon}
        <h2 className="text-sm font-medium text-slate-200">{title}</h2>
      </div>
      {items.length ? (
        <ul className="mt-3 space-y-1">
          {items.map((node) => (
            <li key={`${node.qualified_name}:${node.path}`}>
              <button
                type="button"
                onClick={() => onOpen(node.path, node.line)}
                className={cn(
                  "flex w-full items-start justify-between gap-2 rounded-lg px-2 py-1.5 text-left",
                  "transition hover:bg-white/[0.04]",
                )}
              >
                <span className="min-w-0">
                  <span className="block truncate text-xs text-slate-200">{node.name}</span>
                  <span className="block truncate font-mono text-micro text-slate-500">
                    {node.path}:{node.line}
                  </span>
                </span>
                <span className="shrink-0 text-micro text-slate-500">{renderMeta(node)}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-3 text-meta text-slate-500">{t("map.emptyList")}</p>
      )}
    </section>
  );
}
