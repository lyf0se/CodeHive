import { Fragment, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Boxes, ChevronRight, Crown, GitBranch, Network } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { useWorkspaceContext } from "@/app/context";
import { Badge } from "@/components/ui/Badge";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { RepoMapCycle, RepoMapEntry, RepoMapNode } from "@/lib/types";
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
  const maxDegree = Math.max(1, ...(data?.god_nodes.map((node) => node.degree) ?? [1]));

  return (
    <div className="h-full overflow-y-auto">
      {/* 页面宽度按内容区（不是浏览器窗口）响应：侧栏/AI 面板展开时自动收成单栏。 */}
      <div className="mx-auto max-w-[1280px] @container space-y-6 p-4 sm:p-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div className="min-w-0">
            <h1 className="text-xl font-semibold tracking-tight text-slate-100">
              {t("nav.map")}
            </h1>
            <p className="mt-1 max-w-2xl text-sm leading-relaxed text-slate-500">
              {t("map.subtitle")}
            </p>
          </div>
          {data?.available ? (
            <div className="flex flex-wrap gap-2">
              <Badge>{t("map.files", { count: data.stats.files ?? 0 })}</Badge>
              <Badge>{t("map.symbols", { count: data.stats.symbols ?? 0 })}</Badge>
              <Badge>{t("map.degree", { count: data.stats.relations ?? 0 })}</Badge>
              <Badge tone="border-accent/30 bg-accent/[0.08] text-accent-soft">
                {t("map.communitiesCount", { count: data.communities.length })}
              </Badge>
            </div>
          ) : null}
        </header>

        {!data?.available ? (
          <EmptyState
            icon={Network}
            title={t("map.empty")}
            description={t("map.emptyHint")}
          />
        ) : (
          <>
            <section className="space-y-3">
              <SectionTitle
                icon={Boxes}
                tone="text-accent-soft"
                title={t("map.communities")}
                count={data.communities.length}
              />
              <div className="grid items-start gap-3 @2xl:grid-cols-2 @5xl:grid-cols-3">
                {data.communities.map((community) => (
                  <CommunityCard
                    key={community.id}
                    label={community.label}
                    files={community.files}
                    symbols={community.symbols}
                    examples={community.examples}
                  />
                ))}
              </div>
            </section>

            <div className="grid items-start gap-4 @5xl:grid-cols-2">
              <SymbolList
                icon={Crown}
                tone="text-amber"
                title={t("map.godNodes")}
                items={data.god_nodes}
                onOpen={open}
                renderMeta={(node) => (
                  <DegreeMeter
                    value={node.degree}
                    max={maxDegree}
                    label={t("map.degree", { count: node.degree })}
                  />
                )}
              />
              <SymbolList
                icon={GitBranch}
                tone="text-mint"
                title={t("map.entryPoints")}
                items={data.entry_points}
                onOpen={open}
                renderMeta={(node) => <EntryMeta node={node} />}
              />
            </div>

            <CyclesSection cycles={data.cycles} onOpen={open} />
          </>
        )}
      </div>
    </div>
  );
}

function SectionTitle({
  icon: Icon,
  tone,
  title,
  count,
}: {
  icon: LucideIcon;
  tone: string;
  title: string;
  count?: number;
}) {
  return (
    <div className="flex items-center gap-2">
      <span
        className={cn(
          "flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-line bg-white/[0.03]",
          tone,
        )}
      >
        <Icon className="h-3.5 w-3.5" />
      </span>
      <h2 className="text-ui font-medium text-slate-200">{title}</h2>
      {typeof count === "number" ? (
        <span className="rounded-md border border-line px-1.5 py-0.5 font-mono text-micro tabular-nums text-slate-500">
          {count}
        </span>
      ) : null}
    </div>
  );
}

function CommunityCard({
  label,
  files,
  symbols,
  examples,
}: {
  label: string;
  files: number;
  symbols: number;
  examples: string[];
}) {
  const { t } = useI18n();
  return (
    <article className="panel p-4">
      <div className="flex items-start justify-between gap-2">
        <h3 className="truncate font-mono text-ui text-slate-200" title={label}>
          {label}
        </h3>
        <Badge className="shrink-0">{t("map.files", { count: files })}</Badge>
      </div>
      <div className="mt-1 font-mono text-micro tabular-nums text-slate-500">
        {t("map.symbols", { count: symbols })}
      </div>
      <div className="mt-3 flex flex-wrap gap-1.5">
        {examples.length ? (
          examples.map((example) => (
            <span
              key={example}
              className="max-w-full truncate rounded-md border border-line bg-white/[0.03] px-2 py-0.5 font-mono text-micro text-slate-400"
              title={example}
            >
              {example}
            </span>
          ))
        ) : (
          <span className="text-meta text-slate-600">{t("map.noExamples")}</span>
        )}
      </div>
    </article>
  );
}

