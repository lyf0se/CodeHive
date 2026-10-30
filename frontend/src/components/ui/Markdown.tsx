import { useMemo } from "react";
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
}

const renderer = new SafeRenderer();

export function Markdown({ content, className }: { content: string; className?: string }) {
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

  return (
    <div
      className={cn("md", className)}
      // Output only contains tags marked itself emitted; raw HTML is escaped above.
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
