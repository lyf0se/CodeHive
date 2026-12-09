import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface PaneHeaderTab {
  value: string;
  label: ReactNode;
}

/**
 * 统一面板标题栏：标题、计数、可选分段切换、右侧图标操作。
 * 标题用「字重 + 弱化色」区分层级，不用大写加宽字距；
 * 分段控件是唯一带底槽的选择器，图标操作保持无边框。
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
        // 标题栏用面板色 + 底部 1px 高光：与内容区拉开一个色阶，成为明确的分界
        "flex h-9 shrink-0 items-center gap-2 border-b border-line bg-[var(--surface-panel)] px-2.5 shadow-[inset_0_-1px_0_0_var(--surface-highlight)]",
        className,
      )}
    >
      {tabs ? (
        <div
          role="group"
          aria-label={tabs.ariaLabel}
          className="flex h-6 items-center gap-0.5 rounded-md bg-[var(--surface-sunken)] p-0.5"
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
                  "h-5 cursor-pointer rounded px-2 text-micro font-medium transition-colors duration-150",
                  active
                    ? "bg-[var(--surface-active)] text-slate-100"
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
                "min-w-0 truncate text-ui font-semibold text-slate-300",
                titleClassName,
              )}
            >
              {title}
            </span>
          ) : null}
          {count !== undefined ? (
            <span className="shrink-0 tabular-nums text-micro text-slate-500">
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

/** 面板标题栏专用轻量图标按钮：28px 命中区，激活态用强调色文字 + 淡底。 */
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
        "inline-flex h-7 w-7 cursor-pointer items-center justify-center gap-1 rounded-md transition-colors duration-150 active:scale-[0.95]",
        pressed
          ? "bg-accent/15 text-accent-soft"
          : "text-slate-500 hover:bg-[var(--surface-hover)] hover:text-slate-200",
        className,
      )}
    >
      {children}
    </button>
  );
}