function SymbolList<T extends RepoMapNode>({
  icon,
  tone,
  title,
  items,
  onOpen,
  renderMeta,
}: {
  icon: LucideIcon;
  tone: string;
  title: string;
  items: T[];
  onOpen: (path: string, line?: number) => void;
  renderMeta: (node: T) => ReactNode;
}) {
  const { t } = useI18n();
  return (
    <section className="space-y-3">
      <SectionTitle icon={icon} tone={tone} title={title} count={items.length} />
      <div className="panel overflow-hidden">
        {items.length ? (
          <ul className="divide-y divide-line/60">
            {items.map((node, index) => (
              <li key={`${node.qualified_name}:${node.path}`}>
                <button
                  type="button"
                  onClick={() => onOpen(node.path, node.line)}
                  className="group flex w-full items-center gap-3 px-3 py-2.5 text-left transition hover:bg-white/[0.04] focus-visible:bg-white/[0.06] focus-visible:outline-none"
                >
                  <span className="w-4 shrink-0 text-right font-mono text-micro tabular-nums text-slate-600">
                    {index + 1}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span
                      className="block truncate text-ui font-medium text-slate-200"
                      title={node.name}
                    >
                      {node.name}
                    </span>
                    {/* 路径整段换行而不是省略号：代码地图里路径本身就是信息。 */}
                    <span
                      className="mt-0.5 block break-all font-mono text-micro leading-snug text-slate-500"
                      title={`${node.path}:${node.line}`}
                    >
                      {node.path}:{node.line}
                    </span>
                  </span>
                  {renderMeta(node)}
                  <ChevronRight className="h-3.5 w-3.5 shrink-0 text-slate-700 transition group-hover:text-slate-400" />
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="px-3 py-8 text-center text-meta text-slate-600">{t("map.emptyList")}</p>
        )}
      </div>
    </section>
  );
}

function DegreeMeter({ value, max, label }: { value: number; max: number; label: string }) {
  const percent = Math.max(6, Math.round((value / Math.max(max, 1)) * 100));
  return (
    <span
      className="flex shrink-0 items-center gap-2"
      title={label}
      aria-label={label}
      role="img"
    >
      <span className="hidden h-1 w-12 overflow-hidden rounded-full bg-white/[0.07] @xl:block">
        <span
          className="block h-full rounded-full bg-amber/70"
          style={{ width: `${percent}%` }}
        />
      </span>
      <span className="w-6 text-right font-mono text-micro tabular-nums text-slate-400">
        {value}
      </span>
    </span>
  );
}

function EntryMeta({ node }: { node: RepoMapEntry }) {
  return (
    <span className="flex max-w-[55%] shrink-0 items-center justify-end gap-1.5">
      {node.route ? (
        <span
          className="min-w-0 truncate rounded border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-micro text-slate-400"
          title={node.route}
        >
          {node.route}
        </span>
      ) : null}
      <span className="shrink-0 rounded bg-white/[0.04] px-1.5 py-0.5 font-mono text-micro uppercase tracking-[0.08em] text-slate-500">
        {node.kind}
      </span>
    </span>
  );
}

function CyclesSection({
  cycles,
  onOpen,
}: {
  cycles: RepoMapCycle[];
  onOpen: (path: string) => void;
}) {
  const { t } = useI18n();
  return (
    <section className="space-y-3">
      <SectionTitle
        icon={GitBranch}
        tone="text-rose"
        title={t("map.cycles")}
        count={cycles.length}
      />
      <div className="panel p-3 sm:p-4">
        {cycles.length ? (
          <ul className="space-y-2.5">
            {cycles.map((cycle, index) => (
              <li
                key={index}
                className="rounded-lg border border-line/70 bg-white/[0.015] px-3 py-2.5"
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="mr-1 font-mono text-micro tabular-nums text-slate-600">
                    #{String(index + 1).padStart(2, "0")}
                  </span>
                  {cycle.files.map((file, fileIndex) => (
                    <Fragment key={`${file}:${fileIndex}`}>
                      {fileIndex > 0 ? (
                        <ArrowRight className="h-3 w-3 shrink-0 text-slate-600" aria-hidden />
                      ) : null}
                      <button
                        type="button"
                        onClick={() => onOpen(file)}
                        className="max-w-full break-all rounded-md border border-line bg-white/[0.03] px-2 py-1 text-left font-mono text-micro text-slate-300 transition hover:border-accent/40 hover:text-accent-soft"
                        title={file}
                      >
                        {file}
                      </button>
                    </Fragment>
                  ))}
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <p className="px-1 py-3 text-meta text-slate-600">{t("map.noCycles")}</p>
        )}
      </div>
    </section>
  );
}
