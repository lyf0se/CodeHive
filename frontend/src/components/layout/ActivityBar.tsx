import { BarChart3, BookOpen, FolderTree, GitBranch, Search, Settings } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";

import { AttentionInbox } from "@/components/layout/AttentionInbox";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { useSettingsStore } from "@/store/settings";

export type SideView =
  | "explorer"
  | "search"
  | "docs"
  | "scm";

const VIEWS: { view: SideView; icon: typeof Search; labelKey: string; path: string }[] = [
  { view: "explorer", icon: FolderTree, labelKey: "nav.explorer", path: "code" },
  { view: "search", icon: Search, labelKey: "search.title", path: "code" },
  { view: "docs", icon: BookOpen, labelKey: "nav.docs", path: "code" },
  { view: "scm", icon: GitBranch, labelKey: "nav.sourceControl", path: "code" },
];

const PAGES: {
  key: string;
  path: string;
  icon: typeof Search;
  labelKey: string;
  view?: SideView;
}[] = [
  { key: "metrics", path: "metrics", icon: BarChart3, labelKey: "nav.metrics" },
];

/** 左侧主活动轨：高亮项带 2px 左侧垂直强调指示条与柔和底色。 */
export function ActivityBar({
  workspaceId,
  activeView,
  sideOpen,
  onSelectView,
}: {
  workspaceId?: string;
  activeView: SideView;
  sideOpen: boolean;
  onSelectView: (view: SideView) => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const openSettings = useSettingsStore((state) => state.openSettings);
  const segment = location.pathname.split("/").filter(Boolean).pop() ?? "";
  const base = workspaceId ? `/w/${workspaceId}` : "/workspaces";

  const handle = (view: SideView, path: string) => {
    onSelectView(view);
    if (!workspaceId || !path) return;
    const target =
      view === "search" || view === "docs" ? "code" : path;
    if (segment !== target) navigate(`${base}/${target}`);
  };

  const itemClass = (active: boolean) =>
    cn(
      "relative flex h-9 w-9 cursor-pointer items-center justify-center rounded-lg text-slate-500 transition hover:bg-white/[0.06] hover:text-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/45",
      active && "bg-accent/12 text-accent-soft shadow-[inset_0_1px_0_0_var(--surface-highlight)]",
    );

  return (
    <nav className="flex w-12 shrink-0 flex-col items-center gap-1 rounded-xl border border-line bg-ink-900/55 py-2 shadow-[inset_0_1px_0_0_var(--surface-highlight)]">
      {VIEWS.map((item) => {
        const active = activeView === item.view && sideOpen;
        return (
          <button
            key={item.view}
            type="button"
            title={t(item.labelKey)}
            aria-label={t(item.labelKey)}
            aria-pressed={active}
            onClick={() => handle(item.view, item.path)}
            className={itemClass(active)}
          >
            {active ? (
              <span
                aria-hidden="true"
                className="absolute left-0 top-2 bottom-2 w-0.5 rounded-r-full bg-accent"
              />
            ) : null}
            <item.icon className="h-[17px] w-[17px]" />
          </button>
        );
      })}

      <div className="my-1.5 h-px w-6 bg-line" />

      {PAGES.map((item) => {
        const active = segment === item.path;
        return (
          <button
            key={item.key}
            type="button"
            title={t(item.labelKey)}
            aria-label={t(item.labelKey)}
            disabled={!workspaceId}
            onClick={() => {
              if (item.view) onSelectView(item.view);
              navigate(`${base}/${item.path}`);
            }}
            className={cn(itemClass(active), !workspaceId && "cursor-not-allowed opacity-40")}
          >
            {active ? (
              <span
                aria-hidden="true"
                className="absolute left-0 top-2 bottom-2 w-0.5 rounded-r-full bg-accent"
              />
            ) : null}
            <item.icon className="h-[17px] w-[17px]" />
          </button>
        );
      })}

      <div className="mt-auto flex flex-col items-center gap-1">
        <AttentionInbox workspaceId={workspaceId} />
        <button
          type="button"
          title={t("nav.settings")}
          aria-label={t("nav.settings")}
          disabled={!workspaceId}
          onClick={() => openSettings("general")}
          className={cn(itemClass(false), !workspaceId && "cursor-not-allowed opacity-40")}
        >
          <Settings className="h-[17px] w-[17px]" />
        </button>
      </div>
    </nav>
  );
}
