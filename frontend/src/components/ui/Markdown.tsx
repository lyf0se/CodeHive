import { useEffect, useMemo, useRef, useState } from "react";
import { marked, Renderer } from "marked";
import type { Tokens } from "marked";

import { cn } from "@/lib/utils";

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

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
      return `<div class="mermaid" data-mermaid="${encodeURIComponent(token.text)}"></div>`;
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

export function Markdown({ content, className }: { content: string; className?: string }) {
  const container = useRef<HTMLDivElement>(null);
  const [theme, setTheme] = useState(currentTheme);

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
    if (!root) return;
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
  }, [html, theme]);

  return (
    <div
      ref={container}
      className={cn("md", className)}
      // Output only contains tags marked itself emitted; raw HTML is escaped above.
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
