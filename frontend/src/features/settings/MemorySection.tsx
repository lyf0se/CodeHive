import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Archive,
  Brain,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  FileCode2,
  Pencil,
  Pin,
  PinOff,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Tag,
  Trash2,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Input, Label, Textarea } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { requestConversation } from "@/features/chat/conversationBridge";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { MemoryEntry, MemoryKind, MemoryScope } from "@/lib/types";
import { cn, formatDateTime, timeAgo } from "@/lib/utils";
import { useSettingsStore } from "@/store/settings";

const KIND_OPTIONS: MemoryKind[] = [
  "preference",
  "constraint",
  "decision",
  "fact",
  "bugfix",
  "todo",
  "episode",
];
const SCOPE_OPTIONS: MemoryScope[] = ["project", "global"];
const IMPORTANCE_OPTIONS = [1, 2, 3, 4, 5];
const PAGE_SIZE = 20;
const selectClass =
  "h-8 w-full cursor-pointer rounded-lg border border-line bg-ink-950/75 px-2.5 text-meta text-slate-200 outline-none transition hover:border-line-strong focus:border-accent/55";

const KIND_TONES: Record<MemoryKind, string> = {
  preference: "border-violet/30 bg-violet/10 text-violet",
  constraint: "border-rose/30 bg-rose/10 text-rose",
  decision: "border-accent/30 bg-accent/10 text-accent-soft",
  fact: "border-mint/30 bg-mint/10 text-mint",
  bugfix: "border-amber/30 bg-amber/10 text-amber",
  todo: "border-line-strong bg-white/[0.05] text-slate-300",
  episode: "border-line bg-white/[0.03] text-slate-400",
};

interface Draft {
  title: string;
  content: string;
  kind: MemoryKind;
  scope: MemoryScope;
  importance: number;
  files: string;
  tags: string;
  pinned: boolean;
}

const EMPTY_DRAFT: Draft = {
  title: "",
  content: "",
  kind: "fact",
  scope: "project",
  importance: 3,
  files: "",
  tags: "",
  pinned: false,
};

function draftFrom(entry: MemoryEntry): Draft {
  return {
    title: entry.title,
    content: entry.content,
    kind: entry.kind,
    scope: entry.scope,
    importance: entry.importance,
    files: entry.files.join(", "),
    tags: entry.tags.join(", "),
    pinned: entry.pinned,
  };
}

