import { forwardRef } from "react";
import type { InputHTMLAttributes, TextareaHTMLAttributes } from "react";

import { cn } from "@/lib/utils";

// 输入控件用专用底色（--surface-input）与描边（--line-input）：
// 深色下比面板深一档（凹陷感），浅色下是白底 + 稍深描边（不靠压暗底色区分）。
// 聚焦光环只动 box-shadow 与 border-color，不触发布局。
const base =
  "w-full rounded-md border border-[var(--line-input)] bg-[var(--surface-input)] px-2.5 text-ui text-slate-200 placeholder:text-slate-500 outline-none transition-[border-color,box-shadow] duration-150 hover:border-line-strong focus:border-accent/60 focus:ring-2 focus:ring-accent/15 disabled:opacity-50";

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => (
    <input ref={ref} className={cn(base, "h-8", className)} {...props} />
  ),
);
Input.displayName = "Input";

export const Textarea = forwardRef<
  HTMLTextAreaElement,
  TextareaHTMLAttributes<HTMLTextAreaElement>
>(({ className, ...props }, ref) => (
  <textarea ref={ref} className={cn(base, "min-h-24 py-2 leading-relaxed", className)} {...props} />
));
Textarea.displayName = "Textarea";

export function Label({
  children,
  hint,
  className,
}: {
  children: React.ReactNode;
  hint?: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("mb-1.5 flex items-center justify-between", className)}>
      <span className="text-ui font-medium text-slate-300">
        {children}
      </span>
      {hint ? <span className="text-micro text-slate-500">{hint}</span> : null}
    </div>
  );
}
