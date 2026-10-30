import { useCallback, useEffect, useMemo, useRef } from "react";
import {
  Background,
  BackgroundVariant,
  ReactFlow,
  type Edge,
  type Node,
  type ReactFlowInstance,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import { useI18n } from "@/i18n";
import type { AgentStep } from "@/lib/types";
import { useThemeStore } from "@/store/theme";

const ROLES = [
  { key: "planner", label: "Planner", subKey: "agent.planner" },
  { key: "retriever", label: "Retriever", subKey: "agent.retriever" },
  { key: "analyzer", label: "Analyzer", subKey: "agent.analyzer" },
  { key: "reviewer", label: "Reviewer", subKey: "agent.reviewer" },
];

const SUPERVISOR_ROLE = {
  key: "supervisor",
  label: "Supervisor",
  subKey: "agent.supervisor",
};

const FLOW_COLORS = {
  dark: {
    completed: "#3fb950",
    running: "#58a6ff",
    failed: "#f85149",
    skipped: "#8b949e",
    pending: "#30363d",
    nodeBg: "#1c2128",
    edge: "#30363d",
    dots: "#30363d",
  },
  light: {
    completed: "#1a7f37",
    running: "#0969da",
    failed: "#cf222e",
    skipped: "#656d76",
    pending: "#d0d7de",
    nodeBg: "#ffffff",
    edge: "#d0d7de",
    dots: "#d0d7de",
  },
} as const;

export function AgentFlow({ steps, status }: { steps: AgentStep[]; status: string }) {
  const resolvedTheme = useThemeStore((state) => state.resolved);
  const colors = FLOW_COLORS[resolvedTheme];
  const { t } = useI18n();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const flowRef = useRef<ReactFlowInstance | null>(null);

  const { nodes, edges } = useMemo(() => {
    const lastStep: Record<string, AgentStep> = {};
    steps.forEach((step) => {
      lastStep[step.agent] = step;
    });

    const hasSupervisor = steps.some((step) => step.agent === "supervisor");
    const subagentKeys = Array.from(
      new Set(
        steps
          .map((step) => step.agent)
          .filter((agent) => agent.startsWith("subagent:")),
      ),
    );
    const displayRoles = hasSupervisor
      ? [
          SUPERVISOR_ROLE,
          ...subagentKeys.map((agent) => ({
            key: agent,
            label: agent.replace("subagent:", "Subagent · "),
            subKey: `agent.${agent.split(":")[1]}`,
          })),
        ]
      : ROLES;

    const nodes: Node[] = displayRoles.map((role, index) => {
      const step = lastStep[role.key];
      const stepStatus =
        step?.status ?? (status === "running" && index <= steps.length ? "running" : "pending");
      const color = colors[stepStatus as keyof typeof colors] ?? colors.pending;
      return {
        id: role.key,
        position: { x: index * 210, y: 0 },
        data: {
          label: (
            <div className="flex flex-col items-start gap-0.5 px-1 py-0.5 text-left">
              <div className="flex w-full items-center gap-1.5">
                <span
                  className="h-1.5 w-1.5 rounded-full"
                  style={{ backgroundColor: color }}
                />
                <span className="text-[11px] font-medium text-slate-200">{role.label}</span>
                <span className="ml-auto font-mono text-[8px] uppercase tracking-wide text-slate-500">
                  {stepStatus}
                </span>
              </div>
              <span className="font-mono text-[9px] text-slate-500">{t(role.subKey)}</span>
            </div>
          ),
        },
        width: 168,
        height: 50,
        measured: { width: 168, height: 50 },
        style: {
          width: 168,
          borderRadius: 10,
          border: `1px solid color-mix(in srgb, ${color} 33%, transparent)`,
          background: colors.nodeBg,
          boxShadow:
            stepStatus === "running"
              ? `0 0 22px -6px color-mix(in srgb, ${color} 53%, transparent)`
              : "none",
          padding: "6px 4px",
        },
      };
    });

    const edges: Edge[] = hasSupervisor
      ? subagentKeys.map((target) => ({
          id: `supervisor-${target}`,
          source: "supervisor",
          target,
          animated: status === "running",
          style: { stroke: colors.edge, strokeWidth: 1.2 },
        }))
      : ROLES.slice(0, -1).map((role, index) => ({
          id: `${role.key}-${ROLES[index + 1].key}`,
          source: role.key,
          target: ROLES[index + 1].key,
          animated: status === "running",
          style: { stroke: colors.edge, strokeWidth: 1.2 },
        }));

    return { nodes, edges };
  }, [steps, status, colors, t]);

  // 自己算视口：fitView 依赖 React Flow 的节点测量，在受控节点上偶尔拿不到尺寸，
  // 直接按布局常量缩放，容器宽度变化时重新计算。
  const applyViewport = useCallback(() => {
    const instance = flowRef.current;
    const element = containerRef.current;
    if (!instance || !element) return;
    const width = element.clientWidth;
    const height = element.clientHeight;
    if (!width || !height) return;
    const nodeWidth = 168;
    const nodeHeight = 50;
    const gap = 42;
    const count = Math.max(nodes.length, 1);
    const contentWidth = (count - 1) * (nodeWidth + gap) + nodeWidth;
    const pad = 16;
    const zoom = Math.max(
      0.2,
      Math.min(1, (width - pad * 2) / contentWidth, (height - pad * 2) / nodeHeight),
    );
    instance.setViewport({
      x: (width - contentWidth * zoom) / 2,
      y: (height - nodeHeight * zoom) / 2,
      zoom,
    });
  }, [nodes.length]);

  useEffect(() => {
    const element = containerRef.current;
    if (!element) return;
    applyViewport();
    const timer = window.setTimeout(applyViewport, 60);
    const observer = new ResizeObserver(applyViewport);
    observer.observe(element);
    return () => {
      window.clearTimeout(timer);
      observer.disconnect();
    };
  }, [applyViewport]);

  // 侧栏开合会改变容器宽度；后台标签页里 ResizeObserver 可能延迟，重渲染时再兜一次。
  useEffect(() => {
    applyViewport();
  });

  useEffect(() => {
    const handler = () => applyViewport();
    window.addEventListener("resize", handler);
    return () => window.removeEventListener("resize", handler);
  }, [applyViewport]);

  return (
    <div
      ref={containerRef}
      className="h-[168px] w-full overflow-hidden rounded-xl border border-line bg-ink-950/40"
    >
      <ReactFlow
        onInit={(instance) => {
          flowRef.current = instance;
          applyViewport();
          window.setTimeout(applyViewport, 60);
        }}
        minZoom={0.2}
        maxZoom={1}
        nodes={nodes}
        edges={edges}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        panOnDrag={false}
        zoomOnScroll={false}
        zoomOnPinch={false}
        zoomOnDoubleClick={false}
        preventScrolling={false}
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={18} size={1} color={colors.dots} />
      </ReactFlow>
    </div>
  );
}
