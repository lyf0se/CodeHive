import { Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { Outlet, useLocation, useMatch } from "react-router-dom";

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
 * 拖拽期间把宽度写进 CSS 变量（--side-w / --ai-w / --panel-h），
 * 面板用 `width: var(--side-w)` 读取，拖拽时不再经过 React 渲染。
 *
 * 旧实现每个 pointermove 都 setLayout：整棵 AppShell 重渲染、localStorage 写一次、
 * 再派发一个 resize 事件（Monaco 的 automaticLayout 会跟着重排），一次拖拽能掉到十几帧。
 * 现在 pointermove 只记账，rAF 里最多每帧写一次样式；React 状态与 localStorage
 * 留到松手时提交一次。
 */
function useDragWidth(
  apply: (client: number) => void,
  onCommit: (client: number) => void,
): { dragging: boolean; start: (client: number) => void; move: (client: number) => void; end: () => void } {
  const [dragging, setDragging] = useState(false);
  const pendingRef = useRef<number | null>(null);
  const latestRef = useRef(0);
  const rafRef = useRef<number | null>(null);

  const start = useCallback((client: number) => {
    latestRef.current = client;
    pendingRef.current = null;
    setDragging(true);
  }, []);

  const move = useCallback(
    (client: number) => {
      latestRef.current = client;
      if (rafRef.current !== null) return;
      rafRef.current = window.requestAnimationFrame(() => {
        rafRef.current = null;
        apply(latestRef.current);
      });
    },
    [apply],
  );

  const end = useCallback(() => {
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    setDragging(false);
    // 指针可能停在最后一次 rAF 之后的坐标上，松手时按最终位置补一次。
    onCommit(latestRef.current);
  }, [onCommit]);

  useEffect(
    () => () => {
      if (rafRef.current !== null) window.cancelAnimationFrame(rafRef.current);
    },
    [],
  );

  return { dragging, start, move, end };
}

/**
 * 竖向分隔条：拖动调整左右两栏宽度。
 *
 * 视觉上只有 1px（就是两栏之间的描边，不占留白），
 * 但命中区是 9px 宽的透明条 —— 1px 宽几乎点不中，也没法预览「这里能拖」。
 * 鼠标放上去时中间浮现一个胶囊形握把，拖拽时握把加粗并保持高亮。
 */
function Splitter({
  dragging,
  onStart,
  onMove,
  onEnd,
}: {
  dragging: boolean;
  onStart: (client: number) => void;
  onMove: (client: number) => void;
  onEnd: () => void;
}) {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="调整左右栏宽度"
      onPointerDown={(event) => {
        onStart(event.clientX);
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerUp={onEnd}
      onPointerCancel={onEnd}
      onPointerMove={(event) => {
        if (event.buttons === 1) onMove(event.clientX);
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
function HorizontalSplitter({
  dragging,
  onStart,
  onMove,
  onEnd,
}: {
  dragging: boolean;
  onStart: (client: number) => void;
  onMove: (client: number) => void;
  onEnd: () => void;
}) {
  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      aria-label="调整上下栏高度"
      onPointerDown={(event) => {
        onStart(event.clientY);
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerUp={onEnd}
      onPointerCancel={onEnd}
      onPointerMove={(event) => {
        if (event.buttons === 1) onMove(event.clientY);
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
  // 三档响应式断点：
  // - >= 1024px：左侧栏 + 主区 + 右侧 AI 助手三栏并排；
  // - 768px ~ 1023px（半屏）：左侧栏收进抽屉，主区与 AI 助手继续两栏并排；
  // - < 768px（窄屏）：左右侧均以顶栏下方的滑出抽屉展示，互斥且保留顶栏完整可点。
  const [narrowSide, setNarrowSide] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 1024,
  );
  const [aiOverlay, setAiOverlay] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 768,
  );
  useEffect(() => {
    const sideQuery = window.matchMedia("(max-width: 1023px)");
    const aiQuery = window.matchMedia("(max-width: 767px)");
    const sync = () => {
      setNarrowSide(sideQuery.matches);
      setAiOverlay(aiQuery.matches);
      if (!sideQuery.matches) {
        setMobileOpen(false);
      }
    };
    sync();
    sideQuery.addEventListener("change", sync);
    aiQuery.addEventListener("change", sync);
    return () => {
      sideQuery.removeEventListener("change", sync);
      aiQuery.removeEventListener("change", sync);
    };
  }, []);

  useEffect(() => {
    if (!mobileOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen]);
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

  // Diff 选区点“问 AI”时，确保右侧对话面板已经打开（窄屏下同步收起左侧抽屉）。
  useEffect(() => {
    if (!chatDraft) return;
    if (aiOverlay) setMobileOpen(false);
    setLayout((value) => (value.aiOpen ? value : { ...value, aiOpen: true }));
  }, [chatDraft, aiOverlay]);

  // 布局尺寸同时写进 CSS 变量：面板用 var(--side-w) 等读取，
  // 拖拽时改的是变量而不是 React state（见 useDragWidth）。
  const shellRef = useRef<HTMLDivElement>(null);

  const sideDrag = useDragWidth(
    useCallback((clientX: number) => {
      shellRef.current?.style.setProperty("--side-w", `${Math.min(Math.max(clientX - 56, 200), 520)}px`);
    }, []),
    useCallback((clientX: number) => {
      setLayout((value) => ({
        ...value,
        sideWidth: Math.min(Math.max(clientX - 56, 200), 520),
      }));
    }, []),
  );
  const aiDrag = useDragWidth(
    useCallback((clientX: number) => {
      shellRef.current?.style.setProperty(
        "--ai-w",
        `${Math.min(Math.max(window.innerWidth - clientX, MIN_AI_WIDTH), MAX_AI_WIDTH)}px`,
      );
    }, []),
    useCallback((clientX: number) => {
      setLayout((value) => ({
        ...value,
        aiWidth: Math.min(Math.max(window.innerWidth - clientX, MIN_AI_WIDTH), MAX_AI_WIDTH),
      }));
    }, []),
  );
  const panelDrag = useDragWidth(
    useCallback((clientY: number) => {
      shellRef.current?.style.setProperty(
        "--panel-h",
        `${Math.min(Math.max(window.innerHeight - clientY - 24, 120), 520)}px`,
      );
    }, []),
    useCallback((clientY: number) => {
      setLayout((value) => ({
        ...value,
        panelHeight: Math.min(Math.max(window.innerHeight - clientY - 24, 120), 520),
      }));
    }, []),
  );

  // 状态提交后把最终值同步回 CSS 变量（拖拽中变量已由 rAF 写入，这里只是兜底对齐），
  // 并根据当前是否半屏钳制 AI 面板最大宽度，防止缩窄窗口时压垮主编辑区。
  useLayoutEffect(() => {
    const node = shellRef.current;
    if (!node) return;
    node.style.setProperty("--side-w", `${layout.sideWidth}px`);
    node.style.setProperty("--ai-w", `${layout.aiWidth}px`);
    node.style.setProperty("--ai-max-w", narrowSide ? "46vw" : "50vw");
    node.style.setProperty("--panel-h", `${layout.panelHeight}px`);
  }, [layout.sideWidth, layout.aiWidth, layout.panelHeight, narrowSide]);

  // 拖拽中暂停 resize 派发：Monaco 的 automaticLayout 每帧重排会让拖拽掉帧，
  // 松手后的那一次提交才通知画布类组件重新适配。
  const dragging = sideDrag.dragging || aiDrag.dragging || panelDrag.dragging;
  const draggingRef = useRef(false);
  draggingRef.current = dragging;

  useEffect(() => {
    try {
      window.localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout));
    } catch {
      /* private mode */
    }
    // 侧栏/面板开合会改变编辑区宽度；通知画布类组件（React Flow、Monaco）重新适配。
    if (draggingRef.current) return;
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
          if (narrowSide) {
            setMobileOpen((prev) => {
              const next = !prev;
              if (next && aiOverlay) {
                setLayout((value) => ({ ...value, aiOpen: false }));
              }
              return next;
            });
          } else {
            setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }));
          }
          break;
        case "togglePanel":
          setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }));
          break;
        case "toggleAi":
        case "toggleRightSidebar":
          if (current) {
            setLayout((value) => {
              const next = !value.aiOpen;
              if (next && aiOverlay) setMobileOpen(false);
              return { ...value, aiOpen: next };
            });
          }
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
            if (aiOverlay) setMobileOpen(false);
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
  }, [current, narrowSide, aiOverlay]);

  if (workspaces.isLoading) {
    return <AppShellSkeleton />;
  }

  const selectView = (view: SideView) => {
    setLayout((value) =>
      value.view === view ? { ...value, sideOpen: !value.sideOpen } : { ...value, view, sideOpen: true },
    );
  };

  return (
    <div
      ref={shellRef}
      className="flex h-dvh flex-col overflow-hidden bg-[var(--workbench-bg)]"
    >
      <Topbar
        current={current}
        workspaces={workspaces.data ?? []}
        sideOpen={narrowSide ? mobileOpen : layout.sideOpen}
        aiOpen={layout.aiOpen}
        panelOpen={layout.panelOpen}
        onMenu={() =>
          setMobileOpen((prev) => {
            const next = !prev;
            if (next && aiOverlay) {
              setLayout((value) => ({ ...value, aiOpen: false }));
            }
            return next;
          })
        }
        onCommand={() => setCommandOpen(true)}
        onOpenScm={() => {
          if (narrowSide) {
            if (aiOverlay) setLayout((value) => ({ ...value, aiOpen: false }));
            setMobileOpen(true);
            setLayout((value) => ({ ...value, view: "scm", sideOpen: true }));
          } else {
            setLayout((value) => ({ ...value, view: "scm", sideOpen: true }));
          }
        }}
        onToggleSide={() => setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }))}
        onToggleAi={() =>
          setLayout((value) => {
            const next = !value.aiOpen;
            if (next && aiOverlay) setMobileOpen(false);
            return { ...value, aiOpen: next };
          })
        }
        onTogglePanel={() => setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }))}
      />
      {/* 通栏分栏：各区之间只靠 1px 描边分隔，没有卡片间距与圆角，工作台读起来是一个整体。 */}
      <div className="flex min-h-0 flex-1">
        {narrowSide ? null : (
          <ActivityBar
            workspaceId={current?.id}
            activeView={layout.view}
            sideOpen={layout.sideOpen}
            onSelectView={selectView}
          />
        )}

        {layout.sideOpen && current && !narrowSide ? (
          <>
            <SidePanel
              workspace={current}
              view={layout.view}
            />
            <Splitter
              dragging={sideDrag.dragging}
              onStart={sideDrag.start}
              onMove={sideDrag.move}
              onEnd={sideDrag.end}
            />
          </>
        ) : null}

        <div className="flex min-w-0 flex-1">
            <div className="flex min-w-0 flex-1 flex-col">
              <main className="workbench-ambient relative min-h-0 flex-1 overflow-hidden bg-[var(--surface-raised)]">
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
                        openAi: () => {
                          if (aiOverlay) setMobileOpen(false);
                          setLayout((value) => (value.aiOpen ? value : { ...value, aiOpen: true }));
                        },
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
                    dragging={panelDrag.dragging}
                    onStart={panelDrag.start}
                    onMove={panelDrag.move}
                    onEnd={panelDrag.end}
                  />
                  <BottomPanel
                    workspaceId={current.id}
                    onClose={() => setLayout((value) => ({ ...value, panelOpen: false }))}
                  />
                </>
              ) : null}
            </div>

            {current ? (
              <>
                {layout.aiOpen && !aiOverlay ? (
                  <Splitter
                    dragging={aiDrag.dragging}
                    onStart={aiDrag.start}
                    onMove={aiDrag.move}
                    onEnd={aiDrag.end}
                  />
                ) : null}
                <div
                  data-testid={aiOverlay && layout.aiOpen ? "ai-drawer-overlay" : undefined}
                  className={cn(
                    aiOverlay && layout.aiOpen
                      ? "fixed inset-x-0 top-11 bottom-0 z-40 flex justify-end"
                      : "contents",
                  )}
                  // 极窄屏（<768px）下 AI 面板作为顶栏下方的右侧抽屉展开，带半透明遮罩与平滑限宽。
                  style={
                    aiOverlay
                      ? ({
                          "--ai-w": "min(420px, calc(100vw - 24px))",
                          "--ai-max-w": "calc(100vw - 24px)",
                        } as React.CSSProperties)
                      : undefined
                  }
                >
                  {aiOverlay && layout.aiOpen ? (
                    <div
                      data-testid="ai-drawer-backdrop"
                      className="absolute inset-0 bg-black/35 backdrop-blur-[1px]"
                      onClick={() => setLayout((value) => ({ ...value, aiOpen: false }))}
                    />
                  ) : null}
                  <div
                    className={cn(
                      aiOverlay && layout.aiOpen
                        ? "relative z-10 ml-auto flex h-full shrink-0 border-l border-line-strong shadow-[var(--shadow-panel)]"
                        : "contents",
                    )}
                  >
                    <AiPanel
                      workspaceId={current.id}
                      workspaceName={current.name}
                      hasIndex={Boolean(current.active_index_job_id)}
                      width={aiOverlay ? Math.min(window.innerWidth - 24, 420) : layout.aiWidth}
                      open={layout.aiOpen}
                      onClose={() => setLayout((value) => ({ ...value, aiOpen: false }))}
                    />
                  </div>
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
        <div
          data-testid="side-drawer-overlay"
          className="fixed inset-x-0 top-11 bottom-0 z-40 flex lg:hidden"
        >
          <div
            data-testid="side-drawer-backdrop"
            className="absolute inset-0 bg-black/35 backdrop-blur-[1px]"
            onClick={() => setMobileOpen(false)}
          />
          <div className="relative z-10 flex h-full max-w-[calc(100vw-24px)] border-r border-line-strong bg-ink-900 shadow-[var(--shadow-panel)]">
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
            />
          </div>
        </div>
      ) : null}
    </div>
  );
}
