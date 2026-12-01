import { useEffect, useRef } from "react";
import Editor, { loader, type OnMount } from "@monaco-editor/react";
import * as monaco from "monaco-editor";
import editorWorker from "monaco-editor/esm/vs/editor/editor.worker?worker";

import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { useThemeStore } from "@/store/theme";
import { useCodeFontMetrics } from "@/store/typeScale";

(self as unknown as { MonacoEnvironment: unknown }).MonacoEnvironment = {
  getWorker: () => new editorWorker(),
};

loader.config({ monaco });

// 便于本地调试与 Playwright 选区测试；生产构建自动剔除。
if (import.meta.env.DEV) {
  (window as unknown as { monaco: typeof monaco }).monaco = monaco;
}

export const CODEHIVE_THEME_DARK = "codehive-dark";
export const CODEHIVE_THEME_LIGHT = "codehive-light";

export interface CodeSelectionDraft {
  path: string;
  startLine: number;
  endLine: number;
  code: string;
  language: string | null;
  prompt?: string;
}

function defineThemes(instance: typeof monaco) {
  instance.editor.defineTheme(CODEHIVE_THEME_DARK, {
    base: "vs-dark",
    inherit: true,
    rules: [
      { token: "comment", foreground: "64748b", fontStyle: "italic" },
      { token: "keyword", foreground: "fb7185" },
      { token: "string", foreground: "7dd3fc" },
      { token: "number", foreground: "38bdf8" },
      { token: "type", foreground: "fbbf24" },
      { token: "function", foreground: "c4b5fd" },
      { token: "variable", foreground: "e2e8f0" },
    ],
    colors: {
      "editor.background": "#090c12",
      "editor.foreground": "#e2e8f0",
      "editor.lineHighlightBackground": "#111622",
      "editorLineNumber.foreground": "#475569",
      "editorLineNumber.activeForeground": "#38bdf8",
      "editor.selectionBackground": "#0ea5e938",
      "editor.inactiveSelectionBackground": "#0ea5e91e",
      "editorCursor.foreground": "#38bdf8",
      "editorIndentGuide.background1": "#19202e",
      "editorIndentGuide.activeBackground1": "#2a3447",
      "editorWidget.background": "#131823",
      "editorWidget.border": "#2a3447",
      "scrollbarSlider.background": "#47556970",
    },
  });

  instance.editor.defineTheme(CODEHIVE_THEME_LIGHT, {
    base: "vs",
    inherit: true,
    rules: [
      { token: "comment", foreground: "64748b", fontStyle: "italic" },
      { token: "keyword", foreground: "e11d48" },
      { token: "string", foreground: "0369a1" },
      { token: "number", foreground: "0284c7" },
      { token: "type", foreground: "b45309" },
      { token: "function", foreground: "7c3aed" },
      { token: "variable", foreground: "1e293b" },
    ],
    colors: {
      "editor.background": "#ffffff",
      "editor.foreground": "#1e293b",
      "editor.lineHighlightBackground": "#f8fafc",
      "editorLineNumber.foreground": "#94a3b8",
      "editorLineNumber.activeForeground": "#0284c7",
      "editor.selectionBackground": "#bae6fd",
      "editor.inactiveSelectionBackground": "#e0f2fe",
      "editorCursor.foreground": "#0284c7",
      "editorIndentGuide.background1": "#e2e8f0",
      "editorIndentGuide.activeBackground1": "#cbd5e1",
      "editorWidget.background": "#ffffff",
      "editorWidget.border": "#cbd5e1",
      "scrollbarSlider.background": "#94a3b866",
    },
  });
}

defineThemes(monaco);

