import { Suspense, useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { Outlet, useLocation, useMatch, useNavigate } from "react-router-dom";

import { ActivityBar, type SideView } from "@/components/layout/ActivityBar";
import { AppShellSkeleton } from "@/components/layout/AppShellSkeleton";
import { BottomPanel } from "@/components/layout/BottomPanel";
import { CommandPalette } from "@/components/layout/CommandPalette";
import { QuickOpenDialog } from "@/components/layout/QuickOpenDialog";
import { SearchDialog } from "@/components/layout/SearchDialog";
import { SidePanel } from "@/components/layout/SidePanel";
import { StatusBar } from "@/components/layout/StatusBar";
import { Topbar } from "@/components/layout/Topbar";
import { Button } from "@/components/ui/Button";
import { PageLoading } from "@/components/ui/Spinner";
import { AiPanel } from "@/features/chat/AiPanel";
import { SettingsDialog } from "@/features/settings/SettingsDialog";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { useChatDraftStore } from "@/store/chatDraft";
import { loadBindings, matchShortcut } from "@/lib/shortcuts";
import { cn } from "@/lib/utils";
import { TYPE_SCALES, useTypeScaleStore } from "@/store/typeScale";
import { useSettingsStore } from "@/store/settings";
import { useShortcutsDialog } from "@/store/shortcutsDialog";
import { ShortcutsDialog } from "@/features/shortcuts/ShortcutsDialog";
import { AddWorkspaceDialog } from "@/features/workspaces/AddWorkspaceDialog";
import { usePresentationStore } from "@/store/presentation";
import { useWorkspaceStore } from "@/store/workspace";
import { useConsoleStore } from "@/features/console/consoleStore";

const LAYOUT_KEY = "codehive-layout";

interface LayoutState {
  view: SideView;
  sideOpen: boolean;
  sideWidth: number;
  aiOpen: boolean;
  aiWidth: number;
  panelOpen: boolean;
  panelHeight: number;
}

const MIN_AI_WIDTH = 300;
const MAX_AI_WIDTH = 720;

function readLayout(): LayoutState {
  const fallback: LayoutState = {
    view: "explorer",
    sideOpen: true,
    sideWidth: 260,
    aiOpen: false,
    aiWidth: 360,
    panelOpen: false,
    panelHeight: 220,
  };
  try {
    const raw = window.localStorage.getItem(LAYOUT_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<LayoutState>;
    return {
      view:
        parsed.view === "search" ||
        parsed.view === "docs" ||
        parsed.view === "scm"
          ? parsed.view
          : "explorer",
      sideOpen: parsed.sideOpen ?? fallback.sideOpen,
      sideWidth: Math.min(Math.max(parsed.sideWidth ?? fallback.sideWidth, 200), 520),
      aiOpen: parsed.aiOpen ?? fallback.aiOpen,
      aiWidth: Math.min(Math.max(parsed.aiWidth ?? fallback.aiWidth, MIN_AI_WIDTH), MAX_AI_WIDTH),
      panelOpen: parsed.panelOpen ?? fallback.panelOpen,
      panelHeight: Math.min(Math.max(parsed.panelHeight ?? fallback.panelHeight, 120), 520),
    };
  } catch {
    return fallback;
  }
}

/**
 * 竖向分隔条：拖动调整左右两栏宽度。
 *
 * 视觉上只有 1px（就是两栏之间的描边，不占留白），
 * 但命中区是 9px 宽的透明条 —— 1px 宽几乎点不中，也没法预览「这里能拖」。
 * 鼠标放上去时中间浮现一个胶囊形握把，拖拽时握把加粗并保持高亮。
 */
function Splitter({ onDrag }: { onDrag: (client: number) => void }) {
  const [dragging, setDragging] = useState(false);
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="调整左右栏宽度"
      onPointerDown={(event) => {
        setDragging(true);
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerUp={() => setDragging(false)}
      onPointerCancel={() => setDragging(false)}
      onPointerMove={(event) => {
        if (event.buttons === 1) onDrag(event.clientX);
      }}
      className="group/split relative z-10 -mx-1 w-[9px] shrink-0 cursor-col-resize"
    >
      {/* 1px 描边本体 */}
      <span
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute inset-y-0 left-1/2 w-px -translate-x-1/2 transition-colors duration-150",
          dragging ? "bg-accent" : "bg-line group-hover/split:bg-accent/60",
        )}
      />
      {/*
        握把：悬停或拖拽时浮现，明确提示这里可以拖。
        5px 宽 + 一圈半透明光环 —— 3px 的细线在浅色背景下几乎看不见，
        达不到提示的作用。
      */}
      <span
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute left-1/2 top-1/2 w-[5px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-accent ring-4 ring-accent/20 transition-[opacity,height] duration-150",
          dragging ? "h-14 opacity-100" : "h-9 opacity-0 group-hover/split:opacity-100",
        )}
      />
    </div>
  );
}

