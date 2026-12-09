import { useId } from "react";
import { cn } from "@/lib/utils";

/** CodeHive 工蜂智能体透明底矢量头像：自动跟随当前主题强调色，适配卡片与小尺寸场景。 */
export function AgentAvatar({
  size = 40,
  className,
}: {
  size?: number;
  className?: string;
}) {
  const id = useId();
  const wingGradId = `${id}-wing`;
  const eyeGradId = `${id}-eye`;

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
        <linearGradient id={wingGradId} x1="8" y1="26" x2="56" y2="48" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="var(--color-accent-soft)" />
          <stop offset="100%" stopColor="var(--accent-solid)" />
        </linearGradient>
        <linearGradient id={eyeGradId} x1="22" y1="24" x2="42" y2="34" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="var(--color-accent-soft)" />
          <stop offset="100%" stopColor="var(--accent-solid)" />
        </linearGradient>
      </defs>

      {/* 对称极简天线触角 */}
      <path
        d="M24 14 19.5 7.5M40 14 44.5 7.5"
        stroke="var(--color-accent)"
        strokeWidth="2.4"
        strokeLinecap="round"
        strokeOpacity="0.82"
      />
      <circle cx="19" cy="7" r="2.1" fill="var(--accent-solid)" />
      <circle cx="45" cy="7" r="2.1" fill="var(--accent-solid)" />

      {/* 左右对称六边形折纸蜂翼 */}
      <path
        d="M14 27 6 32.5l2.5 11.5 10.5 3.5-5-20.5Z"
        fill={`url(#${wingGradId})`}
        fillOpacity="0.9"
      />
      <path
        d="M50 27l8 5.5-2.5 11.5-10.5 3.5 5-20.5Z"
        fill={`url(#${wingGradId})`}
        fillOpacity="0.9"
      />

      {/* 六边形工蜂主体轮廓（暖白磨砂质感外壳） */}
      <path
        d="M32 10.5 50.5 21v22L32 53.5 13.5 43V21L32 10.5Z"
        fill="#f7f5f0"
        stroke="color-mix(in srgb, var(--color-accent) 42%, #94a3b8)"
        strokeWidth="2.2"
        strokeLinejoin="round"
      />

      {/* 深炭黑曲面玻璃面罩 */}
      <path
        d="M32 17.5 44.5 24.5v11.5L32 42 19.5 36V24.5L32 17.5Z"
        fill="#18181b"
      />

      {/* 主题色胶囊发光双眼 */}
      <rect x="24" y="25.2" width="4.4" height="8.2" rx="2.2" fill={`url(#${eyeGradId})`} />
      <rect x="35.6" y="25.2" width="4.4" height="8.2" rx="2.2" fill={`url(#${eyeGradId})`} />

      {/* 底部微型六边形智核 */}
      <path
        d="M32 44.8 36.8 47.6v5.2L32 55.6l-4.8-2.8v-5.2L32 44.8Z"
        fill="var(--accent-solid)"
        stroke="#f7f5f0"
        strokeWidth="1.4"
        strokeLinejoin="round"
      />
    </svg>
  );
}
