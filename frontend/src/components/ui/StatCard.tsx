import type { LucideIcon } from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * 核心指标卡：标签 + 大号数字 + 一句说明。
 * 不用装饰性光斑与顶部高光条，数字本身是唯一的主角；
 * 数字走 tabular-nums，刷新时不会左右跳动。
 * 悬浮时只做 1px 抬升与描边提亮（lift-on-hover 只动 transform 与颜色，
 * 不动 box-shadow，避免整块重绘）。
 */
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
    <div className={cn("panel lift-on-hover p-4", className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-micro font-medium text-slate-500">{label}</span>
        {Icon ? <Icon className={cn("h-3.5 w-3.5 shrink-0", accent)} /> : null}
      </div>
      {/* key 随数值变化：数值刷新时数字重新挂载，触发一次轻微上浮入场 */}
      <div
        key={String(value)}
        className="value-tick mt-2 text-2xl font-semibold tracking-[-0.02em] tabular-nums text-slate-100"
      >
        {value}
      </div>
      {hint ? <div className="mt-1 text-micro text-slate-500">{hint}</div> : null}
    </div>
  );
}