/** 横向分隔条：拖动调整上下两栏高度。命中区 9px，逻辑与竖向一致。 */
function HorizontalSplitter({ onDrag }: { onDrag: (clientY: number) => void }) {
  const [dragging, setDragging] = useState(false);
  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      aria-label="调整上下栏高度"
      onPointerDown={(event) => {
        setDragging(true);
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerUp={() => setDragging(false)}
      onPointerCancel={() => setDragging(false)}
      onPointerMove={(event) => {
        if (event.buttons === 1) onDrag(event.clientY);
      }}
      className="group/split relative z-10 -my-1 h-[9px] shrink-0 cursor-row-resize"
    >
      <span
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute inset-x-0 top-1/2 h-px -translate-y-1/2 transition-colors duration-150",
          dragging ? "bg-accent" : "bg-line group-hover/split:bg-accent/60",
        )}
      />
      <span
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute left-1/2 top-1/2 h-[5px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-accent ring-4 ring-accent/20 transition-[opacity,width] duration-150",
          dragging ? "w-14 opacity-100" : "w-9 opacity-0 group-hover/split:opacity-100",
        )}
      />
    </div>
  );
}

export function AppShell() {
  const { t } = useI18n();
  const match = useMatch("/w/:workspaceId/*");
  const workspaceId = match?.params.workspaceId;
  const location = useLocation();
  const [searchOpen, setSearchOpen] = useState(false);
  const [quickOpen, setQuickOpen] = useState(false);
  const [commandOpen, setCommandOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [layout, setLayout] = useState<LayoutState>(readLayout);
  const [reviewMode, setReviewMode] = useState(false);
  // 窄屏（< lg）没有并排空间放侧栏：常驻侧栏会把主区压成一条窄缝。
  // 这里只影响渲染，不改写 layout.sideOpen，桌面端记住的偏好保持不变。
  const [narrow, setNarrow] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 1024,
  );
  useEffect(() => {
    const query = window.matchMedia("(max-width: 1023px)");
    const sync = () => setNarrow(query.matches);
    sync();
    query.addEventListener("change", sync);
    return () => query.removeEventListener("change", sync);
  }, []);
  const focusRestoreRef = useRef<LayoutState | null>(null);
  const focusReturnRef = useRef<string | null>(null);
  const navigate = useNavigate();
  const activePath = new URLSearchParams(location.search).get("path") ?? undefined;
  const setCurrentWorkspace = useWorkspaceStore((state) => state.setCurrentWorkspace);
  const chatDraft = useChatDraftStore((state) => state.draft);

  const workspaces = useQuery({
    queryKey: ["workspaces"],
    queryFn: api.listWorkspaces,
    retry: 1,
  });

  const current = workspaces.data?.find((item) => item.id === workspaceId);
  const missing =
    Boolean(workspaceId) &&
    workspaces.isSuccess &&
    !workspaces.isFetching &&
    !current;
  // 与 Topbar / FileTree / SCM 共用；Focus 布局用它挑第一个改动文件。
  const git = useQuery({
    queryKey: ["git", current?.id],
    queryFn: () => api.gitStatus(current!.id),
    enabled: Boolean(current),
    staleTime: 15_000,
  });

  useEffect(() => {
    if (current) setCurrentWorkspace(current.id);
  }, [current, setCurrentWorkspace]);

  // Diff 选区点“问 AI”时，确保右侧对话面板已经打开。
  useEffect(() => {
    if (!chatDraft) return;
    setLayout((value) => (value.aiOpen ? value : { ...value, aiOpen: true }));
  }, [chatDraft]);

  useEffect(() => {
    try {
      window.localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout));
    } catch {
      /* private mode */
    }
    // 侧栏/面板开合会改变编辑区宽度；通知画布类组件（React Flow、Monaco）重新适配。
    window.dispatchEvent(new Event("resize"));
  }, [layout]);

  const shortcutsOpen = useShortcutsDialog((state) => state.open);
  const [addWorkspaceOpen, setAddWorkspaceOpen] = useState(false);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      // 键位来自快捷键注册表（设置里可改，存 localStorage）。
      const id = matchShortcut(event, loadBindings());
      if (!id) return;
      if (id === "refreshPage") {
        // 放行浏览器原生页面刷新，避免阻断默认行为后却无替代动作
        return;
      }
      event.preventDefault();
      switch (id) {
        case "commandPalette":
          setCommandOpen(true);
          break;
        case "search":
          if (current) setSearchOpen((value) => !value);
          break;
        case "quickOpen":
          if (current) setQuickOpen(true);
          break;
        case "toggleSidebar":
          setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }));
          break;
        case "togglePanel":
          setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }));
          break;
        case "toggleAi":
        case "toggleRightSidebar":
          if (current) setLayout((value) => ({ ...value, aiOpen: !value.aiOpen }));
          break;
        case "presentation":
          usePresentationStore.getState().toggle();
          break;
        case "shortcutHelp":
          useShortcutsDialog.getState().setOpen(true);
          break;
        case "openSettings":
          useSettingsStore.getState().openSettings("general");
          break;
        case "fontIncrease":
        case "fontDecrease": {
          const scales = TYPE_SCALES.map((item) => item.value);
          const current = useTypeScaleStore.getState().scale;
          const index = scales.indexOf(current);
          const next = scales[Math.min(scales.length - 1, Math.max(0, index + (id === "fontIncrease" ? 1 : -1)))];
          useTypeScaleStore.getState().setScale(next);
          break;
        }
        case "addWorkspace":
          setAddWorkspaceOpen(true);
          break;
        // 会话与底栏动作：面板未展开时先自动展开，再执行或派发命令。
        case "newConversation":
        case "renameConversation":
        case "archiveConversation":
        case "forkConversation":
          if (current) {
            setLayout((value) => (value.aiOpen ? value : { ...value, aiOpen: true }));
          }
          window.dispatchEvent(new CustomEvent("codehive:command", { detail: id }));
          break;
        case "newTerminal":
          if (current) {
            setLayout((value) => (value.panelOpen ? value : { ...value, panelOpen: true }));
            useConsoleStore.getState().addSession(current.id);
          }
          break;
        case "closeTab":
          window.dispatchEvent(new CustomEvent("codehive:command", { detail: id }));
          break;
        default:
          break;
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [current]);

  /** 评审布局：隐藏侧栏/底栏，放大 AI 面板，并把主区切到改动文件的 Diff。 */
  const enterReview = () => {
    if (!current) return;
    focusRestoreRef.current = layout;
    focusReturnRef.current = `${location.pathname}${location.search}`;
    setReviewMode(true);
    setLayout((value) => ({
      ...value,
      sideOpen: false,
      panelOpen: false,
      aiOpen: true,
      aiWidth: Math.min(Math.max(value.aiWidth, 520), 560),
    }));
    const changes = git.data?.available ? git.data.changes : [];
    const target =
      changes.find((change) => change.path === activePath)?.path ??
      changes[0]?.path ??
      activePath;
    if (target) {
      navigate(`/w/${current.id}/code?path=${encodeURIComponent(target)}&diff=1`);
    }
  };

  const exitReview = () => {
    setReviewMode(false);
    if (focusRestoreRef.current) {
      setLayout(focusRestoreRef.current);
      focusRestoreRef.current = null;
    }
    if (focusReturnRef.current) {
      navigate(focusReturnRef.current);
      focusReturnRef.current = null;
    }
  };

  useEffect(() => {
    if (!reviewMode) return;
    const handler = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector('[role="dialog"]')) return;
      exitReview();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
    // 刻意只依赖 reviewMode：handler 只在评审模式开启时注册，
    // exitReview 的闭包内容由当前渲染保证最新（事件每次触发时读取）。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reviewMode]);

  if (workspaces.isLoading) {
    return <AppShellSkeleton />;
  }

  const selectView = (view: SideView) => {
    setLayout((value) =>
      value.view === view ? { ...value, sideOpen: !value.sideOpen } : { ...value, view, sideOpen: true },
    );
  };

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-[var(--workbench-bg)]">
      <Topbar
        current={current}
        workspaces={workspaces.data ?? []}
        sideOpen={layout.sideOpen}
        aiOpen={layout.aiOpen}
        panelOpen={layout.panelOpen}
        onMenu={() => setMobileOpen(true)}
        onCommand={() => setCommandOpen(true)}
        onOpenScm={() => setLayout((value) => ({ ...value, view: "scm", sideOpen: true }))}
        onToggleSide={() => setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }))}
        onToggleAi={() => setLayout((value) => ({ ...value, aiOpen: !value.aiOpen }))}
        onTogglePanel={() => setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }))}
      />
      {/* 通栏分栏：各区之间只靠 1px 描边分隔，没有卡片间距与圆角，工作台读起来是一个整体。 */}
      <div className="flex min-h-0 flex-1">
        {narrow ? null : (
          <ActivityBar
            workspaceId={current?.id}
            activeView={layout.view}
            sideOpen={layout.sideOpen}
            onSelectView={selectView}
          />
        )}

        {layout.sideOpen && current && !narrow ? (
          <>
            <SidePanel
              workspace={current}
              view={layout.view}
              width={layout.sideWidth}
            />
            <Splitter
              onDrag={(clientX) =>
                setLayout((value) => ({
                  ...value,
                  sideWidth: Math.min(Math.max(clientX - 56, 200), 520),
                }))
              }
            />
          </>
        ) : null}

        <div className="flex min-w-0 flex-1">
            <div className="flex min-w-0 flex-1 flex-col">
              <main className="relative min-h-0 flex-1 overflow-hidden bg-[var(--surface-raised)]">
                {missing ? (
                  <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
                    <AlertTriangle className="h-8 w-8 text-amber" />
                    <div className="text-ui text-slate-300">{t("shell.workspaceMissing")}</div>
                    <Button variant="secondary" onClick={() => window.location.assign("/workspaces")}>
                      {t("shell.backToWorkspaces")}
                    </Button>
                  </div>
                ) : (
                  <Suspense fallback={<PageLoading label={t("common.loading")} />}>
                    <Outlet
                      context={{
                        workspace: current,
                        openAi: () =>
                          setLayout((value) => (value.aiOpen ? value : { ...value, aiOpen: true })),
                        openQuickOpen: () => {
                          if (current) setQuickOpen(true);
                        },
                        openCommandPalette: () => setCommandOpen(true),
                        togglePanel: () =>
                          setLayout((value) => ({ ...value, panelOpen: !value.panelOpen })),
                        openScm: () =>
                          setLayout((value) => ({ ...value, view: "scm", sideOpen: true })),
                      }}
                    />
                  </Suspense>
                )}
              </main>

              {layout.panelOpen && current ? (
                <>
                  <HorizontalSplitter
                    onDrag={(clientY) =>
                      setLayout((value) => ({
                        ...value,
                        panelHeight: Math.min(Math.max(window.innerHeight - clientY - 24, 120), 520),
                      }))
                    }
                  />
                  <BottomPanel
                    workspaceId={current.id}
                    height={layout.panelHeight}
                    onClose={() => setLayout((value) => ({ ...value, panelOpen: false }))}
                  />
                </>
              ) : null}
            </div>

            {current ? (
              <>
                {layout.aiOpen && !narrow ? (
                  <Splitter
                    onDrag={(clientX) =>
                      setLayout((value) => ({
                        ...value,
                        aiWidth: Math.min(
                          Math.max(window.innerWidth - clientX, MIN_AI_WIDTH),
                          MAX_AI_WIDTH,
                        ),
                      }))
                    }
                  />
                ) : null}
                <div className={cn(narrow && layout.aiOpen ? "fixed inset-0 z-40 flex" : "contents")}>
                <AiPanel
                  workspaceId={current.id}
                  workspaceName={current.name}
                  hasIndex={Boolean(current.active_index_job_id)}
                  width={narrow ? Math.min(window.innerWidth, 420) : layout.aiWidth}
                  open={layout.aiOpen}
                  reviewMode={reviewMode}
                  onToggleReview={reviewMode ? exitReview : enterReview}
                  onClose={() => setLayout((value) => ({ ...value, aiOpen: false }))}
                />
                </div>
              </>
            ) : null}
        </div>
      </div>

      <StatusBar
        current={current}
        branch={git.data?.available ? git.data.branch : undefined}
        changesCount={git.data?.available ? git.data.changes.length : 0}
        activePath={activePath}
        panelOpen={layout.panelOpen}
        aiOpen={layout.aiOpen}
        onOpenScm={() => setLayout((value) => ({ ...value, view: "scm", sideOpen: true }))}
        onTogglePanel={() => setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }))}
        onToggleAi={() => setLayout((value) => ({ ...value, aiOpen: !value.aiOpen }))}
      />

      <CommandPalette
        open={commandOpen}
        onOpenChange={setCommandOpen}
        current={current}
        workspaces={workspaces.data ?? []}
        onOpenAi={() =>
          setLayout((value) => (value.aiOpen ? value : { ...value, aiOpen: true }))
        }
        onOpenDocs={() =>
          setLayout((value) => ({ ...value, view: "docs", sideOpen: true }))
        }
        onToggleSide={() =>
          setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }))
        }
        onTogglePanel={() =>
          setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }))
        }
        onToggleAi={() =>
          setLayout((value) => ({ ...value, aiOpen: !value.aiOpen }))
        }
      />
      <SearchDialog open={searchOpen} onOpenChange={setSearchOpen} workspaceId={current?.id} />
      <QuickOpenDialog
        open={quickOpen}
        onOpenChange={setQuickOpen}
        workspaceId={current?.id}
      />
      <SettingsDialog workspace={current} />
      <AddWorkspaceDialog open={addWorkspaceOpen} onOpenChange={setAddWorkspaceOpen} />
      <ShortcutsDialog
        open={shortcutsOpen}
        onOpenChange={useShortcutsDialog.getState().setOpen}
      />

      {mobileOpen ? (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="absolute inset-0 bg-black/50" onClick={() => setMobileOpen(false)} />
          <div className="relative z-10 flex h-full bg-ink-900">
            <ActivityBar
              workspaceId={current?.id}
              activeView={layout.view}
              sideOpen
              onSelectView={(view) => {
                setLayout((value) => ({ ...value, view, sideOpen: true }));
              }}
            />
            <SidePanel
              workspace={current}
              view={layout.view}
              width={280}
            />
          </div>
        </div>
      ) : null}
    </div>
  );
}
