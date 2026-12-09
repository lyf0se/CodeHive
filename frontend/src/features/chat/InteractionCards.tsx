import { useEffect } from "react";
import { MessageSquare, ShieldAlert, ShieldCheck } from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Field";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import type { ChatInteractionRecord } from "@/store/chatInteractions";
import type { ChatInteraction } from "./useChatSession";

export type InteractionResolveBody = {
  approved?: boolean;
  answer?: string;
  scope?: "once" | "session";
};

/** 聊天流中的内联交互卡：支持 4 动作工具审批（含高危红线校验）与用户提问。 */
export function InlineInteraction({
  interaction,
  answer,
  setAnswer,
  onResolve,
}: {
  interaction: ChatInteraction;
  answer: string;
  setAnswer: (value: string) => void;
  onResolve: (body: InteractionResolveBody) => Promise<void>;
}) {
  const { t } = useI18n();

  // 审批区键盘操作：Enter 允许一次，Esc 仅拒绝审批卡（不拦截弹窗或按钮自身的键盘操作）。
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (document.querySelector('[role="dialog"]')) return;
      const element = event.target instanceof HTMLElement ? event.target : null;
      const typing = Boolean(
        element &&
          (/^(INPUT|TEXTAREA|SELECT)$/.test(element.tagName) || element.isContentEditable),
      );
      if (event.key === "Escape" && interaction.kind === "approval" && !typing) {
        event.preventDefault();
        void onResolve({ approved: false });
        return;
      }
      const interactiveTarget = Boolean(
        element && (element.closest("button, a, select") || typing),
      );
      if (event.key === "Enter" && interaction.kind === "approval" && !interactiveTarget) {
        event.preventDefault();
        void onResolve({ approved: true, scope: "once" });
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

    const isDangerous =
      interaction.data.risk_level === "dangerous" ||
      interaction.data.can_allow_session === false;
    const canAllowSession =
      interaction.data.can_allow_session !== false &&
      interaction.data.risk_level !== "dangerous";

    return (
      <div
        className={cn(
          "rounded-lg border p-3.5 shadow-[inset_0_1px_0_0_var(--surface-highlight)]",
          isDangerous
            ? "border-rose/40 bg-rose/[0.07]"
            : "border-amber/35 bg-amber/[0.07]",
        )}
      >
        <div className="flex items-center gap-1.5">
          {isDangerous ? (
            <ShieldAlert className="h-3.5 w-3.5 text-rose" />
          ) : (
            <ShieldCheck className="h-3.5 w-3.5 text-amber" />
          )}
          <span
            className={cn(
              "mono-label",
              isDangerous ? "text-rose" : "text-amber",
            )}
          >
            {t("chat.approvalTitle")}
          </span>
          {targetFile ? (
            <span className="ml-2 truncate max-w-[220px] rounded border border-line bg-ink-900 px-1.5 py-0.5 font-mono text-micro text-slate-300">
              {targetFile}
            </span>
          ) : null}
          {addedCount > 0 || deletedCount > 0 ? (
            <span className="inline-flex items-center gap-1 font-mono text-micro ml-1">
              {addedCount > 0 && <span className="text-mint">+{addedCount}</span>}
              {deletedCount > 0 && <span className="text-rose">-{deletedCount}</span>}
            </span>
          ) : null}
          <span
            className={cn(
              "ml-auto h-1.5 w-1.5 animate-pulse rounded-full",
              isDangerous ? "bg-rose" : "bg-amber",
            )}
          />
        </div>
        <p className="mt-2 text-meta leading-relaxed text-slate-300">
          {t("chat.approvalBody", { tool: interaction.data.tool })}
        </p>
        {isDangerous ? (
          <div
            role="alert"
            className="mt-2 flex items-center gap-1.5 rounded-md border border-rose/40 bg-rose/10 px-2.5 py-1.5 text-micro font-medium text-rose"
          >
            <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-rose" />
            <span>{t("chat.dangerousLineNotice")}</span>
          </div>
        ) : null}
        {rawArgs ? (
          <div className="mt-2 max-h-56 overflow-auto rounded-md border border-line bg-[var(--surface-sunken)] p-2 font-mono text-micro">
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
                      isAdd && "bg-mint/15 text-mint",
                      isDel && "bg-rose/15 text-rose",
                      isHunk && "bg-accent/15 font-semibold text-accent",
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

        {/* 带理由拒绝输入框与审批动作区（4 动作：拒绝 / 拒绝并反馈 / 允许一次 / 本会话同类放行） */}
        <div className="mt-2.5 space-y-2">
          <Input
            value={answer}
            onChange={(e) => setAnswer(e.target.value)}
            placeholder={t("chat.rejectReasonPlaceholder")}
            className="h-8 w-full text-micro"
          />
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button
              size="sm"
              variant="secondary"
              onClick={() =>
                void onResolve({ approved: false, answer: answer.trim() || undefined })
              }
              title={answer.trim() ? "带理由拒绝该调用并让模型换方案" : "拒绝调用"}
            >
              {answer.trim() ? t("chat.denyWithFeedback") : t("chat.deny")}
            </Button>
            <Button
              size="sm"
              variant="primary"
              onClick={() => void onResolve({ approved: true, scope: "once" })}
            >
              {t("chat.allowOnce")}
            </Button>
            {canAllowSession ? (
              <Button
                size="sm"
                variant="outline"
                onClick={() => void onResolve({ approved: true, scope: "session" })}
              >
                {t("chat.allowSession")}
              </Button>
            ) : null}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-accent/30 bg-accent/[0.06] p-3.5 shadow-[inset_0_1px_0_0_var(--surface-highlight)]">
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
            className="w-full rounded-md border border-line bg-[var(--surface-sunken)] px-2 py-1.5 text-left text-meta text-slate-300 transition-colors hover:border-accent/30 hover:text-slate-100"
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
    <div className="rounded-lg border border-line bg-[var(--surface-sunken)] p-3">
      <div className="flex items-center gap-1.5">
        <Icon className="h-3.5 w-3.5 text-slate-500" />
        <span className="mono-label">
          {t(approval ? "chat.approvalTitle" : "chat.questionTitle")}
        </span>
        <span className="ml-auto font-mono text-micro text-slate-600">
          {t("chat.interactionResolved")}
        </span>
      </div>
      {approval ? (
        <>
          <p className="mt-2 text-meta leading-relaxed text-slate-300">
            {t("chat.approvalBody", { tool: interaction.tool ?? "—" })}
          </p>
          {interaction.args ? (
            <pre className="mt-1.5 max-h-24 overflow-auto rounded-md border border-line bg-[var(--surface-sunken)] p-2 font-mono text-micro text-slate-400">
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
