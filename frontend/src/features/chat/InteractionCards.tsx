import { useEffect } from "react";
import { MessageSquare, ShieldCheck } from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Field";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import type { ChatInteractionRecord } from "@/store/chatInteractions";
import type { ChatInteraction } from "./useChatSession";

export function InlineInteraction({
  interaction,
  answer,
  setAnswer,
  onResolve,
}: {
  interaction: ChatInteraction;
  answer: string;
  setAnswer: (value: string) => void;
  onResolve: (body: { approved?: boolean; answer?: string }) => Promise<void>;
}) {
  const { t } = useI18n();

  // 审批区键盘操作：Enter 允许一次，Esc 拒绝（输入框内不抢 Enter）。
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      const element = event.target as HTMLElement | null;
      const typing = Boolean(element && /^(INPUT|TEXTAREA)$/.test(element.tagName));
      if (event.key === "Escape") {
        event.preventDefault();
        void onResolve({ approved: false });
        return;
      }
      if (event.key === "Enter" && interaction.kind === "approval" && !typing) {
        event.preventDefault();
        void onResolve({ approved: true });
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [interaction.kind, onResolve]);

  if (interaction.kind === "approval") {
    let addedCount = 0;
    let deletedCount = 0;
    let targetFile = "";
    const rawArgs = interaction.data.args || "";
    const diffLines = rawArgs.split("\n");
    for (const line of diffLines) {
      if (line.startsWith("+") && !line.startsWith("+++")) addedCount++;
      else if (line.startsWith("-") && !line.startsWith("---")) deletedCount++;
      else if (line.startsWith("+++ b/")) targetFile = line.slice(6).trim();
      else if (line.startsWith("--- a/") && !targetFile) targetFile = line.slice(6).trim();
    }

    return (
      <div className="rounded-xl border border-amber/30 bg-amber/[0.06] p-3 shadow-sm">
        <div className="flex items-center gap-1.5">
          <ShieldCheck className="h-3.5 w-3.5 text-amber" />
          <span className="mono-label text-amber/80">{t("chat.approvalTitle")}</span>
          {targetFile ? (
            <span className="ml-2 truncate max-w-[220px] rounded border border-line bg-ink-900 px-1.5 py-0.5 font-mono text-tiny text-slate-300">
              {targetFile}
            </span>
          ) : null}
          {addedCount > 0 || deletedCount > 0 ? (
            <span className="inline-flex items-center gap-1 font-mono text-tiny ml-1">
              {addedCount > 0 && <span className="text-emerald-400">+{addedCount}</span>}
              {deletedCount > 0 && <span className="text-rose-400">-{deletedCount}</span>}
            </span>
          ) : null}
          <span className="ml-auto h-1.5 w-1.5 animate-pulse rounded-full bg-amber" />
        </div>
        <p className="mt-2 text-meta leading-relaxed text-slate-300">
          {t("chat.approvalBody", { tool: interaction.data.tool })}
        </p>
        {rawArgs ? (
          <div className="mt-2 max-h-56 overflow-auto rounded-md border border-line bg-ink-950/90 p-2 font-mono text-tiny">
            {rawArgs.includes("--- ") || rawArgs.includes("***") ? (
              diffLines.map((line, idx) => {
                const isAdd = line.startsWith("+") && !line.startsWith("+++");
                const isDel = line.startsWith("-") && !line.startsWith("---");
                const isHunk = line.startsWith("@@") || line.startsWith("***");
                return (
                  <div
                    key={idx}
                    className={cn(
                      "px-1 py-0.5",
                      isAdd && "bg-emerald-500/15 text-emerald-300",
                      isDel && "bg-rose-500/15 text-rose-300",
                      isHunk && "bg-sky-500/15 font-semibold text-sky-300",
                      !isAdd && !isDel && !isHunk && "text-slate-400"
                    )}
                  >
                    {line || " "}
                  </div>
                );
              })
            ) : (
              <pre className="text-slate-400 whitespace-pre-wrap">{rawArgs}</pre>
            )}
          </div>
        ) : null}

        {/* 带理由拒绝输入框 (Reject with Feedback) */}
        <div className="mt-2.5 flex items-center gap-2">
          <Input
            value={answer}
            onChange={(e) => setAnswer(e.target.value)}
            placeholder="可选：拒绝理由（例如：不要改动此文件，使用环境变量代替）..."
            className="h-8 text-tiny flex-1"
          />
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void onResolve({ approved: false, answer: answer.trim() || undefined })}
            title={answer.trim() ? "带理由拒绝该调用并让模型换方案" : "拒绝调用"}
          >
            {answer.trim() ? "拒绝并反馈" : t("chat.deny")}
          </Button>
          <Button
            size="sm"
            variant="primary"
            onClick={() => void onResolve({ approved: true })}
          >
            {t("chat.allow")}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-accent/25 bg-accent/[0.05] p-3">
      <div className="flex items-center gap-1.5">
        <MessageSquare className="h-3.5 w-3.5 text-accent" />
        <span className="mono-label">{t("chat.questionTitle")}</span>
        <span className="ml-auto h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
      </div>
      <p className="mt-2 text-meta leading-relaxed text-slate-300">
        {interaction.data.question}
      </p>
      <div className="mt-2 space-y-1">
        {interaction.data.options?.map((option) => (
          <button
            key={option}
            type="button"
            onClick={() => void onResolve({ answer: option })}
            className="w-full rounded-md border border-line bg-white/[0.02] px-2 py-1.5 text-left text-meta text-slate-300 transition hover:border-accent/30 hover:text-slate-100"
          >
            {option}
          </button>
        ))}
      </div>
      {interaction.data.allow_free_text !== false ? (
        <div className="mt-2 flex items-center gap-1.5">
          <Input
            value={answer}
            onChange={(event) => setAnswer(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && answer.trim()) {
                event.preventDefault();
                void onResolve({ answer: answer.trim() });
              }
            }}
            placeholder={t("chat.answerPlaceholder")}
            className="h-8 text-meta"
          />
          <Button
            size="sm"
            variant="primary"
            disabled={!answer.trim()}
            onClick={() => void onResolve({ answer: answer.trim() })}
          >
            {t("chat.submit")}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

export function ResolvedInteraction({
  interaction,
}: {
  interaction: ChatInteractionRecord;
}) {
  const { t } = useI18n();
  const approval = interaction.kind === "approval";
  const Icon = approval ? ShieldCheck : MessageSquare;

  return (
    <div className="rounded-xl border border-line bg-white/[0.02] p-3">
      <div className="flex items-center gap-1.5">
        <Icon className="h-3.5 w-3.5 text-slate-500" />
        <span className="mono-label">
          {t(approval ? "chat.approvalTitle" : "chat.questionTitle")}
        </span>
        <span className="ml-auto font-mono text-tiny text-slate-600">
          {t("chat.interactionResolved")}
        </span>
      </div>
      {approval ? (
        <>
          <p className="mt-2 text-meta leading-relaxed text-slate-300">
            {t("chat.approvalBody", { tool: interaction.tool ?? "—" })}
          </p>
          {interaction.args ? (
            <pre className="mt-1.5 max-h-24 overflow-auto rounded-md border border-line bg-ink-950/70 p-2 font-mono text-tiny text-slate-400">
              {interaction.args}
            </pre>
          ) : null}
          <p
            className={cn(
              "mt-1.5 text-meta",
              interaction.approved ? "text-mint" : "text-rose",
            )}
          >
            {t(interaction.approved ? "chat.allowed" : "chat.denied")}
          </p>
        </>
      ) : (
        <>
          <p className="mt-2 text-meta leading-relaxed text-slate-300">
            {interaction.question}
          </p>
          <p className="mt-1.5 text-meta text-slate-400">
            {t("chat.answered")}: {interaction.answer ?? "—"}
          </p>
        </>
      )}
    </div>
  );
}
