import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Copy, ExternalLink, GitPullRequest } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Textarea } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { PrCreateResult } from "@/lib/types";

export function PrPanel({ runId }: { runId: string }) {
  const { t } = useI18n();
  const { data: prDraft, isLoading } = useQuery({
    queryKey: ["pr-draft", runId],
    queryFn: () => api.getPrDraft(runId),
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
          {result?.url ? (
            <a
              href={result.url}
              target="_blank"
              rel="noreferrer"
              className="mt-2 inline-flex max-w-full items-center gap-1 font-mono text-tiny text-accent-soft hover:underline"
            >
              <span className="truncate">{result.url}</span>
              <ExternalLink className="h-3 w-3 shrink-0" />
            </a>
          ) : null}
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
