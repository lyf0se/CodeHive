import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { Minus, Plus, RotateCcw, X } from "lucide-react";
import { marked, Renderer } from "marked";
import type { Tokens } from "marked";

import { useI18n } from "@/i18n";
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

  /** Fenced ```mermaid blocks become placeholders that the effect below draws. */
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
    return super.code(token);
  }
}

const renderer = new SafeRenderer();
let diagramSeq = 0;

function currentTheme(): "light" | "dark" {
  if (typeof document === "undefined") return "dark";
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

export function Markdown({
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

  const html = useMemo(() => {
    try {
      return marked.parse(content, {
        renderer,
        gfm: true,
        breaks: true,
        async: false,
      }) as string;
    } catch {
      return escapeHtml(content);
    }
  }, [content]);

  // Diagrams need to be redrawn when the app theme flips.
  useEffect(() => {
    const observer = new MutationObserver(() => setTheme(currentTheme()));
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => observer.disconnect();
  }, []);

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
  }, [html, theme, streaming]);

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

  return (
    <>
      <div
        ref={container}
        className={cn("md", streaming && "is-streaming", className)}
        onClick={openDiagram}
        // Output only contains tags marked itself emitted; raw HTML is escaped above.
        dangerouslySetInnerHTML={{ __html: html }}
      />

      {diagram ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t("md.diagram")}
          className="fixed inset-0 z-[80] flex flex-col bg-black/70 p-2 backdrop-blur-sm sm:p-6"
          onClick={() => setDiagram(null)}
        >
          <div
            className="mx-auto flex h-full w-full max-w-[1400px] flex-col overflow-hidden rounded-xl border border-line bg-ink-950"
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
                  className="rounded p-1.5 text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200"
                >
                  <Minus className="h-3.5 w-3.5" />
                </button>
                <span className="w-10 text-center font-mono text-[10px] text-slate-500">
                  {Math.round(zoom * 100)}%
                </span>
                <button
                  type="button"
                  onClick={() => zoomBy(0.25)}
                  title={t("md.zoomIn")}
                  aria-label={t("md.zoomIn")}
                  className="rounded p-1.5 text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200"
                >
                  <Plus className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setZoom(1)}
                  title={t("md.resetZoom")}
                  aria-label={t("md.resetZoom")}
                  className="rounded p-1.5 text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setDiagram(null)}
                  title={t("common.close")}
                  aria-label={t("common.close")}
                  className="ml-1 rounded p-1.5 text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200"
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
}
