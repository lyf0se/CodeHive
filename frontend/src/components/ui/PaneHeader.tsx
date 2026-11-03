import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface PaneHeaderTab {
  value: string;
  label: ReactNode;
}

/**
 * 统一面板标题栏：标题、计数、可选 segmented、右侧图标操作。
 * 面板只负责内容；标题栏高度、边框和按钮间距保持一致。
 */
export function PaneHeader({
  icon,
  title,
  titleClassName,
  count,
  meta,
  tabs,
  actions,
  className,
}: {
  icon?: ReactNode;
  title?: ReactNode;
  titleClassName?: string;
  count?: number | string;
  meta?: ReactNode;
  tabs?: {
    value: string;
    options: PaneHeaderTab[];
    onChange: (value: string) => void;
    ariaLabel?: string;
  };
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex h-9 shrink-0 items-center gap-2 border-b border-line px-2.5",
        className,
      )}
    >
      {tabs ? (
        <div
          role="group"
          aria-label={tabs.ariaLabel}
          className="flex h-6 items-center gap-0.5 rounded-md border border-line bg-white/[0.02] p-0.5"
        >
          {tabs.options.map((option) => {
            const active = option.value === tabs.value;
            return (
              <button
                key={option.value}
                type="button"
                aria-pressed={active}
                onClick={() => tabs.onChange(option.value)}
                className={cn(
                  "h-5 rounded px-1.5 text-micro transition",
                  active
                    ? "bg-white/[0.06] text-slate-200"
                    : "text-slate-500 hover:text-slate-300",
                )}
              >
                {option.label}
              </button>
            );
          })}
        </div>
      ) : (
        <>
          {icon ? <span className="shrink-0">{icon}</span> : null}
          {title ? (
            <span
              className={cn(
                "min-w-0 truncate font-mono text-micro uppercase tracking-[0.14em] text-slate-500",
                titleClassName,
              )}
            >
              {title}
            </span>
          ) : null}
          {count !== undefined ? (
            <span className="shrink-0 rounded border border-line px-1 font-mono text-tiny text-slate-500">
              {count}
            </span>
          ) : null}
        </>
      )}
      {meta ? (
        <div className="flex min-w-0 flex-1 items-center gap-2">{meta}</div>
      ) : (
        <div className="flex-1" />
      )}
      {actions ? (
        <div className="flex shrink-0 items-center gap-0.5">{actions}</div>
      ) : null}
    </div>
  );
}

export function PaneHeaderButton({
  label,
  ariaLabel,
  onClick,
  pressed,
  children,
  className,
}: {
  label: string;
  ariaLabel?: string;
  onClick?: () => void;
  pressed?: boolean;
  children: ReactNode;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-label={ariaLabel ?? label}
      aria-pressed={pressed}
      className={cn(
        "inline-flex items-center gap-1 rounded p-1 transition",
        pressed
          ? "bg-accent/10 text-accent"
          : "text-slate-600 hover:text-slate-200",
        className,
      )}
    >
      {children}
    </button>
  );
}
