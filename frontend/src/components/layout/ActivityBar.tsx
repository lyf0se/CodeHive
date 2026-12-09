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

/**
 * 左侧主活动轨：当前视图用「左侧 2px 指示条 + 主文字色」标识，
 * 其余项保持弱化色，不加底色与描边，避免整轨出现多个竞争焦点。
 */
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
      "relative flex h-9 w-9 cursor-pointer items-center justify-center rounded-md transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-100",
      active ? "text-slate-100" : "text-slate-500",
    );

  return (
    <nav
      aria-label={t("nav.explorer")}
      // 导航轨用画布色（最远一级），与侧栏面板拉开一个色阶
      className="flex w-11 shrink-0 flex-col items-center gap-1 border-r border-line bg-[var(--workbench-bg)] py-2"
    >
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
            {/*
              激活指示条：始终渲染，用 scaleY 过渡显隐（transform 走合成层）。
              旧写法只在激活时挂载，出现与消失都是瞬间跳变。
            */}
            <span
              aria-hidden="true"
              className={cn(
                "pointer-events-none absolute left-0 top-2 bottom-2 w-0.5 origin-center rounded-r-full bg-accent transition-transform duration-150",
                active ? "scale-y-100" : "scale-y-0",
              )}
            />
            <item.icon className="h-[18px] w-[18px]" />
          </button>
        );
      })}

      <div className="my-1.5 h-px w-5 bg-line" />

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
            <span
              aria-hidden="true"
              className={cn(
                "pointer-events-none absolute left-0 top-2 bottom-2 w-0.5 origin-center rounded-r-full bg-accent transition-transform duration-150",
                active ? "scale-y-100" : "scale-y-0",
              )}
            />
            <item.icon className="h-[18px] w-[18px]" />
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
          <Settings className="h-[18px] w-[18px]" />
        </button>
      </div>
    </nav>
  );
}
