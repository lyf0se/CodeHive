import { DiffEditor } from "@monaco-editor/react";

import { cn } from "@/lib/utils";
import { useThemeStore } from "@/store/theme";
import { CODEHIVE_THEME_DARK, CODEHIVE_THEME_LIGHT } from "./CodeViewer";

/**
 * 只读的并排 diff（Monaco DiffEditor），与 VS Code 的源代码管理体验一致：
 * 左侧是 HEAD 版本，右侧是工作区版本，行内高亮新增/删除。
 */
export function DiffViewer({
  original,
  modified,
  language,
  path,
  className,
}: {
  original: string;
  modified: string;
  language: string | null;
  path: string;
  className?: string;
}) {
  const resolvedTheme = useThemeStore((state) => state.resolved);

  return (
    <div className={cn("h-full w-full", className)}>
      <DiffEditor
        key={path}
        height="100%"
        original={original}
        modified={modified}
        language={language ?? "plaintext"}
        theme={resolvedTheme === "dark" ? CODEHIVE_THEME_DARK : CODEHIVE_THEME_LIGHT}
        options={{
          readOnly: true,
          originalEditable: false,
          renderSideBySide: true,
          minimap: { enabled: false },
          fontFamily: '"JetBrains Mono", "Cascadia Code", Consolas, monospace',
          fontSize: 12.5,
          lineHeight: 21,
          letterSpacing: 0.2,
          scrollBeyondLastLine: false,
          smoothScrolling: true,
          automaticLayout: true,
          renderOverviewRuler: false,
          overviewRulerBorder: false,
          hideUnchangedRegions: { enabled: false },
          diffWordWrap: "off",
          wordWrap: "off",
          ignoreTrimWhitespace: false,
          renderIndicators: true,
          padding: { top: 12, bottom: 24 },
          scrollbar: { verticalScrollbarSize: 10, horizontalScrollbarSize: 10 },
          stickyScroll: { enabled: false },
        }}
      />
    </div>
  );
}
