import { cn } from "@/lib/utils";

export function Logo({ size = 30, className }: { size?: number; className?: string }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      className={cn("shrink-0", className)}
      aria-hidden
    >
      <path
        d="M32 7 53 19v26L32 57 11 45V19L32 7Z"
        stroke="var(--color-accent)"
        strokeWidth="2.5"
        strokeLinejoin="round"
      />
      <path
        d="M32 19 43 25.5v13L32 45l-11-6.5v-13L32 19Z"
        fill="color-mix(in srgb, var(--color-accent) 12%, transparent)"
        stroke="var(--color-accent-soft)"
        strokeWidth="1.8"
        strokeLinejoin="round"
      />
      <circle cx="32" cy="32" r="3.4" fill="var(--color-accent)" />
      <path
        d="M32 7v12M11 19l10 6M53 19l-10 6M11 45l10-6M53 45l-10-6M32 57V45"
        stroke="var(--color-accent)"
        strokeOpacity=".35"
        strokeWidth="1.2"
      />
    </svg>
  );
}
