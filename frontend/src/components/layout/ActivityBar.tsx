import { BarChart3, BookOpen, FlaskConical, FolderTree, GitBranch, Network, Search, Settings, Workflow } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";

import { AttentionInbox } from "@/components/layout/AttentionInbox";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { useSettingsStore } from "@/store/settings";

export type SideView =
  | "explorer"
  | "search"
  | "docs"
  | "scm"
  | "runs"
  | "tests";

const VIEWS: { view: SideView; icon: typeof Search; labelKey: string; path: string }[] = [
  { view: "explorer", icon: FolderTree, labelKey: "nav.explorer", path: "code" },
  { view: "search", icon: Search, labelKey: "search.title", path: "code" },
  { view: "docs", icon: BookOpen, labelKey: "nav.docs", path: "code" },
  { view: "scm", icon: GitBranch, labelKey: "nav.sourceControl", path: "" },
  { view: "runs", icon: Workflow, labelKey: "nav.runs", path: "runs" },
];

const PAGES: {
  key: string;
  path: string;
  icon: typeof Search;
  labelKey: string;
  view?: SideView;
}[] = [
  { key: "map", path: "map", icon: Network, labelKey: "nav.map" },
  { key: "tests", path: "tests", icon: FlaskConical, labelKey: "nav.tests", view: "tests" },
  { key: "metrics", path: "metrics", icon: BarChart3, labelKey: "nav.metrics" },
];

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
      "flex h-9 w-9 items-center justify-center rounded-lg text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200",
      active && "bg-accent/10 text-accent-soft",
    );

  return (
    <nav className="flex w-11 shrink-0 flex-col items-center gap-1 rounded-xl border border-line bg-ink-900/40 py-2">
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
            <item.icon className="h-[17px] w-[17px]" />
          </button>
        );
      })}

      <div className="my-1 h-px w-5 bg-line" />

      {PAGES.map((item) => (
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
          className={cn(itemClass(segment === item.path), !workspaceId && "opacity-40")}
        >
          <item.icon className="h-[17px] w-[17px]" />
        </button>
      ))}

      <div className="mt-auto flex flex-col items-center gap-1">
        <AttentionInbox workspaceId={workspaceId} />
        <button
          type="button"
          title={t("nav.settings")}
          aria-label={t("nav.settings")}
          disabled={!workspaceId}
          onClick={() => openSettings("general")}
          className={cn(itemClass(false), !workspaceId && "opacity-40")}
        >
          <Settings className="h-[17px] w-[17px]" />
        </button>
      </div>
    </nav>
  );
}
