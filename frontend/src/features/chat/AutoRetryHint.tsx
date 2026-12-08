import { Loader2, RotateCcw } from "lucide-react";

import { useI18n } from "@/i18n";

import type { AutoRetryUiState } from "./useChatSession";

/** 退避秒数展示：整数不带小数位，非整数保留一位小数。 */
function formatDelay(seconds: number): string {
  return Number.isInteger(seconds) ? String(seconds) : seconds.toFixed(1);
}

/**
 * 自动重试的轻量状态条：start 展示退避重试中与解析出的等待秒数，end 按结果展示。
 * 不展示后端 reason / error 原文，避免暴露内部错误串；不阻塞输入。
 */
export function AutoRetryHint({
  autoRetry,
}: {
  autoRetry: AutoRetryUiState | null;
}) {
  const { t } = useI18n();
  if (!autoRetry) return null;

  if (autoRetry.kind === "start") {
    const max = autoRetry.max_attempts > 0 ? autoRetry.max_attempts : autoRetry.attempt;
    // 仅有实际退避等待时才追加秒数提示（delay_s 缺失或为 0 时保持原文案）。
    const delay = autoRetry.delay_s > 0 ? formatDelay(autoRetry.delay_s) : "";
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex shrink-0 items-center gap-1.5 border-b border-line bg-[var(--surface-hover)] px-3 py-1 text-micro text-slate-400"
      >
        <Loader2 className="h-3 w-3 animate-spin text-amber" />
        <span>
          {t("chat.autoRetryRunning", { attempt: autoRetry.attempt, max })}
          {delay ? ` ${t("chat.autoRetryDelay", { seconds: delay })}` : ""}
        </span>
      </div>
    );
  }

  const succeeded = autoRetry.status === "succeeded";
  const label = succeeded
    ? t("chat.autoRetrySucceeded", { attempt: autoRetry.attempt })
    : autoRetry.status === "aborted"
      ? t("chat.autoRetryAborted")
      : t("chat.autoRetryFailed", { attempt: autoRetry.attempt });
  // 成功用绿色；失败用红色；取消用中性灰，避免失败/取消态仍展示成功的绿色。
  const iconColor = succeeded
    ? "text-mint"
    : autoRetry.status === "failed"
      ? "text-rose"
      : "text-slate-400";
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex shrink-0 items-center gap-1.5 border-b border-line bg-[var(--surface-hover)] px-3 py-1 text-micro text-slate-400"
    >
      <RotateCcw className={`h-3 w-3 ${iconColor}`} />
      <span>{label}</span>
    </div>
  );
}
