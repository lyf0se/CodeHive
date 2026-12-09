import { memo, useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { Minus, Plus, RotateCcw, X } from "lucide-react";
import { marked, Renderer } from "marked";
import type { Tokens } from "marked";

import { useI18n } from "@/i18n";
import { useSmoothText } from "@/lib/useSmoothText";
import { cn } from "@/lib/utils";

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

const EXPAND_ICON =
  '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/>' +
  '<path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/></svg>';

/**
 * Marked renders whatever the model writes, so every path that can emit an
 * attribute is pinned down here: raw HTML is shown as text, images are dropped,
 * and links are limited to http(s) / mailto. Everything else is marked's own
 * escaped output.
 */
/**
 * 流式渲染保护：临时补齐未闭合的围栏代码块和行内反引号，避免输出中途出现整块闪烁或原始符号泄露。
 */
export function stabilizeStreamingMarkdown(raw: string): string {
  if (!raw) return raw;
  const lines = raw.split("\n");
  let activeFence: string | null = null;
  for (const line of lines) {
    const match = /^\s*(`{3,}|~{3,})/.exec(line);
    if (!match) continue;
    const fenceChar = match[1][0];
    const fenceLen = match[1].length;
    if (!activeFence) {
      activeFence = match[1];
    } else if (activeFence[0] === fenceChar && fenceLen >= activeFence.length && /^\s*[`~]+\s*$/.test(line)) {
      activeFence = null;
    }
  }
  if (activeFence) {
    const trailing = raw.endsWith("\n") ? "" : "\n";
    return `${raw}${trailing}${activeFence}`;
  }

  // 未处于代码块围栏内时，检查末行是否存在未闭合的单个行内反引号
  const lastNewline = raw.lastIndexOf("\n");
  const lastLine = lastNewline >= 0 ? raw.slice(lastNewline + 1) : raw;
  const singleTicks = (lastLine.match(/(?<!\\)(?<!`)`(?!`)/g) ?? []).length;
  if (singleTicks % 2 === 1) {
    return `${raw}\``;
  }
  return raw;
}

/**
 * 将流式 Markdown 切分为已定稿的顶层前置块与末尾活跃块，
 * 以便流式阶段仅重解析末尾活跃块、冻结前置块 DOM，避免全篇 O(N²) 闪跳。
 */
export function splitMarkdownBlocks(source: string): string[] {
  if (!source) return [];
  try {
    const tokens = marked.lexer(source, { gfm: true, breaks: true });
    const blocks: string[] = [];
    for (const token of tokens) {
      const raw = token.raw ?? "";
      if (!raw) continue;
      if (token.type === "space") {
        if (blocks.length > 0) {
          blocks[blocks.length - 1] += raw;
        }
        continue;
      }
      blocks.push(raw);
    }
    return blocks.length > 0 ? blocks : [source];
  } catch {
    return [source];
  }
}

class SafeRenderer extends Renderer {
  override html({ text }: Tokens.HTML | Tokens.Tag): string {
    return escapeHtml(text);
  }

  override image({ text }: Tokens.Image): string {
    return escapeHtml(text);
  }

  override link({ href, title, tokens }: Tokens.Link): string {
    const label = this.parser.parseInline(tokens);
    if (!/^(https?:\/\/|mailto:)/i.test(href)) return label;
    const titleAttr = title ? ` title="${escapeHtml(title)}"` : "";
    return `<a href="${escapeHtml(href)}"${titleAttr} target="_blank" rel="noreferrer noopener">${label}</a>`;
  }

  /** Fenced ```mermaid blocks become placeholders that the effect below draws; regular code fences get a copyable header. */
  override code(token: Tokens.Code): string {
    const language = (token.lang ?? "").trim().split(/\s+/)[0].toLowerCase();
    if (language === "mermaid") {
      return (
        '<div class="mermaid-wrap">' +
        `<button type="button" class="mermaid-expand" aria-label="Expand diagram" title="Expand diagram">${EXPAND_ICON}</button>` +
        `<div class="mermaid" data-mermaid="${encodeURIComponent(token.text)}"></div>` +
        "</div>"
      );
    }
    const label = escapeHtml(language || "code");
    const preHtml = super.code(token);
    return (
      '<div class="md-code-block">' +
      `<div class="md-code-head"><span class="md-code-lang">${label}</span>` +
      '<button type="button" class="md-code-copy" data-copy-code="true">复制</button>' +
      "</div>" +
      preHtml +
      "</div>"
    );
  }
}

const renderer = new SafeRenderer();
let diagramSeq = 0;

function currentTheme(): "light" | "dark" {
  if (typeof document === "undefined") return "dark";
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

function parseMarkdownHtml(source: string): string {
  try {
    return marked.parse(source, {
      renderer,
      gfm: true,
      breaks: true,
      async: false,
    }) as string;
  } catch {
    return escapeHtml(source);
  }
}

const MarkdownChunk = memo(function MarkdownChunk({
  source,
  isTail = false,
}: {
  source: string;
  isTail?: boolean;
}) {
  const html = useMemo(() => {
    const normalized = isTail ? stabilizeStreamingMarkdown(source) : source;
    return parseMarkdownHtml(normalized);
  }, [source, isTail]);

  return (
    <div
      className={cn("md-chunk", isTail && "md-stream-tail")}
      // Output only contains tags marked itself emitted; raw HTML is escaped above.
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
});

export const Markdown = memo(function Markdown({
  content,
  streaming = false,
  className,
}: {
  content: string;
  streaming?: boolean;
  className?: string;
}) {
  const { t } = useI18n();
  const container = useRef<HTMLDivElement>(null);
  const [theme, setTheme] = useState(currentTheme);
  const [diagram, setDiagram] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);

  const smoothContent = useSmoothText(content, streaming);
  const streamBlocks = useMemo(
    () => (streaming ? splitMarkdownBlocks(smoothContent) : []),
    [streaming, smoothContent],
  );
  const staticHtml = useMemo(
    () => (streaming ? "" : parseMarkdownHtml(content)),
    [streaming, content],
  );

  // Diagrams need to be redrawn when the app theme flips.
  useEffect(() => {
    const observer = new MutationObserver(() => setTheme(currentTheme()));
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => observer.disconnect();
  }, []);

  // 代码块横向溢出提示：AI 面板窄，长行代码必然超出容器，而滚动条在代码块
  // 底部、常被输入区挡住。这里给溢出的代码块标 data-overflow，样式据此在右缘
  // 显示渐隐边；滚到最右时撤掉，滚回去再显示。面板宽度变化时重新判定。
  useEffect(() => {
    const root = container.current;
    if (!root) return;

    const blocks = () => Array.from(root.querySelectorAll<HTMLElement>(".md-code-block"));
    const sync = () => {
      for (const block of blocks()) {
        const pre = block.querySelector("pre");
        if (!pre) continue;
        const remaining = pre.scrollWidth - pre.clientWidth - pre.scrollLeft;
        // 留 2px 容差，避免亚像素抖动导致渐隐边闪烁
        block.dataset.overflow = remaining > 2 ? "true" : "false";
      }
    };

    sync();
    const observer = new ResizeObserver(sync);
    observer.observe(root);
    for (const block of blocks()) {
      const pre = block.querySelector("pre");
      if (pre) pre.addEventListener("scroll", sync, { passive: true });
    }
    return () => {
      observer.disconnect();
      for (const block of blocks()) {
        const pre = block.querySelector("pre");
        if (pre) pre.removeEventListener("scroll", sync);
      }
    };
    // streaming 期间内容在增长，每次渲染后都要重新判定
  }, [content, streaming]);

  useEffect(() => {
    const root = container.current;
    // Wait for the answer to finish before drawing: partial mermaid source
    // would render an error or a half diagram on every token.
    if (!root || streaming) return;
    const nodes = Array.from(root.querySelectorAll<HTMLElement>("[data-mermaid]"));
    if (!nodes.length) return;

    let cancelled = false;
    void (async () => {
      try {
        const mermaid = (await import("mermaid")).default;
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: theme === "light" ? "default" : "dark",
          fontFamily: "Inter, system-ui, sans-serif",
          // Keep diagrams at their natural size: the panel is narrow, and
          // shrinking to fit makes labels unreadable. The container scrolls.
          flowchart: { useMaxWidth: false },
          sequence: { useMaxWidth: false },
        });
        for (const node of nodes) {
          const source = decodeURIComponent(node.dataset.mermaid ?? "");
          try {
            const { svg } = await mermaid.render(`mermaid-diagram-${diagramSeq++}`, source);
            if (cancelled) return;
            node.innerHTML = svg;
          } catch {
            if (cancelled) return;
            // Keep the source visible instead of a broken diagram.
            node.classList.add("mermaid--failed");
            node.textContent = source;
          }
        }
      } catch {
        /* the renderer chunk failed to load; placeholders stay empty */
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [staticHtml, theme, streaming]);

  useEffect(() => {
    if (!diagram) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDiagram(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [diagram]);

  const openDiagram = (event: MouseEvent<HTMLDivElement>) => {
    // Don't hijack text selection.
    if (window.getSelection()?.toString()) return;
    const target = event.target as HTMLElement;
    const wrap = target.closest(".mermaid-wrap");
    const diagramEl = wrap?.querySelector(".mermaid");
    if (!wrap || !diagramEl?.querySelector("svg")) return;
    setZoom(1);
    setDiagram(diagramEl.innerHTML);
  };

  const zoomBy = (delta: number) =>
    setZoom((value) => Math.min(3, Math.max(0.5, Math.round((value + delta) * 100) / 100)));

  const handleContainerClick = (event: MouseEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement;
    const copyBtn = target.closest<HTMLButtonElement>("[data-copy-code]");
    if (copyBtn) {
      const codeEl = copyBtn.closest(".md-code-block")?.querySelector("pre code");
      const rawCode = codeEl?.textContent ?? "";
      if (rawCode && typeof navigator !== "undefined" && navigator.clipboard) {
        void navigator.clipboard.writeText(rawCode).then(() => {
          copyBtn.dataset.copied = "true";
          copyBtn.textContent = "已复制";
          window.setTimeout(() => {
            if (copyBtn.isConnected) {
              delete copyBtn.dataset.copied;
              copyBtn.textContent = "复制";
            }
          }, 1500);
        });
      }
      return;
    }
    openDiagram(event);
  };

  if (streaming) {
    return (
      <div
        ref={container}
        className={cn("md is-streaming", className)}
        onClick={handleContainerClick}
      >
        {streamBlocks.map((block, index) => (
          <MarkdownChunk
            key={index}
            source={block}
            isTail={index === streamBlocks.length - 1}
          />
        ))}
      </div>
    );
  }

  return (
    <>
      <div
        ref={container}
        className={cn("md", className)}
        onClick={handleContainerClick}
        // Output only contains tags marked itself emitted; raw HTML is escaped above.
        dangerouslySetInnerHTML={{ __html: staticHtml }}
      />

      {diagram ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t("md.diagram")}
          className="fixed inset-0 z-[80] flex flex-col bg-black/70 p-2 sm:p-6"
          onClick={() => setDiagram(null)}
        >
          <div
            className="mx-auto flex h-full w-full max-w-[1400px] flex-col overflow-hidden rounded-lg border border-line bg-ink-950"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex h-10 shrink-0 items-center gap-2 border-b border-line px-3">
              <span className="mono-label">{t("md.diagram")}</span>
              <div className="ml-auto flex items-center gap-0.5">
                <button
                  type="button"
                  onClick={() => zoomBy(-0.25)}
                  title={t("md.zoomOut")}
                  aria-label={t("md.zoomOut")}
                  className="rounded p-1.5 text-slate-500 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-200"
                >
                  <Minus className="h-3.5 w-3.5" />
                </button>
                <span className="w-10 text-center font-mono text-micro text-slate-500">
                  {Math.round(zoom * 100)}%
                </span>
                <button
                  type="button"
                  onClick={() => zoomBy(0.25)}
                  title={t("md.zoomIn")}
                  aria-label={t("md.zoomIn")}
                  className="rounded p-1.5 text-slate-500 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-200"
                >
                  <Plus className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setZoom(1)}
                  title={t("md.resetZoom")}
                  aria-label={t("md.resetZoom")}
                  className="rounded p-1.5 text-slate-500 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-200"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setDiagram(null)}
                  title={t("common.close")}
                  aria-label={t("common.close")}
                  className="ml-1 rounded p-1.5 text-slate-500 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-200"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
            <div className="min-h-0 flex-1 overflow-auto p-4">
              <div
                style={{ width: `${zoom * 100}%` }}
                className="mx-auto [&_svg]:h-auto [&_svg]:w-full"
                dangerouslySetInnerHTML={{ __html: diagram }}
              />
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
});
