import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface PaneHeaderTab {
  value: string;
  label: ReactNode;
}

/**
 * 统一面板标题栏：标题、计数、可选分段切换、右侧图标操作。
 * 保持一致的 36px 高度、细腻内底色与精致分段控件。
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
        "flex h-9 shrink-0 items-center gap-2 border-b border-line bg-ink-900/50 px-2.5",
        className,
      )}
    >
      {tabs ? (
        <div
          role="group"
          aria-label={tabs.ariaLabel}
          className="flex h-6 items-center gap-0.5 rounded-lg border border-line bg-ink-950/60 p-0.5"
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
                  "h-5 cursor-pointer rounded-md px-2 text-micro font-medium transition",
                  active
                    ? "bg-white/[0.09] text-slate-100 shadow-xs"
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
                "min-w-0 truncate font-mono text-micro font-medium uppercase tracking-[0.12em] text-slate-400",
                titleClassName,
              )}
            >
              {title}
            </span>
          ) : null}
          {count !== undefined ? (
            <span className="shrink-0 rounded-md border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-tiny text-slate-400">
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

/** 面板标题栏专用轻量图标按钮。 */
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
        "inline-flex cursor-pointer items-center gap-1 rounded-md p-1.5 transition active:scale-[0.95] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/45",
        pressed
          ? "bg-accent/15 text-accent-soft"
          : "text-slate-500 hover:bg-white/[0.06] hover:text-slate-200",
        className,
      )}
    >
      {children}
    </button>
  );
}
