import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronDown, Download, Plus, RotateCcw, Search, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Label } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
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
 * 模型目录编辑器（高级设置内嵌或独立挂载）：
 * 支持模型 ID / 显示名编辑、一键设为当前对话模型、展开配置上下文窗口 / 最大输出 / 多模态能力。
 */
export function ModelDirectorySection({
  provider,
  activeModel,
  onPickActive,
  baseUrl,
  apiKey,
  profileId,
  protocol,
  authType,
  embedded = false,
}: {
  provider: AIProvider;
  activeModel: string;
  onPickActive: (modelId: string) => void;
  /** 卡内已填写的 API 地址/密钥，拉取模型直接复用，不再重复输入。 */
  baseUrl?: string;
  apiKey?: string;
  profileId?: string;
  protocol?: string;
  authType?: string;
  /** 内嵌到对话模型卡里时去掉外框，改用内嵌分隔线衔接。 */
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
        profile_id: profileId,
        base_url: baseUrl?.trim() || undefined,
        api_key: apiKey?.trim() || undefined,
        protocol,
        auth_type: authType,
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

  const renameModel = async (entry: ModelEntry, nextIdRaw: string) => {
    const nextId = nextIdRaw.trim();
    if (!nextId || nextId === entry.model_id) return;
    try {
      await api.upsertModels(provider.id, [
        {
          model_id: nextId,
          display_name: entry.display_name,
          modality: entry.modality,
          context_tokens: entry.context_tokens,
          max_output_tokens: entry.max_output_tokens,
          enabled: entry.enabled,
          source: entry.source,
        },
      ]);
      await api.deleteModelEntry(entry.id);
      invalidate();
    } catch (error) {
      toast.error(t("ai.dirSaveFailed"), {
        description: error instanceof Error ? error.message : String(error),
      });
    }
  };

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
          ? "mt-2 border-t border-line pt-3.5"
          : "panel p-4",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-ui font-medium text-slate-100">{t("ai.dirTitle")}</span>
            {rows.length > 0 ? (
              <span className="rounded-md border border-line bg-[var(--surface-hover)] px-1.5 py-0.5 font-mono text-micro text-slate-400">
                {rows.length}
              </span>
            ) : null}
          </div>
        </div>
        <div className="flex items-center gap-1.5">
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
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              setFetching(true);
              fetchModels.mutate();
            }}
          >
            <Download className="h-3 w-3" />
            {t("ai.dirFetch")}
          </Button>
        </div>
      </div>

      <Modal
        open={fetching}
        onOpenChange={setFetching}
        title={t("ai.dirPickTitle")}
        className="z-[70] max-w-lg"
        bodyClassName="p-0"
        footer={
          <>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => fetchModels.mutate()}
              loading={fetchModels.isPending}
            >
              <RotateCcw className="h-3 w-3" />
              {t("ai.dirFetchNow")}
            </Button>
            <span className="flex-1" />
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
          </>
        }
      >
        <div className="flex items-center gap-2 border-b border-line bg-[var(--surface-sunken)] px-4 py-2.5">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <Input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t("ai.dirSearchModels")}
              className="h-8 pl-8 font-mono text-meta"
            />
          </div>
          <button
            type="button"
            onClick={() => setSelected(nextSelectionFor(filteredPreview, selected))}
            className="shrink-0 cursor-pointer rounded-md border border-line bg-[var(--surface-sunken)] px-2.5 py-1 text-micro font-medium text-slate-300 transition-colors hover:border-accent/40 hover:text-accent"
          >
            {filteredPreview.length && filteredPreview.every((item) => selected.has(item.model_id))
              ? t("ai.dirSelectNone")
              : t("ai.dirSelectAll")}
          </button>
        </div>

        <div className="max-h-72 overflow-y-auto divide-y divide-line/60">
          {filteredPreview.length === 0 ? (
            <p className="px-4 py-8 text-center text-meta text-slate-500">
              {fetchModels.isPending ? t("ai.dirFetching") : t("ai.dirNoMatch")}
            </p>
          ) : (
            filteredPreview.map((item) => {
              const checked = selected.has(item.model_id);
              return (
                <label
                  key={item.model_id}
                  className={cn(
                    "flex cursor-pointer items-center gap-2.5 px-4 py-2 transition-colors",
                    checked ? "bg-accent/[0.05]" : "hover:bg-[var(--surface-hover)]",
                  )}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(event) => {
                      const next = new Set(selected);
                      if (event.target.checked) next.add(item.model_id);
                      else next.delete(item.model_id);
                      setSelected(next);
                    }}
                    className="h-3.5 w-3.5 accent-accent"
                  />
                  <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-200">
                    {item.model_id}
                  </span>
                  <span className="shrink-0 rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-400">
                    {item.suggested_modality === "vision" ? t("ai.dirVision") : t("ai.dirText")} ·{" "}
                    {item.suggested_context_tokens
                      ? `${Math.round(item.suggested_context_tokens / 1000)}K`
                      : "-"}
                  </span>
                </label>
              );
            })
          )}
        </div>
      </Modal>

      <div className="mt-3 space-y-2">
        {rows.map((entry) => {
          const open = expanded === entry.id;
          const isActive = entry.model_id === activeModel;
          return (
            <div
              key={entry.id}
              className={cn(
                "overflow-hidden rounded-lg border transition-colors",
                isActive
                  ? "border-accent/45 bg-accent/[0.05]"
                  : "border-line bg-[var(--surface-sunken)] hover:border-line-strong",
              )}
            >
              <div className="flex flex-wrap items-center gap-2 p-2 sm:flex-nowrap">
                <EntryTextField
                  value={entry.model_id}
                  onCommit={(nextId) => {
                    void renameModel(entry, nextId);
                  }}
                  required
                  className="h-8 flex-[1.2] font-mono text-meta"
                  spellCheck={false}
                />
                <EntryTextField
                  value={entry.display_name}
                  onCommit={(nextName) => {
                    if (nextName !== entry.display_name) {
                      patch(entry, { display_name: nextName });
                    }
                  }}
                  placeholder={t("ai.dirDisplayName")}
                  className="h-8 flex-1 text-meta"
                />
                <div className="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    onClick={() => onPickActive(entry.model_id)}
                    title={t("ai.dirUseAsChat")}
                    className={cn(
                      "inline-flex cursor-pointer items-center gap-1 rounded-md border px-2 py-1 text-micro font-medium transition-colors",
                      isActive
                        ? "border-accent/40 bg-accent/15 text-accent-soft"
                        : "border-line bg-[var(--surface-sunken)] text-slate-400 hover:border-line-strong hover:text-slate-100",
                    )}
                  >
                    {isActive ? <Check className="h-3 w-3" /> : null}
                    <span>{isActive ? t("ai.dirActive") : t("ai.dirUse")}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setExpanded(open ? null : entry.id)}
                    className="cursor-pointer rounded-md p-1.5 text-slate-400 transition-colors hover:bg-[var(--surface-active)] hover:text-slate-100"
                    aria-label={t("ai.dirExpand")}
                  >
                    <ChevronDown className={cn("h-3.5 w-3.5 transition-transform", open && "rotate-180")} />
                  </button>
                  <button
                    type="button"
                    onClick={() => remove.mutate(entry.id)}
                    className="cursor-pointer rounded-md p-1.5 text-slate-500 transition-colors hover:bg-rose/10 hover:text-rose"
                    aria-label={t("common.delete")}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>

              {open ? (
                <div className="space-y-3 border-t border-line/70 bg-[var(--surface-sunken)] p-3">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <Label className="text-micro text-slate-400">{t("ai.dirContext")}</Label>
                      <TokenField
                        value={entry.context_tokens}
                        onCommit={(value) => patch(entry, { context_tokens: value })}
                        placeholder="128K / 1M"
                      />
                    </div>
                    <div>
                      <Label className="text-micro text-slate-400">{t("ai.dirMaxOut")}</Label>
                      <TokenField
                        value={entry.max_output_tokens}
                        onCommit={(value) => patch(entry, { max_output_tokens: value })}
                        placeholder="4K / 8K"
                      />
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-[var(--surface-sunken)] px-3 py-2">
                    <span className="text-micro font-medium text-slate-400">
                      {t("ai.dirInputType")}
                    </span>
                    <div className="flex flex-wrap items-center gap-4">
                      <label className="flex items-center gap-1.5 text-meta text-slate-400">
                        <input
                          type="checkbox"
                          checked
                          disabled
                          className="h-3.5 w-3.5 accent-accent"
                        />
                        {t("ai.dirText")}
                      </label>
                      <label className="flex cursor-pointer items-center gap-1.5 text-meta text-slate-200">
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
                      <label className="flex cursor-pointer items-center gap-1.5 text-meta text-slate-300">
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
          <div className="rounded-lg border border-dashed border-line bg-[var(--surface-sunken)] px-3 py-4 text-center">
            <p className="text-meta text-slate-400">{t("ai.dirEmptyTable")}</p>
            <button
              type="button"
              onClick={() => {
                setFetching(true);
                fetchModels.mutate();
              }}
              className="mt-2.5 inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-[var(--surface-hover)] px-3 py-1.5 text-meta font-medium text-slate-200 transition-colors hover:border-accent/40 hover:text-accent"
            >
              <Plus className="h-3.5 w-3.5" />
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
          className="mt-2.5 inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-[var(--surface-sunken)] px-3 py-1.5 text-meta font-medium text-slate-300 transition-colors hover:border-accent/40 hover:text-accent"
        >
          <Plus className="h-3.5 w-3.5" />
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
  const cancellingRef = useRef(false);
  const skipNextBlurRef = useRef(false);
  const lastCommittedRef = useRef<number | null | undefined>(undefined);
  useEffect(() => {
    lastCommittedRef.current = undefined;
  }, [value]);
  const shown = focused ? draft : value === null ? "" : String(value);
  const commit = () => {
    setFocused(false);
    if (cancellingRef.current) {
      cancellingRef.current = false;
      setDraft(value === null ? "" : String(value));
      return;
    }
    const text = draft.trim();
    if (!text) {
      if (value !== null && lastCommittedRef.current !== null) {
        lastCommittedRef.current = null;
        onCommit(null);
      }
      return;
    }
    const parsed = parseTokenCount(text);
    if (parsed === null) {
      setDraft(value === null ? "" : String(value));
      return;
    }
    if (parsed !== value && parsed !== lastCommittedRef.current) {
      lastCommittedRef.current = parsed;
      onCommit(parsed);
    }
    setDraft(String(parsed));
  };
  return (
    <Input
      value={shown}
      placeholder={placeholder}
      onFocus={() => {
        cancellingRef.current = false;
        skipNextBlurRef.current = false;
        lastCommittedRef.current = undefined;
        setFocused(true);
        setDraft(value === null ? "" : String(value));
      }}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        if (skipNextBlurRef.current) {
          skipNextBlurRef.current = false;
          return;
        }
        commit();
      }}
      onKeyDown={(event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          commit();
          skipNextBlurRef.current = true;
          event.currentTarget.blur();
        } else if (event.key === "Escape") {
          event.preventDefault();
          cancellingRef.current = true;
          skipNextBlurRef.current = true;
          setDraft(value === null ? "" : String(value));
          setFocused(false);
          event.currentTarget.blur();
        }
      }}
      className="mt-1 h-8 font-mono text-meta"
      spellCheck={false}
    />
  );
}

function EntryTextField({
  value,
  onCommit,
  placeholder,
  required = false,
  className,
  spellCheck,
}: {
  value: string;
  onCommit: (next: string) => void;
  placeholder?: string;
  required?: boolean;
  className?: string;
  spellCheck?: boolean;
}) {
  const [draft, setDraft] = useState(value);
  const [focused, setFocused] = useState(false);
  const cancellingRef = useRef(false);
  const skipNextBlurRef = useRef(false);
  const lastCommittedRef = useRef<string | null>(null);
  useEffect(() => {
    lastCommittedRef.current = null;
  }, [value]);
  const shown = focused ? draft : value;
  const commit = () => {
    setFocused(false);
    if (cancellingRef.current) {
      cancellingRef.current = false;
      setDraft(value);
      return;
    }
    const trimmed = draft.trim();
    if (required && !trimmed) {
      setDraft(value);
      return;
    }
    if (trimmed !== value && trimmed !== lastCommittedRef.current) {
      lastCommittedRef.current = trimmed;
      onCommit(trimmed);
    }
    setDraft(trimmed || value);
  };
  return (
    <Input
      value={shown}
      placeholder={placeholder}
      onFocus={() => {
        cancellingRef.current = false;
        skipNextBlurRef.current = false;
        lastCommittedRef.current = null;
        setFocused(true);
        setDraft(value);
      }}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        if (skipNextBlurRef.current) {
          skipNextBlurRef.current = false;
          return;
        }
        commit();
      }}
      onKeyDown={(event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          commit();
          skipNextBlurRef.current = true;
          event.currentTarget.blur();
        } else if (event.key === "Escape") {
          event.preventDefault();
          cancellingRef.current = true;
          skipNextBlurRef.current = true;
          setDraft(value);
          setFocused(false);
          event.currentTarget.blur();
        }
      }}
      className={className}
      spellCheck={spellCheck}
    />
  );
}
