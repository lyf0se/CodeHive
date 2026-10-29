import {
  BarChart3,
  FlaskConical,
  FolderTree,
  GitBranch,
  Home,
  Search,
  Settings,
  Sparkles,
  Workflow,
} from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";

import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";

export type SideView = "explorer" | "search" | "scm" | "runs";

const VIEWS: { view: SideView; icon: typeof Home; labelKey: string; path: string }[] = [
  { view: "explorer", icon: FolderTree, labelKey: "nav.explorer", path: "code" },
  { view: "search", icon: Search, labelKey: "search.title", path: "code" },
  { view: "scm", icon: GitBranch, labelKey: "nav.sourceControl", path: "" },
  { view: "runs", icon: Workflow, labelKey: "nav.runs", path: "runs" },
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
  const segment = location.pathname.split("/").filter(Boolean).pop() ?? "";
  const base = workspaceId ? `/w/${workspaceId}` : "/workspaces";

  const handle = (view: SideView, path: string) => {
    onSelectView(view);
    if (!workspaceId || !path) return;
    const target = view === "search" ? "code" : path;
    if (segment !== target) navigate(`${base}/${target}`);
  };

  const pageItem = (key: string, path: string, Icon: typeof Home, labelKey: string) => (
    <button
      key={key}
      type="button"
      title={t(labelKey)}
      aria-label={t(labelKey)}
      onClick={() => navigate(`${base}/${path}`)}
      className={cn(
        "relative flex h-10 w-10 items-center justify-center rounded-lg text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200",
        segment === path && "bg-white/[0.06] text-accent-soft",
      )}
    >
      {segment === path ? (
        <span className="absolute left-0 top-1/2 h-5 w-0.5 -translate-y-1/2 rounded-full bg-accent" />
      ) : null}
      <Icon className="h-[18px] w-[18px]" />
    </button>
  );

  return (
    <nav className="flex w-12 shrink-0 flex-col items-center gap-1 border-r border-line bg-ink-900/40 py-2">
      {pageItem("overview", "overview", Home, "nav.overview")}

      <div className="my-1 h-px w-6 bg-line" />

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
            className={cn(
              "relative flex h-10 w-10 items-center justify-center rounded-lg text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200",
              active && "bg-white/[0.06] text-accent-soft",
            )}
          >
            {active ? (
              <span className="absolute left-0 top-1/2 h-5 w-0.5 -translate-y-1/2 rounded-full bg-accent" />
            ) : null}
            <item.icon className="h-[18px] w-[18px]" />
          </button>
        );
      })}

      <div className="my-1 h-px w-6 bg-line" />

      {pageItem("tests", "tests", FlaskConical, "nav.tests")}
      {pageItem("metrics", "metrics", BarChart3, "nav.metrics")}

      <div className="mt-auto flex flex-col items-center gap-1">
        <button
          type="button"
          title={t("nav.chat")}
          aria-label={t("nav.chat")}
          onClick={() => navigate(`${base}/chat`)}
          className={cn(
            "flex h-10 w-10 items-center justify-center rounded-lg text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200",
            segment === "chat" && "bg-white/[0.06] text-accent-soft",
          )}
        >
          <Sparkles className="h-[18px] w-[18px]" />
        </button>
        <button
          type="button"
          title={t("nav.settings")}
          aria-label={t("nav.settings")}
          onClick={() => navigate(`${base}/settings`)}
          className={cn(
            "flex h-10 w-10 items-center justify-center rounded-lg text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200",
            segment === "settings" && "bg-white/[0.06] text-accent-soft",
          )}
        >
          <Settings className="h-[18px] w-[18px]" />
        </button>
      </div>
    </nav>
  );
}
