import type { LucideIcon } from "lucide-react";

import { cn } from "@/lib/utils";

export function StatCard({
  label,
  value,
  hint,
  icon: Icon,
  accent = "text-accent",
  className,
}: {
  label: string;
  value: string | number;
  hint?: string;
  icon?: LucideIcon;
  accent?: string;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "panel group relative overflow-hidden p-4 transition-colors hover:border-line-strong",
        className,
      )}
    >
      <div className="pointer-events-none absolute -right-8 -top-10 h-24 w-24 rounded-full bg-accent/[0.05] blur-2xl transition group-hover:bg-accent/[0.09]" />
      <div className="flex items-start justify-between">
        <span className="mono-label">{label}</span>
        {Icon ? <Icon className={cn("h-4 w-4 opacity-70", accent)} /> : null}
      </div>
      <div className="mt-3 font-mono text-2xl font-semibold tracking-tight text-slate-100">
        {value}
      </div>
      {hint ? <div className="mt-1 text-[11px] text-slate-500">{hint}</div> : null}
    </div>
  );
}
