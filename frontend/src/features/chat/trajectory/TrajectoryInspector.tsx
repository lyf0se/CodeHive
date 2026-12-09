import { useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronRight, Copy, X } from "lucide-react";

import { Markdown } from "@/components/ui/Markdown";
import { useI18n } from "@/i18n";
import { chatAttachmentSrc } from "@/lib/api";
import type { TraceEntry, TraceEntryKind, TraceToolSchema } from "@/lib/types";
import { JsonTreeView } from "./JsonTreeView";
import {
  formatIntegerMs,
  formatLocalTimestamp,
  tryParseJsonContainer,
} from "./projection";
import type { InspectorTab } from "./types";
import css from "./Trajectory.module.css";

function badgeClassForKind(kind: TraceEntryKind, isError: boolean): string {
  if (isError && (kind === "message" || kind === "tool" || kind === "subtool")) {
    return `${css.kindTag} ${css.kindError}`;
  }
  switch (kind) {
    case "user":
      return `${css.kindTag} ${css.kindUser}`;
    case "system":
      return `${css.kindTag} ${css.kindSystem}`;
    case "context":
      return `${css.kindTag} ${css.kindContext}`;
    case "compacted":
      return `${css.kindTag} ${css.kindCompacted}`;
    case "message":
      return `${css.kindTag} ${css.kindAssistant}`;
    case "tool":
      return `${css.kindTag} ${css.kindTool}`;
    case "subtool":
      return `${css.kindTag} ${css.kindSubtool}`;
  }
}

function kindLabelKey(kind: TraceEntryKind) {
  switch (kind) {
    case "system":
      return "traj.kind.system" as const;
    case "user":
      return "traj.kind.user" as const;
    case "context":
      return "traj.kind.context" as const;
    case "compacted":
      return "traj.kind.compacted" as const;
    case "message":
      return "traj.kind.message" as const;
    case "tool":
      return "traj.kind.tool" as const;
    case "subtool":
      return "traj.kind.subtool" as const;
  }
}

function tabsForEntry(entry: TraceEntry): InspectorTab[] {
  if (entry.kind === "tool" || entry.kind === "subtool") {
    return ["overview", "input", "output", "schema", "timing"];
  }
  if (entry.kind === "message") {
    const tabs: InspectorTab[] = ["overview", "preview", "raw"];
    if (entry.usage) tabs.push("usage");
    tabs.push("timing");
    return tabs;
  }
  if (entry.kind === "user") {
    return ["overview", "preview", "raw"];
  }
  return ["overview", "raw"];
}

function CopyTextButton({ text }: { text: string }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);

  return (
    <button
      type="button"
      className={css.copyBtn}
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        });
      }}
    >
      {copied ? <Check className="h-3 w-3 text-mint" /> : <Copy className="h-3 w-3" />}
      <span>{copied ? t("traj.copied") : t("traj.copy")}</span>
    </button>
  );
}

function StartedAtToggle({ ms }: { ms: number | null | undefined }) {
  const { t } = useI18n();
  const [unix, setUnix] = useState(false);
  const formatted = formatLocalTimestamp(ms);
  if (formatted === null || typeof ms !== "number") {
    return <span>{t("traj.timing.na")}</span>;
  }
  return (
    <button
      type="button"
      className={css.timestampBtn}
      title={unix ? t("traj.timing.localHint") : t("traj.timing.unixHint")}
      onClick={() => setUnix((v) => !v)}
    >
      {unix ? (ms / 1000).toFixed(3) : formatted}
    </button>
  );
}

export interface TrajectoryInspectorProps {
  entry: TraceEntry;
  parentEntry?: TraceEntry;
  toolSchema?: TraceToolSchema;
  workspaceId?: string;
  onSelectEntry: (entryId: string) => void;
  onClose: () => void;
}

