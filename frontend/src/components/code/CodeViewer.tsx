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

/*
 * Monaco 主题与全局「石墨 + 琥珀」保持一致。
 * 编辑器占屏面积最大，底色和强调色必须与周围界面同色温，
 * 否则代码区会像一块贴上去的异色补丁。
 *
 * 语法色分工（避免与琥珀强调色抢注意力）：
 *   琥珀  —— 类型名、当前行号、光标、选区（与全局强调色同色）
 *   绿    —— 字符串
 *   蓝    —— 数字（冷色，与暖色形成区分）
 *   红    —— 关键字
 *   紫    —— 函数名
 *   灰    —— 注释、变量
 */
function defineThemes(instance: typeof monaco) {
  instance.editor.defineTheme(CODEHIVE_THEME_DARK, {
    base: "vs-dark",
    inherit: true,
    rules: [
      { token: "comment", foreground: "6b6b72", fontStyle: "italic" },
      { token: "keyword", foreground: "f2667a" },
      { token: "string", foreground: "6fcf97" },
      { token: "number", foreground: "7fb4e8" },
      { token: "type", foreground: "e8a33d" },
      { token: "function", foreground: "b39dfa" },
      { token: "variable", foreground: "dcdce0" },
    ],
    colors: {
      // 与 --surface-sunken / --color-terminal 同色，石墨底不带蓝色倾向
      "editor.background": "#0d0d0e",
      "editor.foreground": "#dcdce0",
      "editor.lineHighlightBackground": "#161618",
      "editorLineNumber.foreground": "#4a4a50",
      "editorLineNumber.activeForeground": "#e8a33d",
      "editor.selectionBackground": "#e8a33d38",
      "editor.inactiveSelectionBackground": "#e8a33d1e",
      "editorCursor.foreground": "#e8a33d",
      "editorIndentGuide.background1": "#1c1c1e",
      "editorIndentGuide.activeBackground1": "#2e2e31",
      "editorWidget.background": "#18181a",
      "editorWidget.border": "#2e2e31",
      "scrollbarSlider.background": "#ffffff24",
    },
  });

  instance.editor.defineTheme(CODEHIVE_THEME_LIGHT, {
    base: "vs",
    inherit: true,
    rules: [
      { token: "comment", foreground: "8a877e", fontStyle: "italic" },
      { token: "keyword", foreground: "c2254a" },
      { token: "string", foreground: "0f7a52" },
      { token: "number", foreground: "1d5fa8" },
      { token: "type", foreground: "9a5f0c" },
      { token: "function", foreground: "6a3fd6" },
      { token: "variable", foreground: "2c2a23" },
    ],
    colors: {
      // 与 --color-terminal 浅色同色
      "editor.background": "#faf9f7",
      "editor.foreground": "#2c2a23",
      "editor.lineHighlightBackground": "#f1f0ec",
      "editorLineNumber.foreground": "#a09d94",
      "editorLineNumber.activeForeground": "#9a5f0c",
      "editor.selectionBackground": "#e8a33d45",
      "editor.inactiveSelectionBackground": "#e8a33d22",
      "editorCursor.foreground": "#9a5f0c",
      "editorIndentGuide.background1": "#e7e5e0",
      "editorIndentGuide.activeBackground1": "#d2cfc8",
      "editorWidget.background": "#ffffff",
      "editorWidget.border": "#d2cfc8",
      "scrollbarSlider.background": "#14120e2e",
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
