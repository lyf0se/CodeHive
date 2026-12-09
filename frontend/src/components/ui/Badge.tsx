import type { ReactNode } from "react";

import { cn, statusTone } from "@/lib/utils";

/**
 * 语义状态徽标：只用于「状态 / 语言 / 分支」这类真实语义信息，
 * 不用作装饰性标签。句首大写、不加宽字距，等宽族只留给代码与路径。
 */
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
        "inline-flex items-center gap-1.5 rounded-md border px-1.5 py-0.5 text-micro font-medium",
        tone ?? "border-line bg-[var(--surface-sunken)] text-slate-400",
        className,
      )}
    >
      {dot ? <span className="h-1.5 w-1.5 rounded-full bg-current" /> : null}
      {children}
    </span>
  );
}

/**
 * 任务与索引状态徽章：状态点 + 状态值。
 * 直接展示后端返回的原始状态值（completed / running / failed …），
 * 不做本地化：这些是接口字段名，开发者需要与 API 响应逐一对照，
 * 翻译反而会掩盖真实状态。状态色只落在点和文字上，底色保持克制。
 */
export function StatusBadge({ status, className }: { status: string; className?: string }) {
  return (
    <Badge
      tone={statusTone[status] ?? statusTone.pending}
      dot
      className={cn("font-mono", className)}
    >
      {status}
    </Badge>
  );
}
