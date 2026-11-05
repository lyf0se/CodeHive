import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Copy,
  ExternalLink,
  GitPullRequest,
  Loader2,
  MinusCircle,
  RefreshCw,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Textarea } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { PrCreateResult } from "@/lib/types";
import { cn } from "@/lib/utils";

export function PrPanel({ runId }: { runId: string }) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const { data: prDraft, isLoading } = useQuery({
    queryKey: ["pr-draft", runId],
    queryFn: () => api.getPrDraft(runId),
  });
  const { data: prChecks } = useQuery({
    queryKey: ["pr-checks", runId],
    queryFn: () => api.getPrChecks(runId),
    refetchInterval: 20_000,
  });
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [base, setBase] = useState("main");
  const [asDraft, setAsDraft] = useState(false);
  const [result, setResult] = useState<PrCreateResult | null>(null);

  const createPr = useMutation({
    mutationFn: () =>
      api.createPr(runId, { title, body, base, draft: asDraft }),
    onSuccess: (created) => {
      setResult(created);
      setOpen(false);
      queryClient.invalidateQueries({ queryKey: ["pr-draft", runId] });
      queryClient.invalidateQueries({ queryKey: ["pr-checks", runId] });
      toast.success(t("rd.prCreated"));
    },
    onError: (error: Error) =>
      toast.error(t("rd.prFailed"), { description: error.message }),
  });

  const copy = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      toast.success(t("rd.prCopied"));
    } catch {
      toast.error(t("rd.prFailed"));
    }
  };

  const openCreate = () => {
    if (!prDraft) return;
    setTitle(prDraft.title);
    setBody(prDraft.body);
    setBase(prDraft.base);
    setAsDraft(false);
    setOpen(true);
  };

  return (
    <section className="panel p-4">
      <div className="flex items-center gap-2">
        <GitPullRequest className="h-3.5 w-3.5 text-accent" />
        <span className="mono-label">{t("rd.prPanel")}</span>
        {prDraft?.branch ? (
          <span className="rounded border border-line px-1.5 py-0.5 font-mono text-tiny text-slate-400">
            {prDraft.branch}
          </span>
        ) : null}
        <span className="ml-auto font-mono text-tiny text-slate-600">
          {t("rd.prFiles", { count: prDraft?.files.length ?? 0 })}
        </span>
      </div>

      {prDraft ? (
        <>
          <div className="mt-2 text-meta leading-relaxed text-slate-200">
            {prDraft.title}
          </div>
          <div className="mt-1 font-mono text-tiny text-slate-600">
            {prDraft.base} ← {prDraft.branch || "—"} ·{" "}
            {prDraft.remote || t("rd.prNoRemote")}
          </div>
          <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-ink-950/50 p-2.5 font-mono text-tiny leading-relaxed text-slate-400">
            {prDraft.body}
          </pre>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <Button
              size="sm"
              variant="secondary"
              onClick={() => void copy(prDraft.title)}
            >
              <Copy className="h-3 w-3" />
              {t("rd.prCopyTitle")}
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => void copy(prDraft.body)}
            >
              <Copy className="h-3 w-3" />
              {t("rd.prCopyBody")}
            </Button>
            <Button
              size="sm"
              variant="primary"
              onClick={openCreate}
              disabled={!prDraft.can_create}
            >
              <GitPullRequest className="h-3 w-3" />
              {t("rd.prCreate")}
            </Button>
          </div>
          {prDraft.note ? (
            <p className="mt-2 text-meta leading-relaxed text-amber/90">
              {prDraft.note}
            </p>
          ) : null}
          {result?.url || prDraft.pr_url ? (
            <a
              href={result?.url || prDraft.pr_url}
              target="_blank"
              rel="noreferrer"
              className="mt-2 inline-flex max-w-full items-center gap-1 font-mono text-tiny text-accent-soft hover:underline"
            >
              <span className="truncate">{result?.url || prDraft.pr_url}</span>
              <ExternalLink className="h-3 w-3 shrink-0" />
            </a>
          ) : null}
          <div className="mt-3 border-t border-line pt-2">
            <div className="flex items-center gap-1.5">
              <span className="mono-label">{t("rd.prChecks")}</span>
              <span className="ml-auto font-mono text-tiny text-slate-600">
                {prChecks?.checks.length ?? 0}
              </span>
              <button
                type="button"
                onClick={() =>
                  queryClient.invalidateQueries({
                    queryKey: ["pr-checks", runId],
                  })
                }
                title={t("rd.prChecksRefresh")}
                aria-label={t("rd.prChecksRefresh")}
                className="rounded p-0.5 text-slate-600 transition hover:text-slate-300"
              >
                <RefreshCw className="h-3 w-3" />
              </button>
            </div>
            {prChecks?.checks.length ? (
              <div className="mt-1 space-y-1">
                {prChecks.checks.map((check) => {
                  const tone =
                    check.conclusion === "success"
                      ? "text-mint"
                      : check.conclusion === "failure"
                        ? "text-rose"
                        : check.status === "in_progress"
                          ? "text-amber"
                          : "text-slate-500";
                  const label =
                    check.conclusion === "success"
                      ? t("rd.prCheckPassed")
                      : check.conclusion === "failure"
                        ? t("rd.prCheckFailed")
                        : check.status === "in_progress"
                          ? t("rd.prCheckRunning")
                          : check.conclusion || check.status;
                  return (
                    <div
                      key={`${check.name}-${check.url}`}
                      className="flex items-center gap-1.5 text-micro"
                    >
                      {check.status === "in_progress" ? (
                        <Loader2 className="h-3 w-3 shrink-0 animate-spin text-amber" />
                      ) : check.conclusion === "success" ? (
                        <CheckCircle2 className="h-3 w-3 shrink-0 text-mint" />
                      ) : check.conclusion === "failure" ? (
                        <XCircle className="h-3 w-3 shrink-0 text-rose" />
                      ) : (
                        <MinusCircle className="h-3 w-3 shrink-0 text-slate-600" />
                      )}
                      <span className="min-w-0 flex-1 truncate text-slate-300">
                        {check.name}
                      </span>
                      <span className={cn("shrink-0 font-mono text-tiny", tone)}>
                        {label}
                      </span>
                      {check.url ? (
                        <a
                          href={check.url}
                          target="_blank"
                          rel="noreferrer"
                          className="shrink-0 text-slate-600 hover:text-accent-soft"
                        >
                          <ExternalLink className="h-2.5 w-2.5" />
                        </a>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="mt-1 text-micro text-slate-600">
                {prChecks?.note || t("rd.prChecksEmpty")}
              </p>
            )}
          </div>
        </>
      ) : isLoading ? (
        <p className="mt-2 text-meta text-slate-500">{t("common.loading")}</p>
      ) : (
        <p className="mt-2 text-meta text-slate-500">{t("rd.prUnavailable")}</p>
      )}

      <Modal
        open={open}
        onOpenChange={setOpen}
        title={t("rd.prCreate")}
        description={t("rd.prCreateHint")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              loading={createPr.isPending}
              disabled={!title.trim() || !base.trim()}
              onClick={() => createPr.mutate()}
            >
              {t("rd.prCreate")}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div>
            <div className="mono-label mb-1">{t("rd.prTitleField")}</div>
            <Input value={title} onChange={(event) => setTitle(event.target.value)} />
          </div>
          <div>
            <div className="mono-label mb-1">{t("rd.prBase")}</div>
            <Input value={base} onChange={(event) => setBase(event.target.value)} />
          </div>
          <div>
            <div className="mono-label mb-1">{t("rd.prBody")}</div>
            <Textarea
              value={body}
              onChange={(event) => setBody(event.target.value)}
              rows={8}
            />
          </div>
          <label className="flex items-center gap-1.5 text-meta text-slate-500">
            <input
              type="checkbox"
              checked={asDraft}
              onChange={(event) => setAsDraft(event.target.checked)}
              className="h-3 w-3 accent-[var(--color-accent)]"
            />
            {t("rd.prDraftFlag")}
          </label>
        </div>
      </Modal>
    </section>
  );
}