/** 复刻 DSH 右侧事件详情检查器（可拖动调宽、概述预览联动详情 Tab）。 */
export function TrajectoryInspector({
  entry,
  parentEntry,
  toolSchema,
  workspaceId,
  onSelectEntry,
  onClose,
}: TrajectoryInspectorProps) {
  const { t } = useI18n();
  const [activeTab, setActiveTab] = useState<InspectorTab>("overview");
  const [customWidth, setCustomWidth] = useState<number | null>(null);
  const dragRef = useRef<{ pointerId: number; startX: number; startWidth: number } | null>(null);

  const availableTabs = useMemo(() => tabsForEntry(entry), [entry]);
  useEffect(() => {
    if (!availableTabs.includes(activeTab)) {
      setActiveTab("overview");
    }
  }, [activeTab, availableTabs]);

  useEffect(() => {
    setActiveTab("overview");
  }, [entry.id]);

  const locationText =
    entry.turn != null
      ? entry.step > 0
        ? `${t("traj.turn.label", { turn: entry.turn })} · ${t("traj.group.step", { step: entry.step })}`
        : t("traj.turn.label", { turn: entry.turn })
      : t("traj.turn.between");

  const statusText =
    entry.status === "error"
      ? t("traj.status.error")
      : entry.status === "running"
        ? t("traj.status.running")
        : t("traj.status.completed");

  const parsedInput = useMemo(
    () => tryParseJsonContainer(entry.input_detail),
    [entry.input_detail],
  );
  const parsedOutput = useMemo(
    () => (entry.is_error ? undefined : tryParseJsonContainer(entry.output_detail)),
    [entry.is_error, entry.output_detail],
  );

  const durationText =
    typeof entry.duration_ms === "number"
      ? t("traj.unit.ms", { value: formatIntegerMs(entry.duration_ms) })
      : t("traj.timing.na");

  const renderInputContent = (preview: boolean) => {
    if (entry.input_detail == null || entry.input_detail === "") {
      return <p className={css.payloadPre}>{t("traj.noPayload")}</p>;
    }
    if (parsedInput !== undefined) {
      return <JsonTreeView data={parsedInput} preview={preview} showCopy={!preview} />;
    }
    return <pre className={css.payloadPre}>{String(entry.input_detail)}</pre>;
  };

  const renderOutputContent = (preview: boolean) => {
    if (!entry.output_detail) {
      return <p className={css.payloadPre}>{t("traj.noResult")}</p>;
    }
    if (parsedOutput !== undefined) {
      return <JsonTreeView data={parsedOutput} preview={preview} showCopy={!preview} />;
    }
    return (
      <div>
        {!preview ? (
          <div className="flex justify-end px-3.5 pt-2">
            <CopyTextButton text={entry.output_detail} />
          </div>
        ) : null}
        <pre
          className={`${css.payloadPre} ${entry.is_error ? "text-rose" : ""}`}
        >
          {entry.output_detail}
        </pre>
      </div>
    );
  };

  const renderSchemaContent = () => {
    if (!toolSchema) {
      return <p className={css.payloadPre}>{t("traj.schemaUnavailable")}</p>;
    }
    return (
      <div className={css.schemaBox}>
        <h3 className={css.schemaName}>{toolSchema.name}</h3>
        {toolSchema.description ? (
          <p className={css.schemaDesc}>{toolSchema.description}</p>
        ) : null}
        <div className={css.schemaSubTitle}>{t("traj.schemaParameters")}</div>
        <JsonTreeView data={toolSchema.parameters} />
      </div>
    );
  };

  const renderTimingRows = () => (
    <dl className={css.overviewList}>
      <div className={css.overviewRow}>
        <dt>{t("traj.field.startedAt")}</dt>
        <dd>
          <StartedAtToggle ms={entry.started_at_ms} />
        </dd>
      </div>
      <div className={css.overviewRow}>
        <dt>{t("traj.field.duration")}</dt>
        <dd className="font-mono text-[11.5px]">{durationText}</dd>
      </div>
      {entry.kind === "message" && typeof entry.ttft_ms === "number" ? (
        <div className={css.overviewRow}>
          <dt>{t("traj.field.ttft")}</dt>
          <dd className="font-mono text-[11.5px]">
            {t("traj.unit.ms", { value: formatIntegerMs(entry.ttft_ms) })}
          </dd>
        </div>
      ) : null}
      {entry.kind === "message" && typeof entry.decoding_ms === "number" ? (
        <div className={css.overviewRow}>
          <dt>{t("traj.field.generation")}</dt>
          <dd className="font-mono text-[11.5px]">
            {t("traj.unit.ms", { value: formatIntegerMs(entry.decoding_ms) })}
          </dd>
        </div>
      ) : null}
      {entry.kind === "message" &&
      typeof entry.decoding_ms === "number" &&
      entry.decoding_ms > 0 &&
      entry.usage?.output_tokens ? (
        <div className={css.overviewRow}>
          <dt>{t("traj.field.throughput")}</dt>
          <dd className="font-mono text-[11.5px]">
            {t("traj.unit.tps", {
              value: ((entry.usage.output_tokens * 1000) / entry.decoding_ms).toFixed(1),
            })}
          </dd>
        </div>
      ) : null}
    </dl>
  );

  const renderMarkdownBody = (preview: boolean) => {
    const hasThinking = Boolean(entry.thinking);
    const hasOutput = Boolean(entry.output_detail);
    const hasAttachments = (entry.attachments?.length ?? 0) > 0;

    if (!hasThinking && !hasOutput && !hasAttachments) {
      return <p className={css.payloadPre}>{t("traj.noContent")}</p>;
    }

    return (
      <div>
        {hasThinking ? (
          <details className={css.thinkingBox} open={!preview}>
            <summary className="cursor-pointer py-1 text-[11.5px] font-medium text-slate-300">
              {t("traj.thinking")}
            </summary>
            <div className="py-1 text-[12px]">
              <Markdown content={entry.thinking ?? ""} />
            </div>
          </details>
        ) : null}

        {hasOutput ? (
          <div className={css.markdownBox}>
            <Markdown content={entry.output_detail ?? ""} />
          </div>
        ) : null}

        {hasAttachments ? (
          <div className="space-y-1.5 px-3.5 py-2">
            <div className="text-[11px] font-medium text-slate-400">
              {t("traj.attachments")} ({entry.attachments!.length})
            </div>
            {entry.attachments!.map((att) => (
              <div
                key={att.id || att.name}
                className="flex items-center gap-2.5 rounded-md border border-line bg-[var(--surface-sunken)] p-2"
              >
                {workspaceId && att.id ? (
                  <img
                    src={chatAttachmentSrc(
                      `/api/workspaces/${workspaceId}/chat/attachments/${att.id}`,
                    )}
                    alt={att.name || "attachment"}
                    className="h-10 w-10 rounded object-cover"
                  />
                ) : null}
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[12px] text-slate-200">
                    {att.name || att.id}
                  </div>
                  <div className="font-mono text-[11px] text-slate-500">
                    {att.mime_type}
                    {att.size_bytes ? ` · ${(att.size_bytes / 1024).toFixed(1)} KB` : ""}
                  </div>
                </div>
              </div>
            ))}
          </div>
        ) : null}
      </div>
    );
  };

  return (
    <aside
      className={css.details}
      style={customWidth !== null ? { width: customWidth } : undefined}
      aria-label={t("traj.view.trajectory")}
    >
      <button
        type="button"
        className={css.detailsResizeHandle}
        aria-label="调整详情宽度"
        onPointerDown={(event) => {
          const parent = event.currentTarget.parentElement;
          if (!parent) return;
          dragRef.current = {
            pointerId: event.pointerId,
            startX: event.clientX,
            startWidth: parent.getBoundingClientRect().width,
          };
          event.currentTarget.setPointerCapture?.(event.pointerId);
        }}
        onPointerMove={(event) => {
          const drag = dragRef.current;
          if (!drag || drag.pointerId !== event.pointerId) return;
          const next = Math.min(720, Math.max(300, drag.startWidth + (drag.startX - event.clientX)));
          setCustomWidth(Math.round(next));
        }}
        onPointerUp={(event) => {
          if (dragRef.current?.pointerId === event.pointerId) dragRef.current = null;
        }}
        onDoubleClick={() => setCustomWidth(null)}
      />

      <div className={css.detailsHeader}>
        <div className={css.detailsTitle}>
          <span className={badgeClassForKind(entry.kind, entry.is_error)}>
            {t(kindLabelKey(entry.kind))}
          </span>
          <span className={css.detailsLocation}>{locationText}</span>
        </div>
        <button
          type="button"
          className={css.closeBtn}
          aria-label={t("traj.inspector.close")}
          onClick={onClose}
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className={css.detailTabs} role="tablist">
        {availableTabs.map((tab) => (
          <button
            key={tab}
            type="button"
            role="tab"
            aria-selected={activeTab === tab}
            className={
              activeTab === tab
                ? `${css.detailTab} ${css.detailTabActive}`
                : css.detailTab
            }
            onClick={() => setActiveTab(tab)}
          >
            {t(`traj.inspector.tab.${tab}`)}
          </button>
        ))}
      </div>

      <div className={css.detailBody} role="tabpanel">
        {activeTab === "overview" ? (
          <>
            <dl className={css.overviewList}>
              {parentEntry ? (
                <div className={css.overviewRow}>
                  <dt>{t("traj.field.hierarchy")}</dt>
                  <dd>
                    <button
                      type="button"
                      className={css.hierarchyBtn}
                      onClick={() => onSelectEntry(parentEntry.id)}
                    >
                      <span>
                        {parentEntry.kind === "message"
                          ? t("traj.parent.assistant")
                          : t("traj.parent.tool")}
                      </span>
                      <ChevronRight className="h-3 w-3 text-slate-500" />
                    </button>
                  </dd>
                </div>
              ) : null}

              <div className={css.overviewRow}>
                <dt>{t("traj.field.status")}</dt>
                <dd className={entry.status === "error" ? "text-rose" : undefined}>
                  {statusText}
                </dd>
              </div>

              {entry.model ? (
                <div className={css.overviewRow}>
                  <dt>{t("traj.field.model")}</dt>
                  <dd className="font-mono text-[11.5px]">{entry.model}</dd>
                </div>
              ) : null}

              {entry.usage ? (
                <div className={css.overviewRow}>
                  <dt>{t("traj.field.tokens")}</dt>
                  <dd className="font-mono text-[11.5px]">
                    {t("traj.field.inputTokens")} {entry.usage.input_tokens.toLocaleString("en-US")} ·{" "}
                    {t("traj.field.outputTokens")} {entry.usage.output_tokens.toLocaleString("en-US")}
                  </dd>
                </div>
              ) : null}
            </dl>

            {entry.kind === "tool" || entry.kind === "subtool" ? (
              <>
                <section className={css.overviewSection}>
                  <div className={css.overviewSectionHeader}>
                    <button
                      type="button"
                      className={css.overviewTitleBtn}
                      onClick={() => setActiveTab("input")}
                    >
                      <span>{t("traj.inspector.tab.input")}</span>
                      <ChevronRight className="h-3 w-3 text-slate-500" />
                    </button>
                  </div>
                  <div className={css.overviewPreviewBox}>{renderInputContent(true)}</div>
                </section>

                <section className={css.overviewSection}>
                  <div className={css.overviewSectionHeader}>
                    <button
                      type="button"
                      className={css.overviewTitleBtn}
                      onClick={() => setActiveTab("output")}
                    >
                      <span>{t("traj.inspector.tab.output")}</span>
                      <ChevronRight className="h-3 w-3 text-slate-500" />
                    </button>
                  </div>
                  <div className={css.overviewPreviewBox}>{renderOutputContent(true)}</div>
                </section>

                <section className={css.overviewSection}>
                  <div className={css.overviewSectionHeader}>
                    <button
                      type="button"
                      className={css.overviewTitleBtn}
                      onClick={() => setActiveTab("schema")}
                    >
                      <span>{t("traj.inspector.tab.schema")}</span>
                      <ChevronRight className="h-3 w-3 text-slate-500" />
                    </button>
                  </div>
                  <div className={css.overviewPreviewBox}>{renderSchemaContent()}</div>
                </section>

                <section className={css.overviewSection}>
                  <div className={css.overviewSectionHeader}>
                    <button
                      type="button"
                      className={css.overviewTitleBtn}
                      onClick={() => setActiveTab("timing")}
                    >
                      <span>{t("traj.inspector.tab.timing")}</span>
                      <ChevronRight className="h-3 w-3 text-slate-500" />
                    </button>
                  </div>
                  {renderTimingRows()}
                </section>
              </>
            ) : entry.kind === "message" || entry.kind === "user" ? (
              <>
                <section className={css.overviewSection}>
                  <div className={css.overviewSectionHeader}>
                    <button
                      type="button"
                      className={css.overviewTitleBtn}
                      onClick={() => setActiveTab("preview")}
                    >
                      <span>{t("traj.inspector.tab.preview")}</span>
                      <ChevronRight className="h-3 w-3 text-slate-500" />
                    </button>
                  </div>
                  <div className={css.overviewPreviewBox}>{renderMarkdownBody(true)}</div>
                </section>
                {entry.kind === "message" ? (
                  <section className={css.overviewSection}>
                    <div className={css.overviewSectionHeader}>
                      <button
                        type="button"
                        className={css.overviewTitleBtn}
                        onClick={() => setActiveTab("timing")}
                      >
                        <span>{t("traj.inspector.tab.timing")}</span>
                        <ChevronRight className="h-3 w-3 text-slate-500" />
                      </button>
                    </div>
                    {renderTimingRows()}
                  </section>
                ) : null}
              </>
            ) : (
              <section className={css.overviewSection}>
                <div className={css.overviewSectionHeader}>
                  <button
                    type="button"
                    className={css.overviewTitleBtn}
                    onClick={() => setActiveTab("raw")}
                  >
                    <span>{t("traj.inspector.tab.raw")}</span>
                    <ChevronRight className="h-3 w-3 text-slate-500" />
                  </button>
                </div>
                <div className={css.overviewPreviewBox}>{renderOutputContent(true)}</div>
              </section>
            )}
          </>
        ) : null}

        {activeTab === "input" ? (
          <div className="px-3.5 py-2">{renderInputContent(false)}</div>
        ) : null}

        {activeTab === "output" ? renderOutputContent(false) : null}

        {activeTab === "schema" ? renderSchemaContent() : null}

        {activeTab === "timing" ? renderTimingRows() : null}

        {activeTab === "preview" ? renderMarkdownBody(false) : null}

        {activeTab === "raw" ? (
          <div>
            <div className="flex justify-end px-3.5 pt-2">
              <CopyTextButton text={entry.output_detail ?? entry.thinking ?? entry.label ?? ""} />
            </div>
            <pre className={css.payloadPre}>
              {entry.output_detail ?? entry.thinking ?? entry.label ?? t("traj.noContent")}
            </pre>
          </div>
        ) : null}

        {activeTab === "usage" && entry.usage ? (
          <dl className={css.overviewList}>
            <div className={css.overviewRow}>
              <dt>{t("traj.field.inputTokens")}</dt>
              <dd className="font-mono text-[11.5px]">
                {entry.usage.input_tokens.toLocaleString("en-US")}
              </dd>
            </div>
            <div className={css.overviewRow}>
              <dt>{t("traj.field.cachedTokens")}</dt>
              <dd className="font-mono text-[11.5px]">
                {entry.usage.cache_read_tokens.toLocaleString("en-US")}
              </dd>
            </div>
            <div className={css.overviewRow}>
              <dt>{t("traj.field.cacheWriteTokens")}</dt>
              <dd className="font-mono text-[11.5px]">
                {entry.usage.cache_write_tokens.toLocaleString("en-US")}
              </dd>
            </div>
            <div className={css.overviewRow}>
              <dt>{t("traj.field.outputTokens")}</dt>
              <dd className="font-mono text-[11.5px]">
                {entry.usage.output_tokens.toLocaleString("en-US")}
              </dd>
            </div>
            {entry.usage.cost_usd > 0 ? (
              <div className={css.overviewRow}>
                <dt>{t("traj.field.costUsd")}</dt>
                <dd className="font-mono text-[11.5px]">
                  ${entry.usage.cost_usd.toFixed(6)}
                </dd>
              </div>
            ) : null}
          </dl>
        ) : null}
      </div>
    </aside>
  );
}
