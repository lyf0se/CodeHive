import { cn } from "@/lib/utils";

/**
 * Claude-style compact context gauge: a quiet ring whose arc tracks usage.
 * The numeric percentage lives in the button's tooltip, not in the layout.
 */
export function ContextRing({
  pct,
  size = 14,
  className,
}: {
  pct: number;
  size?: number;
  className?: string;
}) {
  const stroke = 1.5;
  const radius = (size - stroke) / 2;
  const circumference = 2 * Math.PI * radius;
  const clamped = Number.isFinite(pct) ? Math.min(100, Math.max(0, pct)) : 0;
  const dash = (clamped / 100) * circumference;

  return (
    <svg
      width={size}
      height={size}
      viewBox={`0 0 ${size} ${size}`}
      className={cn("-rotate-90", className)}
      aria-hidden="true"
      data-testid="context-ring"
    >
      <circle
        cx={size / 2}
        cy={size / 2}
        r={radius}
        fill="none"
        strokeWidth={stroke}
        className="stroke-slate-700"
      />
      <circle
        cx={size / 2}
        cy={size / 2}
        r={radius}
        fill="none"
        strokeWidth={stroke}
        strokeLinecap="round"
        strokeDasharray={`${dash} ${circumference - dash}`}
        className="stroke-accent transition-[stroke-dasharray]"
      />
    </svg>
  );
}