/** Monaco 代码编辑器：支持主题切换、精准行跳转与源码选区直通 AI 悬浮胶囊。 */
export function CodeViewer({
  content,
  language,
  path,
  line,
  className,
  editable = false,
  onChange,
  onAskAI,
}: {
  content: string;
  language: string | null;
  path: string;
  line?: number;
  className?: string;
  editable?: boolean;
  onChange?: (value: string) => void;
  onAskAI?: (selection: CodeSelectionDraft) => void;
}) {
  const { t } = useI18n();
  const editorRef = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
  const cleanupRef = useRef<(() => void) | null>(null);
  const onAskAIRef = useRef(onAskAI);
  onAskAIRef.current = onAskAI;
  const askLabelRef = useRef(t("chat.askAi"));
  askLabelRef.current = t("chat.askAi");
  const resolvedTheme = useThemeStore((state) => state.resolved);
  const { fontSize, lineHeight } = useCodeFontMetrics();

  useEffect(() => () => cleanupRef.current?.(), [path]);

  const handleMount: OnMount = (editor, monacoInstance) => {
    editorRef.current = editor;
    if (line) {
      editor.revealLineInCenter(line);
      editor.setPosition({ lineNumber: line, column: 1 });
    }

    try {
      cleanupRef.current?.();
    } catch {
      /* 上一个编辑器实例可能已被销毁 */
    }

    if (!onAskAIRef.current) return;

    let selectionInfo: {
      startLine: number;
      endLine: number;
      code: string;
      endPosition: { lineNumber: number; column: number };
    } | null = null;

    const node = document.createElement("div");
    node.className = "codehive-diff-actions";
    node.style.display = "none";
    node.addEventListener("mousedown", (event) => event.preventDefault());

    const askBtn = document.createElement("button");
    askBtn.type = "button";
    askBtn.className = "codehive-diff-action";
    askBtn.textContent = `✦ ${askLabelRef.current}`;
    askBtn.addEventListener("click", () => {
      if (!selectionInfo || !onAskAIRef.current) return;
      onAskAIRef.current({
        path,
        startLine: selectionInfo.startLine,
        endLine: selectionInfo.endLine,
        code: selectionInfo.code,
        language,
      });
    });

    const explainBtn = document.createElement("button");
    explainBtn.type = "button";
    explainBtn.className = "codehive-diff-action";
    explainBtn.textContent = "解释代码";
    explainBtn.addEventListener("click", () => {
      if (!selectionInfo || !onAskAIRef.current) return;
      const ref =
        selectionInfo.startLine === selectionInfo.endLine
          ? `${path}:${selectionInfo.startLine}`
          : `${path}:${selectionInfo.startLine}-${selectionInfo.endLine}`;
      const fence = selectionInfo.code.includes("```") ? "````" : "```";
      onAskAIRef.current({
        path,
        startLine: selectionInfo.startLine,
        endLine: selectionInfo.endLine,
        code: selectionInfo.code,
        language,
        prompt: `请解释这段代码的设计意图、关键逻辑与潜在边界问题 (${ref})：\n${fence}${language ?? ""}\n${selectionInfo.code}\n${fence}`,
      });
    });

    node.appendChild(askBtn);
    node.appendChild(explainBtn);

    const widget: monaco.editor.IContentWidget = {
      getId: () => "codehive-code-actions",
      getDomNode: () => node,
      getPosition: () =>
        selectionInfo
          ? {
              position: selectionInfo.endPosition,
              preference: [monacoInstance.editor.ContentWidgetPositionPreference.BELOW],
            }
          : null,
    };

    editor.addContentWidget(widget);

    const update = () => {
      const selection = editor.getSelection();
      const model = editor.getModel();
      if (!selection || selection.isEmpty() || !model || !onAskAIRef.current) {
        selectionInfo = null;
        node.style.display = "none";
        editor.layoutContentWidget(widget);
        return;
      }
      const code = model.getValueInRange(selection).slice(0, 4_000);
      if (!code.trim()) {
        selectionInfo = null;
        node.style.display = "none";
        editor.layoutContentWidget(widget);
        return;
      }
      selectionInfo = {
        startLine: selection.startLineNumber,
        endLine: selection.endLineNumber,
        code,
        endPosition: selection.getEndPosition(),
      };
      node.style.display = "inline-flex";
      editor.layoutContentWidget(widget);
    };

    const disposable = editor.onDidChangeCursorSelection(update);
    cleanupRef.current = () => {
      disposable.dispose();
      editor.removeContentWidget(widget);
      node.remove();
      selectionInfo = null;
    };
  };

  useEffect(() => {
    const editor = editorRef.current;
    if (!editor || !line) return;
    editor.revealLineInCenter(line);
    editor.setPosition({ lineNumber: line, column: 1 });
    editor.focus();
  }, [line, path]);

  return (
    <div className={cn("h-full w-full", className)}>
      <Editor
        key={path}
        height="100%"
        path={path}
        language={language ?? "plaintext"}
        value={content}
        onChange={(value) => onChange?.(value ?? "")}
        theme={resolvedTheme === "dark" ? CODEHIVE_THEME_DARK : CODEHIVE_THEME_LIGHT}
        onMount={handleMount}
        options={{
          readOnly: !editable,
          minimap: { enabled: false },
          fontFamily: '"JetBrains Mono", "Cascadia Code", Consolas, monospace',
          fontSize,
          lineHeight,
          letterSpacing: 0.2,
          scrollBeyondLastLine: false,
          smoothScrolling: true,
          cursorBlinking: "smooth",
          renderLineHighlight: "all",
          padding: { top: 14, bottom: 24 },
          glyphMargin: false,
          folding: true,
          lineNumbersMinChars: 4,
          overviewRulerBorder: false,
          overviewRulerLanes: 0,
          hideCursorInOverviewRuler: true,
          automaticLayout: true,
          contextmenu: false,
          wordWrap: "off",
          stickyScroll: { enabled: false },
        }}
      />
    </div>
  );
}
