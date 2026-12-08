import { CheckCircle2, Loader2, MinusCircle } from "lucide-react";

import { useI18n } from "@/i18n";
import type { ChatStreamCompaction } from "@/lib/api";

/**
 * 后端 compaction detail 的内部原因串到 i18n key 的映射。
 * 枚举以 backend/app/agent/extensions/builtin/compaction_ext.py 的 reason 为准；
 * 未收录的 code 一律不展示，避免把内部实现细节暴露给用户。
 */
const DETAIL_KEYS: Record<string, string> = {
  high_watermark: "chat.compactionDetail.highWatermark",
  below_high_watermark: "chat.compactionDetail.belowHighWatermark",
  cooldown: "chat.compactionDetail.cooldown",
  masked_only: "chat.compactionDetail.maskedOnly",
  no_cut_point: "chat.compactionDetail.noCutPoint",
};

/**
 * 上下文压缩的轻量状态条：仅在当前回合内出现，不阻塞输入。
 * start 展示进行中转圈；end 按 applied 展示静态的成功 / 未生效图标。
 */
export function CompactionHint({
  compaction,
}: {
  compaction: ChatStreamCompaction | null;
}) {
  const { t } = useI18n();
  if (!compaction) return null;
  const running = compaction.status === "start";
  const label = running
    ? t("chat.compactionRunning")
    : compaction.applied
      ? t("chat.compactionDone")
      : t("chat.compactionSkipped");
  const detailKey = compaction.detail ? DETAIL_KEYS[compaction.detail] : undefined;
  const titleParts: string[] = [];
  if (!running && compaction.tokens_before > 0) {
    titleParts.push(`${compaction.tokens_before} → ${compaction.tokens_after} tokens`);
  }
  if (detailKey) titleParts.push(t(detailKey));
  const title = titleParts.length ? titleParts.join(" · ") : undefined;
  return (
    <div
      role="status"
      aria-live="polite"
      title={title}
      className="flex shrink-0 items-center gap-1.5 border-b border-line bg-[var(--surface-hover)] px-3 py-1 text-micro text-slate-400"
    >
      {running ? (
        <Loader2 className="h-3 w-3 animate-spin text-mint" />
      ) : compaction.applied ? (
        <CheckCircle2 className="h-3 w-3 text-mint" />
      ) : (
        <MinusCircle className="h-3 w-3 text-slate-500" />
      )}
      <span>{label}</span>
    </div>
  );
}
