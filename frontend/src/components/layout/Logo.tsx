import { useId } from "react";
import { cn } from "@/lib/utils";

/** CodeHive 品牌蜂巢徽标：双层六边形智核结构，支持脉冲态指示运行中。 */
export function Logo({
  size = 30,
  pulse = false,
  className,
}: {
  size?: number;
  pulse?: boolean;
  className?: string;
}) {
  const gradId = useId();
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      className={cn("shrink-0", className)}
      aria-hidden
    >
      <defs>
        <linearGradient id={gradId} x1="10" y1="6" x2="54" y2="58" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="var(--color-accent-soft)" />
          <stop offset="100%" stopColor="var(--color-accent)" stopOpacity="0.65" />
        </linearGradient>
      </defs>
      <path
        d="M32 6 54 18.7v26.6L32 58 10 45.3V18.7L32 6Z"
        fill="color-mix(in srgb, var(--color-accent) 6%, transparent)"
        stroke={`url(#${gradId})`}
        strokeWidth="2.6"
        strokeLinejoin="round"
      />
      <path
        d="M32 18 44 25v14l-12 7-12-7V25l12-7Z"
        fill="color-mix(in srgb, var(--color-accent) 16%, transparent)"
        stroke="var(--color-accent-soft)"
        strokeWidth="1.8"
        strokeLinejoin="round"
      />
      <path
        d="M32 6v12M10 18.7 20 25M54 18.7 44 25M10 45.3 20 39M54 45.3 44 39M32 58V46"
        stroke="var(--color-accent)"
        strokeOpacity="0.38"
        strokeWidth="1.25"
      />
      <circle
        cx="32"
        cy="32"
        r="3.8"
        fill="var(--color-accent)"
        className={pulse ? "animate-pulse" : undefined}
      />
    </svg>
  );
}
