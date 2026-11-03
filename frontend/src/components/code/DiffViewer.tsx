import { useEffect, useMemo, useRef, useState } from "react";
import { DiffEditor, type DiffOnMount } from "@monaco-editor/react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Textarea } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { useDiffComments, commentsFor } from "@/store/diffComments";
import type { DiffLayout } from "@/store/diff";
import { useThemeStore } from "@/store/theme";
import { useCodeFontMetrics } from "@/store/typeScale";
import { CODEHIVE_THEME_DARK, CODEHIVE_THEME_LIGHT } from "./CodeViewer";

export interface DiffSelection {
  path: string;
  startLine: number;
  endLine: number;
  code: string;
  language: string | null;
}

/**
 * 只读的并排 diff（Monaco DiffEditor），与 VS Code 的源代码管理体验一致：
 * 左侧是 HEAD 版本，右侧是工作区版本，行内高亮新增/删除。
 */
export function DiffViewer({
  original,
  modified,
  language,
  path,
  workspaceId,
  layout = "split",
  hideUnchanged = true,
  className,
  onAskAI,
}: {
  original: string;
  modified: string;
  language: string | null;
  path: string;
  workspaceId?: string;
  layout?: DiffLayout;
  hideUnchanged?: boolean;
  className?: string;
  /** 选中 modified 侧代码时，把路径、行号和代码交给 AI 输入框。 */
  onAskAI?: (selection: DiffSelection) => void;
}) {
  const { t } = useI18n();
  const resolvedTheme = useThemeStore((state) => state.resolved);
  const { fontSize, lineHeight } = useCodeFontMetrics();
  const comments = useDiffComments((state) => state.comments);
  const addComment = useDiffComments((state) => state.addComment);
  const pathComments = useMemo(
    () => (workspaceId ? commentsFor(comments, workspaceId, path) : []),
    [comments, workspaceId, path],
  );
  const [mounted, setMounted] = useState(false);
  const [commentTarget, setCommentTarget] = useState<DiffSelection | null>(null);
  const [commentText, setCommentText] = useState("");
  const selectionRef = useRef<{
    startLine: number;
    endLine: number;
    code: string;
    endPosition: { lineNumber: number; column: number };
  } | null>(null);
  const editorRef = useRef<{
    modified: ReturnType<Parameters<DiffOnMount>[0]["getModifiedEditor"]>;
    monaco: Parameters<DiffOnMount>[1];
    decorations: string[];
  } | null>(null);
  const cleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => () => cleanupRef.current?.(), []);

  useEffect(() => {
    const current = editorRef.current;
    if (!mounted || !current) return;
    const { modified: modifiedEditor, monaco } = current;
    const decorations = pathComments.map((comment) => ({
      range: new monaco.Range(comment.startLine, 1, comment.endLine, 1),
      options: {
        isWholeLine: true,
        className: "codehive-comment-line",
        linesDecorationsClassName: "codehive-comment-gutter",
        hoverMessage: { value: `**${t("diff.comment")}**\n\n${comment.note}` },
      },
    }));
    current.decorations = modifiedEditor.deltaDecorations(
      current.decorations,
      decorations,
    );
  }, [mounted, pathComments, t]);

  const handleMount: DiffOnMount = (editor, monaco) => {
    if (!onAskAI && !workspaceId) return;
    try {
      cleanupRef.current?.();
    } catch {
      /* the previous editor may already be disposed */
    }

    const modifiedEditor = editor.getModifiedEditor();
    const node = document.createElement("div");
    node.className = "codehive-diff-actions";
    node.style.display = "none";
    // Keep the selection alive while an action is pressed.
    node.addEventListener("mousedown", (event) => event.preventDefault());

    if (onAskAI) {
      const ask = document.createElement("button");
      ask.type = "button";
      ask.className = "codehive-diff-action";
      ask.textContent = t("chat.askAi");
      ask.title = t("chat.askAiHint");
      ask.addEventListener("click", () => {
        const info = selectionRef.current;
        if (!info) return;
        onAskAI({
          path,
          startLine: info.startLine,
          endLine: info.endLine,
          code: info.code,
          language,
        });
      });
      node.appendChild(ask);
    }

    if (workspaceId) {
      const comment = document.createElement("button");
      comment.type = "button";
      comment.className = "codehive-diff-action";
      comment.textContent = t("diff.comment");
      comment.title = t("diff.commentHint");
      comment.addEventListener("click", () => {
        const info = selectionRef.current;
        if (!info) return;
        setCommentTarget({
          path,
          startLine: info.startLine,
          endLine: info.endLine,
          code: info.code,
          language,
        });
        setCommentText("");
      });
      node.appendChild(comment);
    }

    const widget = {
      getId: () => "codehive-diff-actions",
      getDomNode: () => node,
      getPosition: () =>
        selectionRef.current
          ? {
              position: selectionRef.current.endPosition,
              preference: [monaco.editor.ContentWidgetPositionPreference.BELOW],
            }
          : null,
    };
    modifiedEditor.addContentWidget(widget);

    const update = () => {
      const selection = modifiedEditor.getSelection();
      const model = modifiedEditor.getModel();
      if (!selection || selection.isEmpty() || !model) {
        selectionRef.current = null;
        node.style.display = "none";
        modifiedEditor.layoutContentWidget(widget);
        return;
      }
      selectionRef.current = {
        startLine: selection.startLineNumber,
        endLine: selection.endLineNumber,
        code: model.getValueInRange(selection).slice(0, 4_000),
        endPosition: selection.getEndPosition(),
      };
      node.style.display = "inline-flex";
      modifiedEditor.layoutContentWidget(widget);
    };

    const disposable = modifiedEditor.onDidChangeCursorSelection(update);
    update();
    editorRef.current = { modified: modifiedEditor, monaco, decorations: [] };
    setMounted(true);
    cleanupRef.current = () => {
      disposable.dispose();
      modifiedEditor.removeContentWidget(widget);
      node.remove();
      selectionRef.current = null;
      editorRef.current = null;
    };
  };

  const saveComment = () => {
    const note = commentText.trim();
    if (!workspaceId || !commentTarget || !note) return;
    addComment({
      workspaceId,
      path: commentTarget.path,
      startLine: commentTarget.startLine,
      endLine: commentTarget.endLine,
      code: commentTarget.code,
      language: commentTarget.language,
      note,
    });
    setCommentTarget(null);
    setCommentText("");
    toast.success(t("diff.commentSaved"));
  };

  const commentRef = commentTarget
    ? `${commentTarget.path}:${commentTarget.startLine}${
        commentTarget.endLine === commentTarget.startLine
          ? ""
          : `-${commentTarget.endLine}`
      }`
    : undefined;

  return (
    <>
      <div className={cn("h-full w-full", className)}>
        <DiffEditor
          key={path}
          height="100%"
          original={original}
          modified={modified}
          language={language ?? "plaintext"}
          onMount={handleMount}
          theme={resolvedTheme === "dark" ? CODEHIVE_THEME_DARK : CODEHIVE_THEME_LIGHT}
          options={{
            readOnly: true,
            originalEditable: false,
            renderSideBySide: layout === "split",
            useInlineViewWhenSpaceIsLimited: false,
            minimap: { enabled: false },
            lineDecorationsWidth: 10,
            fontFamily: '"JetBrains Mono", "Cascadia Code", Consolas, monospace',
            fontSize,
            lineHeight,
            letterSpacing: 0.2,
            scrollBeyondLastLine: false,
            smoothScrolling: true,
            automaticLayout: true,
            renderOverviewRuler: false,
            overviewRulerBorder: false,
            hideUnchangedRegions: {
              enabled: hideUnchanged,
              contextLineCount: 3,
              minimumLineCount: 3,
            },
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

      <Modal
        open={Boolean(commentTarget)}
        onOpenChange={(open) => {
          if (!open) {
            setCommentTarget(null);
            setCommentText("");
          }
        }}
        title={t("diff.commentTitle")}
        description={commentRef}
        footer={
          <>
            <Button
              variant="ghost"
              onClick={() => {
                setCommentTarget(null);
                setCommentText("");
              }}
            >
              {t("common.cancel")}
            </Button>
            <Button disabled={!commentText.trim()} onClick={saveComment}>
              {t("common.save")}
            </Button>
          </>
        }
      >
        <Textarea
          value={commentText}
          onChange={(event) => setCommentText(event.target.value)}
          rows={4}
          autoFocus
          placeholder={t("diff.commentPlaceholder")}
        />
      </Modal>
    </>
  );
}
