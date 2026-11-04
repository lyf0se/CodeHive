import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Download, Plus, RotateCcw, Trash2, X } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Label } from "@/components/ui/Field";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { AIProvider, ModelEntry, ModelFetchItem } from "@/lib/types";
import { cn } from "@/lib/utils";

/** 接受 "128K" / "1M" / 纯数字；无效输入返回 null。 */
export function parseTokenCount(raw: string): number | null {
  const text = raw.trim().toUpperCase().replace(/[,_\s]/g, "");
  if (!text) return null;
  const match = /^(\d+(?:\.\d+)?)([KMG])?$/.exec(text);
  if (!match) return null;
  const value = Number(match[1]);
  if (!Number.isFinite(value)) return null;
  const scale =
    match[2] === "K" ? 1_000 : match[2] === "M" ? 1_000_000 : match[2] === "G" ? 1_000_000_000 : 1;
  return Math.round(value * scale);
}

const CHAT_MODALITIES = ["chat", "vision"] as const;

/** 全选/取消全选：对当前筛选结果整体切换。 */
function nextSelectionFor(items: ModelFetchItem[], current: Set<string>): Set<string> {
  const next = new Set(current);
  const allSelected = items.every((item) => next.has(item.model_id));
  for (const item of items) {
    if (allSelected) next.delete(item.model_id);
    else next.add(item.model_id);
  }
  return next;
}

/**
 * 模型目录编辑器（对话模型页）：
 * 每个模型一行（模型 ID + 显示名），展开后编辑 上下文窗口 / 最大输出 / 输入类型。
 * 标题右侧提供「恢复默认模型」与「获取可用模型」。
 */
