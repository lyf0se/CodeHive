import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Label } from "@/components/ui/Field";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { ModelEntry, ModelFetchItem } from "@/lib/types";

const MODALITIES = ["chat", "vision", "embedding", "rerank"] as const;

/**
 * 模型目录（CR·模型配置）：填 key → 拉取远端模型列表 → 勾选导入 →
 * 行内编辑类型 / 上下文长度 / 输出上限；这些元数据会驱动用量统计与输出上限。
 */
export function ModelDirectorySection({ providers }: { providers: Array<{ id: string; label: string; base_url: string }> }) {
  const { t } = useI18n();
  const queryClient = useQueryClient();

  const entries = useQuery({ queryKey: ["ai-models"], queryFn: () => api.modelEntries() });

  const [providerId, setProviderId] = useState(providers[0]?.id ?? "");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [fetched, setFetched] = useState<ModelFetchItem[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const fetchModels = useMutation({
    mutationFn: () =>
      api.fetchModels({
        provider_id: providerId,
        base_url: baseUrl || undefined,
        api_key: apiKey || undefined,
      }),
    onSuccess: (result) => {
      if (result.error) {
        toast.error(t("ai.dirFetchFailed"), { description: result.error });
        setFetched([]);
        return;
      }
      setFetched(result.models);
      setSelected(new Set(result.models.map((item) => item.model_id)));
      toast.success(t("ai.dirFetched", { count: result.models.length }));
    },
    onError: (error: Error) => toast.error(t("ai.dirFetchFailed"), { description: error.message }),
  });

  const importSelected = useMutation({
    mutationFn: () =>
      api.upsertModels(
        providerId,
        fetched
          .filter((item) => selected.has(item.model_id))
          .map((item) => ({
            model_id: item.model_id,
            display_name: item.model_id,
            modality: item.suggested_modality,
            context_tokens: item.suggested_context_tokens,
            max_output_tokens: item.suggested_max_output_tokens,
            enabled: true,
            source: "fetched",
          })),
      ),
    onSuccess: (rows) => {
      toast.success(t("ai.dirImported", { count: rows.length }));
      setFetched([]);
      void queryClient.invalidateQueries({ queryKey: ["ai-models"] });
    },
    onError: (error: Error) => toast.error(t("ai.dirSaveFailed"), { description: error.message }),
  });

  const updateEntry = useMutation({
    mutationFn: (entry: ModelEntry) =>
      api.upsertModels(entry.provider_id, [
        {
          model_id: entry.model_id,
          display_name: entry.display_name,
          modality: entry.modality,
          context_tokens: entry.context_tokens,
          max_output_tokens: entry.max_output_tokens,
          enabled: entry.enabled,
          source: entry.source,
        },
      ]),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["ai-models"] }),
    onError: (error: Error) => toast.error(t("ai.dirSaveFailed"), { description: error.message }),
  });

  const removeEntry = useMutation({
    mutationFn: (id: string) => api.deleteModelEntry(id),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["ai-models"] }),
    onError: (error: Error) => toast.error(t("ai.dirSaveFailed"), { description: error.message }),
  });

  const patchRow = (entry: ModelEntry, patch: Partial<ModelEntry>) =>
    updateEntry.mutate({ ...entry, ...patch });

  return (
    <div className="space-y-3">
      <div className="rounded-xl border border-line bg-white/[0.02] p-3">
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-[10rem] flex-1">
            <Label className="text-micro text-slate-500">{t("ai.dirProvider")}</Label>
            <select
              value={providerId}
              onChange={(event) => setProviderId(event.target.value)}
              className="mt-1 w-full rounded-lg border border-line bg-ink-900 px-2.5 py-1.5 text-ui text-slate-200"
            >
              {providers.map((provider) => (
                <option key={provider.id} value={provider.id}>
                  {provider.label}
                </option>
              ))}
            </select>
          </div>
          <div className="min-w-[12rem] flex-[2]">
            <Label className="text-micro text-slate-500">{t("ai.dirBaseUrl")}</Label>
            <Input
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder={t("ai.dirBaseUrlHint")}
              className="mt-1"
            />
          </div>
          <div className="min-w-[10rem] flex-1">
            <Label className="text-micro text-slate-500">{t("ai.dirApiKey")}</Label>
            <Input
              type="password"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={t("ai.dirApiKeyHint")}
              className="mt-1"
            />
          </div>
          <Button variant="secondary" onClick={() => fetchModels.mutate()} loading={fetchModels.isPending}>
            <Download className="h-3.5 w-3.5" />
            {t("ai.dirFetch")}
          </Button>
        </div>

        {fetchModels.data && !fetchModels.data.error ? (
          <div className="mt-3 max-h-56 overflow-auto rounded-lg border border-line">
            {fetchModels.data.models.length === 0 ? (
              <p className="p-3 text-meta text-slate-500">{t("ai.dirEmpty")}</p>
            ) : (
              fetchModels.data.models.map((item) => (
                <label
                  key={item.model_id}
                  className="flex cursor-pointer items-center gap-2.5 border-b border-line/60 px-3 py-1.5 last:border-b-0 hover:bg-white/[0.03]"
                >
                  <input
                    type="checkbox"
                    checked={selected.has(item.model_id)}
                    onChange={(event) => {
                      const next = new Set(selected);
                      if (event.target.checked) next.add(item.model_id);
                      else next.delete(item.model_id);
                      setSelected(next);
                    }}
                    className="h-3.5 w-3.5 accent-accent"
                  />
                  <span className="font-mono text-tiny text-slate-200">{item.model_id}</span>
                  <span className="ml-auto text-micro text-slate-500">
                    {item.suggested_modality} · {fmtTokens(item.suggested_context_tokens)}
                  </span>
                </label>
              ))
            )}
          </div>
        ) : null}

        {fetched.length > 0 ? (
          <div className="mt-2 flex justify-end">
            <Button variant="primary" onClick={() => importSelected.mutate()} loading={importSelected.isPending}>
              {t("ai.dirImport", { count: selected.size })}
            </Button>
          </div>
        ) : null}
      </div>

      <div className="overflow-hidden rounded-xl border border-line">
        <table className="w-full text-left text-ui">
          <thead className="bg-white/[0.03] text-micro uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-3 py-2">{t("ai.dirModel")}</th>
              <th className="px-3 py-2">{t("ai.dirModality")}</th>
              <th className="px-3 py-2">{t("ai.dirContext")}</th>
              <th className="px-3 py-2">{t("ai.dirMaxOut")}</th>
              <th className="px-3 py-2">{t("ai.dirEnabled")}</th>
              <th className="px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {(entries.data ?? []).map((entry) => (
              <tr key={entry.id} className="border-t border-line/60">
                <td className="px-3 py-1.5">
                  <span className="font-mono text-tiny text-slate-200">{entry.model_id}</span>
                  <span className="ml-2 text-micro uppercase text-slate-600">{entry.source}</span>
                </td>
                <td className="px-3 py-1.5">
                  <select
                    value={entry.modality}
                    onChange={(event) => patchRow(entry, { modality: event.target.value as ModelEntry["modality"] })}
                    className="rounded border border-line bg-ink-900 px-1.5 py-1 text-tiny text-slate-200"
                  >
                    {MODALITIES.map((value) => (
                      <option key={value} value={value}>
                        {value}
                      </option>
                    ))}
                  </select>
                </td>
                <td className="px-3 py-1.5">
                  <NumberCell
                    value={entry.context_tokens}
                    placeholder={t("ai.dirAuto")}
                    onCommit={(value) => patchRow(entry, { context_tokens: value })}
                  />
                </td>
                <td className="px-3 py-1.5">
                  <NumberCell
                    value={entry.max_output_tokens}
                    placeholder={t("ai.dirAuto")}
                    onCommit={(value) => patchRow(entry, { max_output_tokens: value })}
                  />
                </td>
                <td className="px-3 py-1.5">
                  <input
                    type="checkbox"
                    checked={entry.enabled}
                    onChange={(event) => patchRow(entry, { enabled: event.target.checked })}
                    className="h-3.5 w-3.5 accent-accent"
                  />
                </td>
                <td className="px-3 py-1.5 text-right">
                  <button
                    type="button"
                    onClick={() => removeEntry.mutate(entry.id)}
                    className="rounded p-1 text-slate-500 transition hover:bg-red-500/10 hover:text-red-400"
                    aria-label={t("common.delete")}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </td>
              </tr>
            ))}
            {(entries.data ?? []).length === 0 ? (
              <tr>
                <td colSpan={6} className="px-3 py-3 text-meta text-slate-500">
                  {t("ai.dirEmptyTable")}
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function NumberCell({
  value,
  placeholder,
  onCommit,
}: {
  value: number | null;
  placeholder: string;
  onCommit: (value: number | null) => void;
}) {
  const [draft, setDraft] = useState(value === null ? "" : String(value));
  const commit = () => {
    const trimmed = draft.trim();
    if (trimmed === "") {
      if (value !== null) onCommit(null);
      return;
    }
    const parsed = Number(trimmed);
    if (Number.isFinite(parsed) && parsed !== value) onCommit(Math.round(parsed));
  };
  return (
    <input
      value={draft}
      placeholder={placeholder}
      onChange={(event) => setDraft(event.target.value.replace(/[^0-9]/g, ""))}
      onBlur={commit}
      onKeyDown={(event) => event.key === "Enter" && commit()}
      className="w-24 rounded border border-line bg-ink-900 px-1.5 py-1 text-tiny text-slate-200"
    />
  );
}

function fmtTokens(value: number | null): string {
  if (!value) return "-";
  return value >= 1000 ? `${Math.round(value / 1000)}k` : String(value);
}
