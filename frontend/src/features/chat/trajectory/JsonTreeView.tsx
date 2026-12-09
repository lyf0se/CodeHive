import { useState } from "react";
import { Check, ChevronDown, ChevronRight, Copy } from "lucide-react";

import { useI18n } from "@/i18n";

function JsonNode({
  name,
  value,
  depth,
  collapsedLines,
}: {
  name?: string;
  value: unknown;
  depth: number;
  collapsedLines: number;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(depth < 2);
  const [textExpanded, setTextExpanded] = useState(false);

  const indentStyle = { paddingLeft: depth > 0 ? 12 : 0 };

  if (value === null || typeof value !== "object") {
    if (typeof value === "string") {
      const lines = value.split("\n");
      const tooLong = lines.length > collapsedLines || value.length > 260;
      const shown =
        tooLong && !textExpanded
          ? lines.slice(0, collapsedLines).join("\n").slice(0, 260) + "…"
          : value;
      return (
        <div style={indentStyle} className="font-mono text-[11.5px] leading-[1.55]">
          {name !== undefined ? (
            <span className="text-sky-400">{name}: </span>
          ) : null}
          <span className="whitespace-pre-wrap break-all text-emerald-400 dark:text-emerald-300">
            &quot;{shown}&quot;
          </span>
          {tooLong ? (
            <button
              type="button"
              onClick={() => setTextExpanded((v) => !v)}
              className="ml-1.5 cursor-pointer rounded border border-line bg-[var(--surface-sunken)] px-1 text-[10px] text-slate-300 hover:text-white"
            >
              {textExpanded ? t("traj.collapseText") : t("traj.expandText")}
            </button>
          ) : null}
        </div>
      );
    }

    const literalColor =
      typeof value === "number"
        ? "text-amber-400"
        : typeof value === "boolean"
          ? "text-violet-400"
          : "text-slate-400";
    return (
      <div style={indentStyle} className="font-mono text-[11.5px] leading-[1.55]">
        {name !== undefined ? <span className="text-sky-400">{name}: </span> : null}
        <span className={literalColor}>{String(value)}</span>
      </div>
    );
  }

  const isArray = Array.isArray(value);
  const entries = isArray
    ? value.map((v, i) => [String(i), v] as const)
    : Object.entries(value as Record<string, unknown>);

  if (entries.length === 0) {
    return (
      <div style={indentStyle} className="font-mono text-[11.5px] leading-[1.55]">
        {name !== undefined ? <span className="text-sky-400">{name}: </span> : null}
        <span className="text-slate-400">{isArray ? "[]" : "{}"}</span>
      </div>
    );
  }

  return (
    <div style={indentStyle} className="font-mono text-[11.5px] leading-[1.55]">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="inline-flex cursor-pointer items-center gap-0.5 text-left hover:text-slate-100"
      >
        {open ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-slate-400" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-slate-400" />
        )}
        {name !== undefined ? <span className="text-sky-400">{name}: </span> : null}
        <span className="text-slate-400">
          {isArray ? `Array(${entries.length})` : open ? "{" : `{…${entries.length}}`}
        </span>
      </button>
      {open ? (
        <div className="ml-1 border-l border-line pl-1.5">
          {entries.map(([key, item]) => (
            <JsonNode
              key={key}
              name={key}
              value={item}
              depth={depth + 1}
              collapsedLines={collapsedLines}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** 语法高亮、可折叠 JSON 树视图（支持复制完整 JSON）。 */
export function JsonTreeView({
  data,
  preview = false,
  showCopy = false,
}: {
  data: unknown;
  preview?: boolean;
  showCopy?: boolean;
}) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    const text = typeof data === "string" ? data : JSON.stringify(data, null, 2);
    void navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  };

  return (
    <div className="relative">
      {showCopy ? (
        <div className="mb-1.5 flex justify-end">
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex cursor-pointer items-center gap-1 rounded border border-line bg-[var(--surface-sunken)] px-2 py-0.5 text-[11px] text-slate-300 hover:border-line-strong hover:text-slate-100"
          >
            {copied ? (
              <>
                <Check className="h-3 w-3 text-mint" />
                {t("traj.copied")}
              </>
            ) : (
              <>
                <Copy className="h-3 w-3" />
                {t("traj.copy")}
              </>
            )}
          </button>
        </div>
      ) : null}
      <JsonNode value={data} depth={0} collapsedLines={preview ? 3 : 12} />
    </div>
  );
}
