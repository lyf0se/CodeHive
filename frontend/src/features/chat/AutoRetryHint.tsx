import { Loader2, RotateCcw } from "lucide-react";

import { useI18n } from "@/i18n";

import type { AutoRetryUiState } from "./useChatSession";

/**
 * 自动重试的轻量状态条：start 展示退避重试中，end 按结果展示。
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
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex shrink-0 items-center gap-1.5 border-b border-line bg-ink-900/60 px-3 py-1 text-micro text-slate-400"
      >
        <Loader2 className="h-3 w-3 animate-spin text-amber-400" />
        <span>{t("chat.autoRetryRunning", { attempt: autoRetry.attempt, max })}</span>
      </div>
    );
  }

  const label =
    autoRetry.status === "succeeded"
      ? t("chat.autoRetrySucceeded", { attempt: autoRetry.attempt })
      : autoRetry.status === "aborted"
        ? t("chat.autoRetryAborted")
        : t("chat.autoRetryFailed", { attempt: autoRetry.attempt });
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex shrink-0 items-center gap-1.5 border-b border-line bg-ink-900/60 px-3 py-1 text-micro text-slate-400"
    >
      <RotateCcw className="h-3 w-3 text-mint" />
      <span>{label}</span>
    </div>
  );
}
