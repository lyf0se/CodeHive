import { lazy } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navigate, Route, Routes } from "react-router-dom";

import { AppShell } from "@/components/layout/AppShell";
import { AppShellSkeleton } from "@/components/layout/AppShellSkeleton";
import { Button } from "@/components/ui/Button";
import SettingsPage from "@/features/settings/SettingsPage";
import TestsPage from "@/features/tests/TestsPage";
import WorkspacesPage from "@/features/workspaces/WorkspacesPage";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { useWorkspaceStore } from "@/store/workspace";

// Monaco, Recharts and React Flow are heavy: keep them out of the first load.
const CodeExplorerPage = lazy(() => import("@/features/explorer/CodeExplorerPage"));
const CodeMapPage = lazy(() => import("@/features/map/CodeMapPage"));
const MetricsPage = lazy(() => import("@/features/metrics/MetricsPage"));
const RunDetailPage = lazy(() => import("@/features/runs/RunDetailPage"));

function Landing() {
  const stored = useWorkspaceStore((state) => state.currentWorkspaceId);
  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: api.listWorkspaces });

  if (workspaces.isLoading) return <AppShellSkeleton />;
  const target =
    workspaces.data?.find((workspace) => workspace.id === stored) ?? workspaces.data?.[0];
  return <Navigate to={target ? `/w/${target.id}/code` : "/workspaces"} replace />;
}

function NotFound() {
  const { t } = useI18n();
  return (
    <div className="flex h-dvh flex-col items-center justify-center gap-3 bg-ink-950 text-center">
      <div className="font-mono text-5xl font-semibold text-accent">404</div>
      <div className="text-sm text-slate-400">{t("app.notFound")}</div>
      <Button variant="secondary" onClick={() => window.location.assign("/")}>
        {t("app.home")}
      </Button>
    </div>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<Landing />} />
      <Route element={<AppShell />}>
        <Route path="/workspaces" element={<WorkspacesPage />} />
        <Route path="/w/:workspaceId" element={<Navigate to="code" replace />} />
        <Route path="/w/:workspaceId/code" element={<CodeExplorerPage />} />
        <Route path="/w/:workspaceId/map" element={<CodeMapPage />} />
        <Route path="/w/:workspaceId/chat" element={<Navigate to="../code" relative="path" replace />} />
        <Route path="/w/:workspaceId/overview" element={<Navigate to="../code" relative="path" replace />} />
        <Route path="/w/:workspaceId/runs" element={<Navigate to="../code" relative="path" replace />} />
        <Route path="/w/:workspaceId/runs/:runId" element={<RunDetailPage />} />
        <Route path="/w/:workspaceId/tests" element={<TestsPage />} />
        <Route path="/w/:workspaceId/metrics" element={<MetricsPage />} />
        <Route path="/w/:workspaceId/settings" element={<SettingsPage />} />
      </Route>
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
