import type { ReactNode } from "react";

import { cn, statusTone } from "@/lib/utils";

export function Badge({
  children,
  tone,
  className,
  dot,
}: {
  children: ReactNode;
  tone?: string;
  className?: string;
  dot?: boolean;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-[10px] uppercase tracking-[0.1em]",
        tone ?? "border-line bg-white/5 text-slate-400",
        className,
      )}
    >
      {dot ? <span className="h-1.5 w-1.5 rounded-full bg-current" /> : null}
      {children}
    </span>
  );
}

export function StatusBadge({ status, className }: { status: string; className?: string }) {
  const labels: Record<string, string> = {
    queued: "queued",
    pending: "pending",
    running: "running",
    waiting_approval: "awaiting approval",
    completed: "completed",
    failed: "failed",
    cancelled: "cancelled",
    ready: "ready",
    indexing: "indexing",
    passed: "passed",
    error: "error",
    timeout: "timeout",
    none: "no index",
  };
  return (
    <Badge tone={statusTone[status] ?? statusTone.pending} dot className={className}>
      {labels[status] ?? status}
    </Badge>
  );
}
