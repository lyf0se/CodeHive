import { forwardRef } from "react";
import type { ButtonHTMLAttributes } from "react";
import { Loader2 } from "lucide-react";

import { cn } from "@/lib/utils";

type Variant = "primary" | "secondary" | "ghost" | "danger" | "outline";
type Size = "sm" | "md" | "icon";

const variants: Record<Variant, string> = {
  primary:
    "bg-accent text-ink-950 hover:bg-accent-soft shadow-[var(--shadow-accent)] font-semibold border border-accent-soft/40",
  secondary:
    "bg-white/[0.05] text-slate-200 border border-line hover:bg-white/[0.09] hover:border-line-strong shadow-[inset_0_1px_0_0_var(--surface-highlight)]",
  ghost: "text-slate-400 hover:text-slate-100 hover:bg-white/[0.06]",
  danger: "bg-rose/10 text-rose border border-rose/30 hover:bg-rose/18 hover:border-rose/45",
  outline:
    "border border-line-strong text-slate-200 hover:border-accent/45 hover:bg-accent/[0.06] hover:text-accent",
};

const sizes: Record<Size, string> = {
  sm: "h-7 px-2.5 text-xs gap-1.5 rounded-lg",
  md: "h-9 px-4 text-[13px] gap-2 rounded-lg",
  icon: "h-8 w-8 rounded-lg justify-center",
};

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;
  loading?: boolean;
}

/** 统一动作按钮：具备触感按压回弹、明确焦点环与加载状态。 */
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant = "secondary", size = "md", loading, children, disabled, ...props }, ref) => (
    <button
      ref={ref}
      disabled={disabled || loading}
      className={cn(
        "inline-flex cursor-pointer items-center justify-center whitespace-nowrap transition-all duration-150 outline-none active:scale-[0.98] focus-visible:ring-2 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-45 disabled:active:scale-100",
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