function splitList(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

/** AI 长期记忆库：左栏检索筛选与摘要列表，右栏杂志式详情画布与重要度仪表盘。 */
export function MemorySection({ workspaceId }: { workspaceId: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [term, setTerm] = useState("");
  const [debounced, setDebounced] = useState("");
  const [kind, setKind] = useState<"all" | MemoryKind>("all");
  const [scope, setScope] = useState<"all" | MemoryScope>("all");
  const [pinnedOnly, setPinnedOnly] = useState(false);
  const [offset, setOffset] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [confirm, setConfirm] = useState<{ entry: MemoryEntry; hard: boolean } | null>(
    null,
  );

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(term.trim()), 260);
    return () => clearTimeout(timer);
  }, [term]);

  useEffect(() => {
    setOffset(0);
  }, [debounced, kind, scope, pinnedOnly]);

  const entries = useQuery({
    queryKey: [
      "memory-entries",
      workspaceId,
      debounced,
      kind,
      scope,
      pinnedOnly,
      offset,
    ],
    queryFn: () =>
      api.memoryEntries(workspaceId, {
        query: debounced || undefined,
        kind: kind === "all" ? undefined : kind,
        scope: scope === "all" ? undefined : scope,
        pinned: pinnedOnly ? true : undefined,
        limit: PAGE_SIZE,
        offset,
      }),
  });
  const items = useMemo(() => entries.data?.items ?? [], [entries.data]);
  const total = entries.data?.total ?? 0;
  const selected = items.find((entry) => entry.id === selectedId) ?? null;

  useEffect(() => {
    if (!items.length) {
      if (selectedId) setSelectedId(null);
      return;
    }
    if (!selectedId || !items.some((entry) => entry.id === selectedId)) {
      setSelectedId(items[0].id);
    }
  }, [items, selectedId]);

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["memory-entries", workspaceId] });

  const save = useMutation({
    mutationFn: () => {
      const body = {
        kind: draft.kind,
        title: draft.title.trim(),
        content: draft.content.trim(),
        files: splitList(draft.files),
        tags: splitList(draft.tags),
        importance: Number(draft.importance),
        pinned: draft.pinned,
      };
      return editingId
        ? api.updateMemory(workspaceId, editingId, body)
        : api.createMemory(workspaceId, { ...body, scope: draft.scope });
    },
    onSuccess: (entry) => {
      toast.success(editingId ? t("mem.saved") : t("mem.created"));
      setFormOpen(false);
      setEditingId(null);
      setSelectedId(entry.id);
      invalidate();
    },
    onError: (error: Error) =>
      toast.error(t("mem.failed"), { description: error.message }),
  });

  const pin = useMutation({
    mutationFn: (entry: MemoryEntry) =>
      api.updateMemory(workspaceId, entry.id, { pinned: !entry.pinned }),
    onSuccess: invalidate,
    onError: (error: Error) =>
      toast.error(t("mem.failed"), { description: error.message }),
  });

  const reflect = useMutation({
    mutationFn: () => api.reflectMemory(workspaceId, true),
    onSuccess: (data) => {
      if (data.skipped) {
        toast.info(t("mem.reflectSkipped"));
      } else {
        toast.success(
          t("mem.reflected", {
            merged: data.merged,
            superseded: data.superseded,
            archived: data.archived,
            promoted: data.promoted,
          }),
        );
      }
      invalidate();
    },
    onError: (error: Error) =>
      toast.error(t("mem.reflectFailed"), { description: error.message }),
  });

  const remove = useMutation({
    mutationFn: ({ entry, hard }: { entry: MemoryEntry; hard: boolean }) =>
      api.deleteMemory(workspaceId, entry.id, hard),
    onSuccess: (_data, variables) => {
      toast.success(variables.hard ? t("mem.deleted") : t("mem.archived"));
      setConfirm(null);
      setSelectedId(null);
      invalidate();
    },
    onError: (error: Error) =>
      toast.error(t("mem.failed"), { description: error.message }),
  });

  const openCreate = () => {
    setDraft(EMPTY_DRAFT);
    setEditingId(null);
    setFormOpen(true);
  };

  const openEdit = (entry: MemoryEntry) => {
    setDraft(draftFrom(entry));
    setEditingId(entry.id);
    setFormOpen(true);
  };

  const openSource = () => {
    if (!selected?.conversation_id) return;
    navigate(`/w/${workspaceId}/code`);
    requestConversation(workspaceId, selected.conversation_id);
    useSettingsStore.getState().closeSettings();
  };

  const kindLabel = (value: MemoryKind) => t(`mem.kind.${value}`);
  const scopeLabel = (value: MemoryScope) => t(`mem.scope.${value}`);

  return (
    <div className="grid gap-4 lg:grid-cols-[310px_minmax(0,1fr)]">
      {/* 左栏：检索列表 */}
      <section className="panel flex min-h-[500px] flex-col p-3.5">
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-1.5">
              <Brain className="h-3.5 w-3.5 text-accent" />
              <span className="mono-label">{t("mem.title")}</span>
            </div>
            <p className="mt-1 text-micro text-slate-500">
              {t("mem.total", { count: entries.data?.total ?? 0 })}
            </p>
          </div>
          <div className="flex items-center gap-1">
            <Button
              size="icon"
              variant="ghost"
              loading={reflect.isPending}
              onClick={() => reflect.mutate()}
              title={t("mem.reflect")}
            >
              <Sparkles className="h-3.5 w-3.5 text-accent" />
            </Button>
            <Button size="sm" variant="primary" onClick={openCreate}>
              <Plus className="h-3.5 w-3.5" />
              {t("mem.new")}
            </Button>
          </div>
        </div>

        <div className="mt-3 flex gap-1.5">
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <Input
              value={term}
              onChange={(event) => setTerm(event.target.value)}
              placeholder={t("mem.search")}
              className="h-8 pl-8 text-meta"
            />
          </div>
          <Button
            size="icon"
            variant="ghost"
            onClick={() => entries.refetch()}
            title={t("common.refresh")}
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </Button>
        </div>

        <div className="mt-2 grid grid-cols-2 gap-1.5">
          <select
            value={kind}
            onChange={(event) => setKind(event.target.value as "all" | MemoryKind)}
            className={selectClass}
            aria-label={t("mem.kindField")}
          >
            <option value="all">{t("mem.allKinds")}</option>
            {KIND_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {kindLabel(option)}
              </option>
            ))}
          </select>
          <select
            value={scope}
            onChange={(event) => setScope(event.target.value as "all" | MemoryScope)}
            className={selectClass}
            aria-label={t("mem.scopeField")}
          >
            <option value="all">{t("mem.allScopes")}</option>
            {SCOPE_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {scopeLabel(option)}
              </option>
            ))}
          </select>
        </div>

        <label className="mt-2.5 flex cursor-pointer items-center gap-1.5 text-meta text-slate-400">
          <input
            type="checkbox"
            checked={pinnedOnly}
            onChange={(event) => setPinnedOnly(event.target.checked)}
            className="h-3.5 w-3.5 accent-[var(--color-accent)]"
          />
          {t("mem.pinnedOnly")}
        </label>

        <div className="mt-3 min-h-0 flex-1 space-y-1.5 overflow-y-auto pr-0.5">
          {entries.isLoading ? (
            <PageLoading label={t("common.loading")} />
          ) : items.length ? (
            items.map((entry) => {
              const active = selectedId === entry.id;
              return (
                <button
                  key={entry.id}
                  type="button"
                  onClick={() => setSelectedId(entry.id)}
                  className={cn(
                    "relative flex w-full cursor-pointer flex-col gap-1 rounded-xl border px-3 py-2.5 text-left transition",
                    active
                      ? "border-accent/45 bg-accent/[0.08]"
                      : "border-transparent bg-ink-950/35 hover:border-line hover:bg-white/[0.03]",
                  )}
                >
                  {active ? (
                    <span
                      aria-hidden="true"
                      className="absolute inset-y-2.5 left-0 w-0.5 rounded-r-full bg-accent"
                    />
                  ) : null}
                  <div className="flex items-center gap-1.5">
                    {entry.pinned ? (
                      <Pin className="h-3 w-3 shrink-0 text-amber" />
                    ) : null}
                    <span className="truncate text-ui font-medium text-slate-100">
                      {entry.title}
                    </span>
                    <span
                      className={cn(
                        "ml-auto shrink-0 rounded border px-1.5 py-0.5 font-mono text-[9.5px]",
                        KIND_TONES[entry.kind],
                      )}
                    >
                      {kindLabel(entry.kind)}
                    </span>
                  </div>
                  <span className="line-clamp-2 text-micro leading-relaxed text-slate-400">
                    {entry.content}
                  </span>
                  <span className="font-mono text-tiny text-slate-600">
                    {timeAgo(entry.created_at)}
                  </span>
                </button>
              );
            })
          ) : (
            <div className="px-2 py-4 text-center">
              <p className="text-meta text-slate-400">{t("mem.empty")}</p>
              <p className="mt-1 text-micro leading-relaxed text-slate-500">
                {t("mem.emptyHint")}
              </p>
            </div>
          )}
        </div>

        <div className="mt-2 flex items-center justify-between border-t border-line pt-2.5">
          <span className="font-mono text-tiny text-slate-500">
            {t("mem.pageInfo", {
              start: items.length ? offset + 1 : 0,
              end: offset + items.length,
              total,
            })}
          </span>
          <div className="flex items-center gap-0.5">
            <Button
              size="icon"
              variant="ghost"
              disabled={offset <= 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              title={t("mem.prev")}
              aria-label={t("mem.prev")}
            >
              <ChevronLeft className="h-3.5 w-3.5" />
            </Button>
            <Button
              size="icon"
              variant="ghost"
              disabled={offset + PAGE_SIZE >= total}
              onClick={() => setOffset(offset + PAGE_SIZE)}
              title={t("mem.next")}
              aria-label={t("mem.next")}
            >
              <ChevronRight className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
      </section>

      {/* 右栏：记忆详情画布 */}
      <div className="space-y-4">
        {selected ? (
          <section className="panel space-y-4 p-5">
            <div className="flex items-start gap-3">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge tone={KIND_TONES[selected.kind]}>{kindLabel(selected.kind)}</Badge>
                  <Badge>{scopeLabel(selected.scope)}</Badge>
                  {selected.pinned ? (
                    <Badge tone="border-amber/35 bg-amber/10 text-amber">
                      <Pin className="h-2.5 w-2.5" />
                      {t("mem.pinned")}
                    </Badge>
                  ) : null}
                </div>
                <h3 className="mt-2.5 text-[15px] font-semibold tracking-tight text-slate-100">
                  {selected.title}
                </h3>
                <p className="mt-1 font-mono text-tiny text-slate-500">
                  {t("mem.createdAt", { date: formatDateTime(selected.created_at) })} ·{" "}
                  {t("mem.used", { count: selected.use_count })}
                </p>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Button
                  size="icon"
                  variant="ghost"
                  onClick={() => pin.mutate(selected)}
                  title={selected.pinned ? t("mem.unpin") : t("mem.pin")}
                  aria-label={selected.pinned ? t("mem.unpin") : t("mem.pin")}
                >
                  {selected.pinned ? (
                    <PinOff className="h-3.5 w-3.5 text-amber" />
                  ) : (
                    <Pin className="h-3.5 w-3.5" />
                  )}
                </Button>
                <Button
                  size="icon"
                  variant="ghost"
                  onClick={() => openEdit(selected)}
                  title={t("mem.edit")}
                  aria-label={t("mem.edit")}
                >
                  <Pencil className="h-3.5 w-3.5" />
                </Button>
                <Button
                  size="icon"
                  variant="ghost"
                  onClick={() => setConfirm({ entry: selected, hard: false })}
                  title={t("mem.archive")}
                  aria-label={t("mem.archive")}
                >
                  <Archive className="h-3.5 w-3.5" />
                </Button>
                <Button
                  size="icon"
                  variant="ghost"
                  className="hover:text-rose"
                  onClick={() => setConfirm({ entry: selected, hard: true })}
                  title={t("mem.delete")}
                  aria-label={t("mem.delete")}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              </div>
            </div>

            <div className="rounded-xl border border-line bg-ink-950/50 p-4">
              <p className="whitespace-pre-wrap text-[13px] leading-[1.7] text-slate-200">
                {selected.content}
              </p>
            </div>

            {selected.files.length || selected.tags.length ? (
              <div className="flex flex-wrap gap-1.5">
                {selected.files.map((file) => (
                  <Badge key={`file-${file}`} tone="border-line bg-ink-950/60 text-slate-300">
                    <FileCode2 className="h-2.5 w-2.5 text-accent/80" />
                    {file}
                  </Badge>
                ))}
                {selected.tags.map((tag) => (
                  <Badge key={`tag-${tag}`} tone="border-accent/25 bg-accent/[0.06] text-accent-soft">
                    <Tag className="h-2.5 w-2.5" />
                    {tag}
                  </Badge>
                ))}
              </div>
            ) : null}

            {/* 底部元数据仪表条 */}
            <div className="grid gap-3 border-t border-line pt-3.5 sm:grid-cols-3">
              <div className="rounded-lg border border-line bg-ink-950/40 px-3 py-2">
                <div className="font-mono text-[10px] uppercase tracking-wider text-slate-500">
                  {t("mem.importance")}
                </div>
                <div className="mt-1.5 flex items-center gap-1">
                  {[1, 2, 3, 4, 5].map((lv) => (
                    <span
                      key={lv}
                      className={cn(
                        "h-1.5 flex-1 rounded-full",
                        lv <= selected.importance ? "bg-accent" : "bg-white/[0.08]",
                      )}
                    />
                  ))}
                  <span className="ml-1.5 font-mono text-tiny text-slate-300">
                    {selected.importance}/5
                  </span>
                </div>
              </div>

              <div className="rounded-lg border border-line bg-ink-950/40 px-3 py-2">
                <div className="font-mono text-[10px] uppercase tracking-wider text-slate-500">
                  {t("mem.confidence")}
                </div>
                <div className="mt-1.5 flex items-center gap-2">
                  <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-white/[0.08]">
                    <div
                      className="h-full rounded-full bg-mint"
                      style={{ width: `${Math.min(100, Math.round(selected.confidence * 100))}%` }}
                    />
                  </div>
                  <span className="font-mono text-tiny text-slate-300">
                    {selected.confidence.toFixed(2)}
                  </span>
                </div>
              </div>

              <div className="rounded-lg border border-line bg-ink-950/40 px-3 py-2">
                <div className="font-mono text-[10px] uppercase tracking-wider text-slate-500">
                  {t("mem.source")}
                </div>
                <div className="mt-1 flex items-center gap-2 font-mono text-tiny text-slate-300">
                  <span>{selected.source}</span>
                  {selected.conversation_id ? (
                    <button
                      type="button"
                      onClick={openSource}
                      className="ml-auto inline-flex cursor-pointer items-center gap-1 text-accent hover:text-accent-soft"
                      title={t("mem.openSource")}
                    >
                      <ExternalLink className="h-2.5 w-2.5" />
                      {selected.conversation_id.slice(0, 8)}
                    </button>
                  ) : null}
                </div>
              </div>
            </div>
          </section>
        ) : (
          <EmptyState
            icon={Brain}
            title={t("mem.select")}
            description={t("mem.selectHint")}
          />
        )}
      </div>

      <Modal
        open={formOpen}
        onOpenChange={(open) => {
          setFormOpen(open);
          if (!open) setEditingId(null);
        }}
        title={editingId ? t("mem.editTitle") : t("mem.newTitle")}
        description={t("mem.formHint")}
        className="max-w-2xl"
        footer={
          <>
            <Button variant="ghost" onClick={() => setFormOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              loading={save.isPending}
              disabled={!draft.title.trim() || !draft.content.trim()}
              onClick={() => save.mutate()}
            >
              {t("common.save")}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label>{t("mem.titleField")}</Label>
              <Input
                value={draft.title}
                maxLength={200}
                onChange={(event) =>
                  setDraft((value) => ({ ...value, title: event.target.value }))
                }
              />
            </div>
            <div>
              <Label>{t("mem.kindField")}</Label>
              <select
                value={draft.kind}
                onChange={(event) =>
                  setDraft((value) => ({
                    ...value,
                    kind: event.target.value as MemoryKind,
                  }))
                }
                className="h-9 w-full rounded-lg border border-line bg-ink-950/75 px-2.5 text-ui text-slate-200 outline-none focus:border-accent/55"
              >
                {KIND_OPTIONS.map((option) => (
                  <option key={option} value={option} className="bg-ink-850">
                    {kindLabel(option)}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div>
            <Label>{t("mem.contentField")}</Label>
            <Textarea
              rows={6}
              value={draft.content}
              maxLength={1500}
              onChange={(event) =>
                setDraft((value) => ({ ...value, content: event.target.value }))
              }
            />
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label hint={t("mem.filesHint")}>{t("mem.files")}</Label>
              <Input
                value={draft.files}
                onChange={(event) =>
                  setDraft((value) => ({ ...value, files: event.target.value }))
                }
              />
            </div>
            <div>
              <Label hint={t("mem.tagsHint")}>{t("mem.tags")}</Label>
              <Input
                value={draft.tags}
                onChange={(event) =>
                  setDraft((value) => ({ ...value, tags: event.target.value }))
                }
              />
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label>{t("mem.importance")}</Label>
              <select
                value={draft.importance}
                onChange={(event) =>
                  setDraft((value) => ({
                    ...value,
                    importance: Number(event.target.value),
                  }))
                }
                className="h-9 w-full rounded-lg border border-line bg-ink-950/75 px-2.5 text-ui text-slate-200 outline-none focus:border-accent/55"
              >
                {IMPORTANCE_OPTIONS.map((option) => (
                  <option key={option} value={option} className="bg-ink-850">
                    {option}/5
                  </option>
                ))}
              </select>
            </div>
            <div>
              <Label>{t("mem.scopeField")}</Label>
              <select
                value={draft.scope}
                disabled={Boolean(editingId)}
                onChange={(event) =>
                  setDraft((value) => ({
                    ...value,
                    scope: event.target.value as MemoryScope,
                  }))
                }
                className="h-9 w-full rounded-lg border border-line bg-ink-950/75 px-2.5 text-ui text-slate-200 outline-none focus:border-accent/55 disabled:opacity-50"
              >
                {SCOPE_OPTIONS.map((option) => (
                  <option key={option} value={option} className="bg-ink-850">
                    {scopeLabel(option)}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <label className="flex cursor-pointer items-center gap-2 text-meta text-slate-300">
            <input
              type="checkbox"
              checked={draft.pinned}
              onChange={(event) =>
                setDraft((value) => ({ ...value, pinned: event.target.checked }))
              }
              className="h-3.5 w-3.5 accent-[var(--color-accent)]"
            />
            {t("mem.pinned")}
          </label>
        </div>
      </Modal>

      <Modal
        open={Boolean(confirm)}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={
          confirm?.hard ? t("mem.deleteTitle") : t("mem.archiveTitle")
        }
        description={
          confirm?.hard ? t("mem.deleteBody") : t("mem.archiveBody")
        }
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirm(null)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant={confirm?.hard ? "danger" : "primary"}
              loading={remove.isPending}
              onClick={() => confirm && remove.mutate(confirm)}
            >
              {confirm?.hard ? t("mem.delete") : t("mem.archive")}
            </Button>
          </>
        }
      >
        {confirm ? (
          <p className="text-ui leading-relaxed text-slate-400">
            {confirm.entry.title}
          </p>
        ) : null}
      </Modal>
    </div>
  );
}
