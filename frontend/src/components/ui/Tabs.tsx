import { cn } from "@/lib/utils";

export interface TabItem {
  key: string;
  label: string;
  count?: number;
}

export function Tabs({
  items,
  value,
  onChange,
  className,
  compact,
}: {
  items: TabItem[];
  value: string;
  onChange: (key: string) => void;
  className?: string;
  compact?: boolean;
}) {
  return (
    <div
      className={cn(
        "inline-flex items-center gap-0.5 rounded-lg border border-line bg-ink-950/40 p-0.5",
        className,
      )}
    >
      {items.map((item) => (
        <button
          key={item.key}
          onClick={() => onChange(item.key)}
          className={cn(
            "rounded-md transition-colors",
            compact ? "px-2 py-1 text-[11px]" : "px-3 py-1.5 text-xs",
            value === item.key
              ? "bg-white/[0.08] text-slate-100"
              : "text-slate-500 hover:text-slate-300",
          )}
        >
          {item.label}
          {item.count !== undefined ? (
            <span className="ml-1.5 font-mono text-[10px] text-slate-600">{item.count}</span>
          ) : null}
        </button>
      ))}
    </div>
  );
}