export function ModelDirectorySection({
  provider,
  activeModel,
  onPickActive,
  baseUrl,
  apiKey,
  embedded = false,
}: {
  provider: AIProvider;
  activeModel: string;
  onPickActive: (modelId: string) => void;
  /** 卡内已填写的 API 地址/密钥，拉取模型直接复用，不再重复输入。 */
  baseUrl?: string;
  apiKey?: string;
  /** 内嵌到对话模型卡里时去掉自身边框，用分隔线衔接。 */
  embedded?: boolean;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const entries = useQuery({ queryKey: ["ai-models"], queryFn: () => api.modelEntries() });

  const [expanded, setExpanded] = useState<string | null>(null);
  const [fetching, setFetching] = useState(false);
  const [preview, setPreview] = useState<ModelFetchItem[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState("");

  const rows = useMemo(
    () =>
      (entries.data ?? []).filter(
        (entry) =>
          entry.provider_id === provider.id &&
          (CHAT_MODALITIES as readonly string[]).includes(entry.modality),
      ),
    [entries.data, provider.id],
  );

  const filteredPreview = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return needle
      ? preview.filter((item) => item.model_id.toLowerCase().includes(needle))
      : preview;
  }, [preview, query]);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["ai-models"] });
    void queryClient.invalidateQueries({ queryKey: ["ai-config"] });
  };

  const upsert = useMutation({
    mutationFn: (items: Parameters<typeof api.upsertModels>[1]) =>
      api.upsertModels(provider.id, items),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast.error(t("ai.dirSaveFailed"), { description: error.message }),
  });

  const remove = useMutation({
    mutationFn: (id: string) => api.deleteModelEntry(id),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast.error(t("ai.dirSaveFailed"), { description: error.message }),
  });

  const fetchModels = useMutation({
    mutationFn: () =>
      api.fetchModels({
        provider_id: provider.id,
        base_url: baseUrl?.trim() || undefined,
        api_key: apiKey?.trim() || undefined,
      }),
    onSuccess: (result) => {
      if (result.error) {
        toast.error(t("ai.dirFetchFailed"), { description: result.error });
        return;
      }
      setPreview(result.models);
      setQuery("");
      setSelected(new Set(result.models.map((item) => item.model_id)));
      if (!result.models.length) toast.info(t("ai.dirEmpty"));
    },
    onError: (error: Error) => toast.error(t("ai.dirFetchFailed"), { description: error.message }),
  });

  const importSelected = useMutation({
    mutationFn: () => {
      const known = new Set(rows.map((row) => row.model_id));
      const items = preview
        .filter((item) => selected.has(item.model_id) && !known.has(item.model_id))
        .map((item) => ({
          model_id: item.model_id,
          display_name: item.model_id,
          modality: item.suggested_modality === "vision" ? "vision" : "chat",
          context_tokens: item.suggested_context_tokens,
          max_output_tokens: item.suggested_max_output_tokens,
          enabled: true,
          source: "fetched",
        }));
      if (!items.length) throw new Error(t("ai.dirNothingNew"));
      return api.upsertModels(provider.id, items);
    },
    onSuccess: (created) => {
      toast.success(t("ai.dirImported", { count: created.length }));
      setPreview([]);
      setFetching(false);
      invalidate();
    },
    onError: (error: Error) => toast.error(t("ai.dirSaveFailed"), { description: error.message }),
  });

  /** 恢复默认模型：把该供应商内置预设补进目录（已有条目不覆盖）。 */
  const restoreDefaults = useMutation({
    mutationFn: () => {
      const known = new Set(rows.map((row) => row.model_id));
      const items = (provider.models ?? [])
        .filter((model) => !known.has(model.id))
        .map((model) => ({
          model_id: model.id,
          display_name: model.label || model.id,
          modality: "chat" as const,
          context_tokens: null,
          max_output_tokens: null,
          enabled: true,
          source: "preset",
        }));
      if (!items.length) throw new Error(t("ai.dirNothingNew"));
      return api.upsertModels(provider.id, items);
    },
    onSuccess: (created) => {
      toast.success(t("ai.dirRestored", { count: created.length }));
      invalidate();
    },
    onError: (error: Error) =>
      toast.error(t("ai.dirRestoredNone"), { description: error.message }),
  });

  const patch = (entry: ModelEntry, change: Partial<ModelEntry>) =>
    upsert.mutate([
      {
        model_id: change.model_id ?? entry.model_id,
        display_name: change.display_name ?? entry.display_name,
        modality: change.modality ?? entry.modality,
        context_tokens:
          change.context_tokens !== undefined ? change.context_tokens : entry.context_tokens,
        max_output_tokens:
          change.max_output_tokens !== undefined
            ? change.max_output_tokens
            : entry.max_output_tokens,
        enabled: change.enabled ?? entry.enabled,
        source: entry.source,
      },
    ]);

  return (
    <div
      className={cn(
        embedded
          ? "mt-1 border-t border-line pt-3"
          : "rounded-xl border border-line bg-white/[0.02] p-4",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-ui font-medium text-slate-200">{t("ai.dirTitle")}</div>
          <p className="mt-0.5 text-micro text-slate-600">
            {rows.length ? t("ai.dirCustom") : t("ai.dirPreset")}
          </p>
        </div>
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => restoreDefaults.mutate()}
            loading={restoreDefaults.isPending}
            title={t("ai.dirRestoreHint")}
          >
            <RotateCcw className="h-3 w-3" />
            {t("ai.dirRestore")}
          </Button>
          <Button variant="ghost" size="sm" onClick={() => {
            setFetching(true);
            fetchModels.mutate();
          }}>
            <Download className="h-3 w-3" />
            {t("ai.dirFetch")}
          </Button>
        </div>
      </div>

      {fetching ? (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-sm"
          role="dialog"
          aria-modal="true"
          aria-label={t("ai.dirPickTitle")}
          onClick={(event) => {
            if (event.target === event.currentTarget) setFetching(false);
          }}
        >
          <div className="flex max-h-[80vh] w-full max-w-lg flex-col rounded-xl border border-line bg-ink-900 shadow-xl">
            <div className="flex items-start justify-between gap-3 border-b border-line px-4 py-3">
              <div>
                <div className="text-ui font-medium text-slate-100">{t("ai.dirPickTitle")}</div>
                <p className="mt-0.5 text-micro text-slate-500">{t("ai.dirPickHint")}</p>
              </div>
              <button
                type="button"
                onClick={() => setFetching(false)}
                className="rounded p-1 text-slate-500 transition hover:bg-white/[0.06] hover:text-slate-200"
                aria-label={t("common.close")}
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="flex items-center gap-2 px-4 py-2.5">
              <Input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder={t("ai.dirSearchModels")}
                className="h-8 flex-1 font-mono text-meta"
              />
              <button
                type="button"
                onClick={() => setSelected(nextSelectionFor(filteredPreview, selected))}
                className="shrink-0 text-micro text-slate-400 transition hover:text-accent"
              >
                {filteredPreview.every((item) => selected.has(item.model_id))
                  ? t("ai.dirSelectNone")
                  : t("ai.dirSelectAll")}
              </button>
            </div>

            <div className="min-h-0 flex-1 overflow-y-auto border-y border-line">
              {filteredPreview.length === 0 ? (
                <p className="px-4 py-6 text-center text-meta text-slate-500">
                  {fetchModels.isPending ? t("ai.dirFetching") : t("ai.dirNoMatch")}
                </p>
              ) : (
                filteredPreview.map((item) => (
                  <label
                    key={item.model_id}
                    className="flex cursor-pointer items-center gap-2 border-b border-line/60 px-4 py-1.5 last:border-b-0 hover:bg-white/[0.03]"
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
                    <span className="min-w-0 flex-1 truncate font-mono text-tiny text-slate-200">
                      {item.model_id}
                    </span>
                    <span className="shrink-0 text-micro text-slate-500">
                      {item.suggested_modality === "vision" ? t("ai.dirVision") : t("ai.dirText")} ·{" "}
                      {item.suggested_context_tokens
                        ? `${Math.round(item.suggested_context_tokens / 1000)}K`
                        : "-"}
                    </span>
                  </label>
                ))
              )}
            </div>

            <div className="flex items-center justify-between gap-2 px-4 py-3">
              <Button
                variant="ghost"
                size="sm"
                onClick={() => fetchModels.mutate()}
                loading={fetchModels.isPending}
              >
                <RotateCcw className="h-3 w-3" />
                {t("ai.dirFetchNow")}
              </Button>
              <div className="flex gap-2">
                <Button variant="secondary" size="sm" onClick={() => setFetching(false)}>
                  {t("common.cancel")}
                </Button>
                <Button
                  variant="primary"
                  size="sm"
                  disabled={!selected.size}
                  onClick={() => importSelected.mutate()}
                  loading={importSelected.isPending}
                >
                  {t("ai.dirAddSelected", { count: selected.size })}
                </Button>
              </div>
            </div>
          </div>
        </div>
      ) : null}

      <div className="mt-3 space-y-2">
        {rows.map((entry) => {
          const open = expanded === entry.id;
          const isActive = entry.model_id === activeModel;
          return (
            <div
              key={entry.id}
              className={cn(
                "rounded-lg border transition",
                isActive ? "border-accent/40 bg-accent/[0.04]" : "border-line bg-white/[0.015]",
              )}
            >
              <div className="flex items-center gap-1.5 p-1.5">
                <Input
                  value={entry.model_id}
                  onChange={(event) => patch(entry, { model_id: event.target.value })}
                  className="h-8 flex-[1.2] font-mono text-meta"
                  spellCheck={false}
                />
                <Input
                  value={entry.display_name}
                  onChange={(event) => patch(entry, { display_name: event.target.value })}
                  placeholder={t("ai.dirDisplayName")}
                  className="h-8 flex-1 text-meta"
                />
                <button
                  type="button"
                  onClick={() => onPickActive(entry.model_id)}
                  title={t("ai.dirUseAsChat")}
                  className={cn(
                    "shrink-0 rounded px-1.5 py-1 text-micro transition",
                    isActive
                      ? "bg-accent/15 text-accent"
                      : "text-slate-500 hover:bg-white/[0.06] hover:text-slate-200",
                  )}
                >
                  {isActive ? t("ai.dirActive") : t("ai.dirUse")}
                </button>
                <button
                  type="button"
                  onClick={() => setExpanded(open ? null : entry.id)}
                  className="shrink-0 rounded p-1 text-slate-500 transition hover:bg-white/[0.06] hover:text-slate-200"
                  aria-label={t("ai.dirExpand")}
                >
                  <ChevronDown className={cn("h-3.5 w-3.5 transition", open && "rotate-180")} />
                </button>
                <button
                  type="button"
                  onClick={() => remove.mutate(entry.id)}
                  className="shrink-0 rounded p-1 text-slate-500 transition hover:bg-rose/10 hover:text-rose"
                  aria-label={t("common.delete")}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>

              {open ? (
                <div className="space-y-2.5 border-t border-line/60 p-2.5">
                  <div className="grid gap-2 sm:grid-cols-2">
                    <div>
                      <Label className="text-micro text-slate-500">{t("ai.dirContext")}</Label>
                      <TokenField
                        value={entry.context_tokens}
                        onCommit={(value) => patch(entry, { context_tokens: value })}
                        placeholder="128K / 1M"
                      />
                    </div>
                    <div>
                      <Label className="text-micro text-slate-500">{t("ai.dirMaxOut")}</Label>
                      <TokenField
                        value={entry.max_output_tokens}
                        onCommit={(value) => patch(entry, { max_output_tokens: value })}
                        placeholder="4K / 8K"
                      />
                    </div>
                  </div>
                  <div>
                    <Label className="text-micro text-slate-500">{t("ai.dirInputType")}</Label>
                    <div className="mt-1 flex flex-wrap items-center gap-4">
                      <label className="flex items-center gap-1.5 text-meta text-slate-400">
                        <input
                          type="checkbox"
                          checked
                          disabled
                          className="h-3.5 w-3.5 accent-accent"
                        />
                        {t("ai.dirText")}
                      </label>
                      <label className="flex cursor-pointer items-center gap-1.5 text-meta text-slate-300">
                        <input
                          type="checkbox"
                          checked={entry.modality === "vision"}
                          onChange={(event) =>
                            patch(entry, { modality: event.target.checked ? "vision" : "chat" })
                          }
                          className="h-3.5 w-3.5 accent-accent"
                        />
                        {t("ai.dirVision")}
                      </label>
                      <label className="ml-auto flex cursor-pointer items-center gap-1.5 text-meta text-slate-400">
                        <input
                          type="checkbox"
                          checked={entry.enabled}
                          onChange={(event) => patch(entry, { enabled: event.target.checked })}
                          className="h-3.5 w-3.5 accent-accent"
                        />
                        {t("ai.dirEnabled")}
                      </label>
                    </div>
                  </div>
                </div>
              ) : null}
            </div>
          );
        })}

        {rows.length === 0 ? (
          <div className="space-y-2">
            <p className="rounded-lg border border-dashed border-line px-3 py-4 text-center text-meta text-slate-500">
              {t("ai.dirEmptyTable")}
            </p>
            <button
              type="button"
              onClick={() => {
                setFetching(true);
                fetchModels.mutate();
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-line px-2.5 py-1.5 text-[13px] text-slate-300 transition hover:border-line-strong hover:text-slate-100"
            >
              <Plus className="h-3 w-3" />
              {t("ai.dirAddModel")}
            </button>
          </div>
        ) : null}
      </div>

      {rows.length ? (
        <button
          type="button"
          onClick={() => {
            setFetching(true);
            fetchModels.mutate();
          }}
          className="mt-2 inline-flex items-center gap-1 rounded-lg border border-line px-2.5 py-1.5 text-[13px] text-slate-300 transition hover:border-line-strong hover:text-slate-100"
        >
          <Plus className="h-3 w-3" />
          {t("ai.dirAddModel")}
        </button>
      ) : null}
    </div>
  );
}

/** 支持 `128K` / `1M` / 纯数字的数值输入；回车或失焦提交。 */
function TokenField({
  value,
  onCommit,
  placeholder,
}: {
  value: number | null;
  onCommit: (value: number | null) => void;
  placeholder: string;
}) {
  const [draft, setDraft] = useState(value === null ? "" : String(value));
  const [focused, setFocused] = useState(false);
  const shown = focused ? draft : value === null ? "" : String(value);
  const commit = () => {
    setFocused(false);
    const text = draft.trim();
    if (!text) {
      if (value !== null) onCommit(null);
      return;
    }
    const parsed = parseTokenCount(text);
    if (parsed === null) {
      setDraft(value === null ? "" : String(value));
      return;
    }
    if (parsed !== value) onCommit(parsed);
    setDraft(String(parsed));
  };
  return (
    <Input
      value={shown}
      placeholder={placeholder}
      onFocus={() => {
        setFocused(true);
        setDraft(value === null ? "" : String(value));
      }}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => event.key === "Enter" && commit()}
      className="mt-1 h-8 font-mono text-meta"
      spellCheck={false}
    />
  );
}
