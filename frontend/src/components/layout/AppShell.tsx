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
import { usePresentationStore } from "@/store/presentation";
import { useWorkspaceStore } from "@/store/workspace";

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
        parsed.view === "runs" ||
        parsed.view === "scm" ||
        parsed.view === "tests"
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

function Splitter({ onDrag }: { onDrag: (client: number) => void }) {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      onPointerDown={(event) => event.currentTarget.setPointerCapture(event.pointerId)}
      onPointerMove={(event) => {
        if (event.buttons === 1) onDrag(event.clientX);
      }}
      className="w-1 shrink-0 cursor-col-resize rounded-full bg-transparent transition hover:bg-accent/30"
    />
  );
}

function HorizontalSplitter({ onDrag }: { onDrag: (clientY: number) => void }) {
  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      onPointerDown={(event) => event.currentTarget.setPointerCapture(event.pointerId)}
      onPointerMove={(event) => {
        if (event.buttons === 1) onDrag(event.clientY);
      }}
      className="h-1 shrink-0 cursor-row-resize rounded-full bg-transparent transition hover:bg-accent/30"
    />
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
  const missing = Boolean(workspaceId) && workspaces.isSuccess && !current;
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

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      const meta = event.metaKey || event.ctrlKey;
      const key = event.key.toLowerCase();
      if (meta && event.altKey && key === "p") {
        event.preventDefault();
        usePresentationStore.getState().toggle();
        return;
      }
      if (!meta) return;
      if (event.shiftKey && key === "p") {
        event.preventDefault();
        setCommandOpen(true);
        return;
      }
      if (key === "k") {
        event.preventDefault();
        if (current) setSearchOpen((value) => !value);
      } else if (key === "p") {
        event.preventDefault();
        if (current) setQuickOpen(true);
      } else if (key === "b") {
        event.preventDefault();
        setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }));
      } else if (key === "j") {
        event.preventDefault();
        setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }));
      } else if (key === "i") {
        event.preventDefault();
        if (current) setLayout((value) => ({ ...value, aiOpen: !value.aiOpen }));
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
    <div className="flex h-dvh flex-col gap-1.5 overflow-hidden bg-ink-950 p-1.5">
      <div className="flex min-h-0 flex-1 gap-1.5">
        <ActivityBar
          workspaceId={current?.id}
          activeView={layout.view}
          sideOpen={layout.sideOpen}
          onSelectView={selectView}
        />

        {layout.sideOpen && current ? (
          <>
            <SidePanel
              workspace={current}
              view={layout.view}
              width={layout.sideWidth}
              onClose={() => setLayout((value) => ({ ...value, sideOpen: false }))}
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

        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <Topbar
            current={current}
            workspaces={workspaces.data ?? []}
            sideOpen={layout.sideOpen}
            aiOpen={layout.aiOpen}
            panelOpen={layout.panelOpen}
            onMenu={() => setMobileOpen(true)}
            onSearch={() => setSearchOpen(true)}
            onToggleSide={() => setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }))}
            onToggleAi={() => setLayout((value) => ({ ...value, aiOpen: !value.aiOpen }))}
            onTogglePanel={() => setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }))}
          />

          <div className="flex min-h-0 flex-1 gap-1.5">
            <div className="flex min-w-0 flex-1 flex-col gap-1.5">
              <main className="relative min-h-0 flex-1 overflow-hidden rounded-xl border border-line bg-ink-950">
                {missing ? (
                  <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
                    <AlertTriangle className="h-8 w-8 text-amber" />
                    <div className="text-sm text-slate-300">{t("shell.workspaceMissing")}</div>
                    <Button variant="secondary" onClick={() => window.location.assign("/workspaces")}>
                      {t("shell.backToWorkspaces")}
                    </Button>
                  </div>
                ) : (
                  <Suspense fallback={<PageLoading label={t("common.loading")} />}>
                    <Outlet context={{ workspace: current }} />
                  </Suspense>
                )}
              </main>

              {layout.panelOpen && current ? (
                <>
                  <HorizontalSplitter
                    onDrag={(clientY) =>
                      setLayout((value) => ({
                        ...value,
                        panelHeight: Math.min(Math.max(window.innerHeight - clientY - 36, 120), 520),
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
                {layout.aiOpen ? (
                  <Splitter
                    onDrag={(clientX) =>
                      setLayout((value) => ({
                        ...value,
                        aiWidth: Math.min(
                          Math.max(window.innerWidth - clientX - 10, MIN_AI_WIDTH),
                          MAX_AI_WIDTH,
                        ),
                      }))
                    }
                  />
                ) : null}
                <AiPanel
                  workspaceId={current.id}
                  workspaceName={current.name}
                  hasIndex={Boolean(current.active_index_job_id)}
                  width={layout.aiWidth}
                  open={layout.aiOpen}
                  reviewMode={reviewMode}
                  onToggleReview={reviewMode ? exitReview : enterReview}
                  onClose={() => setLayout((value) => ({ ...value, aiOpen: false }))}
                />
              </>
            ) : null}
          </div>
        </div>
      </div>

      <StatusBar workspace={current} />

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

      {mobileOpen ? (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="absolute inset-0 bg-black/50" onClick={() => setMobileOpen(false)} />
          <div className="relative z-10 flex h-full">
            <SidePanel
              workspace={current}
              view={layout.view}
              width={280}
              onClose={() => setMobileOpen(false)}
            />
          </div>
        </div>
      ) : null}
    </div>
  );
}
