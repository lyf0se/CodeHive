import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * 统一空态视图：图标 + 标题 + 一句说明 + 可选主动作。
 * 不套面板边框：空态本身就是「这里还没有内容」，再画一个框只会增加噪音。
 */
export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
  className,
}: {
  icon: LucideIcon;
  title: string;
  description?: string;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center px-6 py-12 text-center",
        className,
      )}
    >
      <div className="mb-3.5 flex h-10 w-10 items-center justify-center rounded-lg border border-line bg-[var(--surface-sunken)] text-slate-400">
        <Icon className="h-5 w-5" />
      </div>
      <div className="text-ui font-semibold text-slate-100">{title}</div>
      {description ? (
        <p className="mt-1.5 max-w-sm text-meta leading-relaxed text-slate-400">{description}</p>
      ) : null}
      {action ? <div className="mt-5">{action}</div> : null}
    </div>
  );
}
