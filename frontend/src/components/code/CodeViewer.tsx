import { useEffect, useRef } from "react";
import Editor, { loader, type OnMount } from "@monaco-editor/react";
import * as monaco from "monaco-editor";
import editorWorker from "monaco-editor/esm/vs/editor/editor.worker?worker";

import { cn } from "@/lib/utils";
import { useThemeStore } from "@/store/theme";
import { useCodeFontMetrics } from "@/store/typeScale";

(self as unknown as { MonacoEnvironment: unknown }).MonacoEnvironment = {
  getWorker: () => new editorWorker(),
};

loader.config({ monaco });

// Handy for debugging and Playwright selection tests; stripped from production builds.
if (import.meta.env.DEV) {
  (window as unknown as { monaco: typeof monaco }).monaco = monaco;
}

export const CODEHIVE_THEME_DARK = "codehive-dark";
export const CODEHIVE_THEME_LIGHT = "codehive-light";

function defineThemes(instance: typeof monaco) {
  instance.editor.defineTheme(CODEHIVE_THEME_DARK, {
    base: "vs-dark",
    inherit: true,
    rules: [
      { token: "comment", foreground: "8b949e", fontStyle: "italic" },
      { token: "keyword", foreground: "ff7b72" },
      { token: "string", foreground: "a5d6ff" },
      { token: "number", foreground: "79c0ff" },
      { token: "type", foreground: "ffa657" },
      { token: "function", foreground: "d2a8ff" },
      { token: "variable", foreground: "e6edf3" },
    ],
    colors: {
      "editor.background": "#0d1117",
      "editor.foreground": "#e6edf3",
      "editor.lineHighlightBackground": "#161b22",
      "editorLineNumber.foreground": "#6e7681",
      "editorLineNumber.activeForeground": "#58a6ff",
      "editor.selectionBackground": "#264f78",
      "editor.inactiveSelectionBackground": "#1f6feb33",
      "editorCursor.foreground": "#58a6ff",
      "editorIndentGuide.background1": "#21262d",
      "editorIndentGuide.activeBackground1": "#30363d",
      "editorWidget.background": "#161b22",
      "editorWidget.border": "#30363d",
      "scrollbarSlider.background": "#484f5880",
    },
  });

  instance.editor.defineTheme(CODEHIVE_THEME_LIGHT, {
    base: "vs",
    inherit: true,
    rules: [
      { token: "comment", foreground: "6e7781", fontStyle: "italic" },
      { token: "keyword", foreground: "cf222e" },
      { token: "string", foreground: "0a3069" },
      { token: "number", foreground: "0550ae" },
      { token: "type", foreground: "953800" },
      { token: "function", foreground: "8250df" },
      { token: "variable", foreground: "24292f" },
    ],
    colors: {
      "editor.background": "#ffffff",
      "editor.foreground": "#1f2328",
      "editor.lineHighlightBackground": "#f6f8fa",
      "editorLineNumber.foreground": "#8c959f",
      "editorLineNumber.activeForeground": "#0969da",
      "editor.selectionBackground": "#b6d7ff",
      "editor.inactiveSelectionBackground": "#ddf4ff",
      "editorCursor.foreground": "#0969da",
      "editorIndentGuide.background1": "#d0d7de",
      "editorIndentGuide.activeBackground1": "#afb8c1",
      "editorWidget.background": "#ffffff",
      "editorWidget.border": "#d0d7de",
      "scrollbarSlider.background": "#8c959f66",
    },
  });
}

defineThemes(monaco);

export function CodeViewer({
  content,
  language,
  path,
  line,
  className,
  editable = false,
  onChange,
}: {
  content: string;
  language: string | null;
  path: string;
  line?: number;
  className?: string;
  editable?: boolean;
  onChange?: (value: string) => void;
}) {
  const editorRef = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
  const readyRef = useRef(false);
  const resolvedTheme = useThemeStore((state) => state.resolved);
  const { fontSize, lineHeight } = useCodeFontMetrics();

  const handleMount: OnMount = (editor) => {
    editorRef.current = editor;
    readyRef.current = true;
    if (line) {
      editor.revealLineInCenter(line);
      editor.setPosition({ lineNumber: line, column: 1 });
    }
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
