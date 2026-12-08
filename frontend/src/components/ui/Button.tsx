import { forwardRef } from "react";
import type { ButtonHTMLAttributes } from "react";
import { Loader2 } from "lucide-react";

import { cn } from "@/lib/utils";

type Variant = "primary" | "secondary" | "ghost" | "danger" | "outline";
type Size = "sm" | "md" | "icon";

/*
 * 按钮层级：
 *  primary   —— 每个区块至多一个，承载主流程动作
 *  secondary —— 常规动作（描边 + 抬升底）
 *  ghost     —— 面板内的图标与低优动作
 *  outline   —— 次要但需要边界感的动作
 *  danger    —— 破坏性动作
 */
const variants: Record<Variant, string> = {
  primary:
    "bg-[var(--accent-solid)] text-white hover:bg-[var(--accent-solid-hover)] border border-transparent font-semibold",
  secondary:
    "bg-[var(--surface-raised)] text-slate-200 border border-line hover:border-line-strong hover:bg-[var(--surface-hover)]",
  ghost: "text-slate-400 hover:text-slate-100 hover:bg-[var(--surface-hover)]",
  danger: "bg-rose/10 text-rose border border-rose/30 hover:bg-rose/15 hover:border-rose/45",
  outline:
    "border border-line-strong text-slate-300 hover:border-accent/50 hover:text-accent",
};

const sizes: Record<Size, string> = {
  sm: "h-7 px-2.5 text-meta gap-1.5 rounded-md",
  md: "h-8 px-3.5 text-ui gap-2 rounded-md",
  icon: "h-7 w-7 rounded-md justify-center",
};

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;
  loading?: boolean;
}

/**
 * 统一动作按钮：过渡只驱动颜色与 transform（不写 transition-all），
 * 按压回弹用 transform，焦点环只出现在键盘导航时。
 */
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant = "secondary", size = "md", loading, children, disabled, ...props }, ref) => (
    <button
      ref={ref}
      disabled={disabled || loading}
      className={cn(
        "inline-flex cursor-pointer items-center justify-center whitespace-nowrap transition-[color,background-color,border-color,transform,filter] duration-150 outline-none active:scale-[0.98] focus-visible:ring-2 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-45 disabled:active:scale-100",
        variants[variant],
        sizes[size],
        className,
      )}
      {...props}
    >
      {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
      {children}
    </button>
  ),
);

Button.displayName = "Button";
