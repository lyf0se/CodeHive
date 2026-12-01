import type { LucideIcon } from "lucide-react";

import { cn } from "@/lib/utils";

/** 核心指标卡：带顶部微光高光条、图标底座与等宽数字展示。 */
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
        "panel group relative overflow-hidden p-4 transition-all duration-200 hover:border-line-strong",
        className,
      )}
    >
      <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-accent/30 to-transparent opacity-60 transition-opacity group-hover:opacity-100" />
      <div className="pointer-events-none absolute -right-8 -top-10 h-24 w-24 rounded-full bg-accent/[0.05] blur-2xl transition group-hover:bg-accent/[0.1]" />
      <div className="flex items-start justify-between gap-2">
        <span className="mono-label">{label}</span>
        {Icon ? (
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-line bg-white/[0.03]">
            <Icon className={cn("h-3.5 w-3.5", accent)} />
          </div>
        ) : null}
      </div>
      <div className="mt-2.5 font-mono text-2xl font-semibold tracking-tight text-slate-100">
        {value}
      </div>
      {hint ? <div className="mt-1 text-meta text-slate-500">{hint}</div> : null}
    </div>
  );
}
