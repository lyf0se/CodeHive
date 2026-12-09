import {
  Database,
  FileCode2,
  GitBranch,
  Keyboard,
  Sparkles,
  Terminal,
} from "lucide-react";

import { useI18n } from "@/i18n";
import type { Workspace } from "@/lib/types";
import { cn, languageLabel, shortcut } from "@/lib/utils";
import { useSettingsStore } from "@/store/settings";
import { useShortcutsDialog } from "@/store/shortcutsDialog";

/**
 * 底部状态栏：展示工作区连通态、Git 分支与改动、知识库索引状态、
 * 当前打开文件语言与快捷键 / 终端 / AI 助手入口。
 * 文字用界面字体而非等宽：状态栏是密集小字，等宽在 11px 下可读性更差；
 * 数字（改动计数）单独走 tabular-nums，避免刷新时抖动。
 */
export function StatusBar({
  current,
  branch,
  changesCount = 0,
  activePath,
  panelOpen,
  aiOpen,
  onOpenScm,
  onTogglePanel,
  onToggleAi,
}: {
  current?: Workspace;
  branch?: string;
  changesCount?: number;
  activePath?: string;
  panelOpen: boolean;
  aiOpen: boolean;
  onOpenScm?: () => void;
  onTogglePanel: () => void;
  onToggleAi: () => void;
}) {
  const { t } = useI18n();
  const openSettings = useSettingsStore((state) => state.openSettings);
  const openShortcuts = useShortcutsDialog((state) => state.setOpen);
  const indexed = Boolean(current?.active_index_job_id);
  const ext = activePath?.split(".").pop()?.toLowerCase();

  // 状态栏条目：默认弱化，悬浮提亮；激活态用主文字色，不加底色。
  const itemClass = (active?: boolean) =>
    cn(
      "inline-flex h-full cursor-pointer items-center gap-1.5 px-1.5 transition-colors duration-150 hover:text-slate-200",
      active ? "text-slate-200" : "text-slate-500",
    );

  return (
    <footer className="flex h-6 shrink-0 items-center justify-between gap-3 border-t border-line bg-[var(--surface-panel)] px-3 text-micro text-slate-500 select-none shadow-[inset_0_1px_0_0_var(--surface-highlight)]">
      <div className="flex min-w-0 items-center gap-1">
        <span className="inline-flex items-center gap-1.5 px-1.5 text-slate-400">
          <span
            className={cn(
              "h-1.5 w-1.5 rounded-full",
              current ? "bg-mint" : "bg-slate-600",
            )}
          />
          <span className="hidden sm:inline">CodeHive Studio</span>
        </span>

        {current ? (
          <>
            {branch ? (
              <button
                type="button"
                onClick={onOpenScm}
                title={t("scm.changes", { count: changesCount })}
                className={itemClass()}
              >
                <GitBranch className="h-3 w-3" />
                <span className="max-w-[140px] truncate">{branch}</span>
                {changesCount > 0 ? (
                  <span className="tabular-nums text-amber">{changesCount}</span>
                ) : null}
              </button>
            ) : null}

            <button
              type="button"
              onClick={() => openSettings("knowledge")}
              title={indexed ? t("ws.indexReady") : t("ws.noIndex")}
              className={cn(
                itemClass(),
                "hidden md:inline-flex",
                !indexed && "text-amber",
              )}
            >
              <Database className="h-3 w-3" />
              <span>{indexed ? t("ws.indexReady") : t("ws.noIndex")}</span>
            </button>
          </>
        ) : (
          <span className="hidden px-1.5 text-slate-500 sm:inline">智能研发工作台</span>
        )}
      </div>

      <div className="flex shrink-0 items-center gap-1">
        {current && activePath ? (
          <span
            className="hidden items-center gap-1.5 px-1.5 text-slate-500 lg:inline-flex"
            title={activePath}
          >
            <FileCode2 className="h-3 w-3" />
            <span className="max-w-[200px] truncate">{activePath}</span>
            {ext ? (
              <span className="text-slate-600">· {languageLabel(ext)}</span>
            ) : null}
          </span>
        ) : null}

        {current ? (
          <>
            <button
              type="button"
              onClick={onTogglePanel}
              title={t("topbar.togglePanel")}
              className={itemClass(panelOpen)}
            >
              <Terminal className="h-3 w-3" />
              <span className="hidden sm:inline">{t("panel.terminal")}</span>
            </button>
            <button
              type="button"
              onClick={onToggleAi}
              title={t("topbar.toggleAi")}
              className={cn(itemClass(aiOpen), aiOpen && "text-accent-soft")}
            >
              <Sparkles className="h-3 w-3" />
              <span className="hidden sm:inline">Agent</span>
            </button>
          </>
        ) : null}

        <button
          type="button"
          onClick={() => openShortcuts(true)}
          title={`${t("cmd.shortcuts")} (${shortcut("/")})`}
          className={itemClass()}
        >
          <Keyboard className="h-3 w-3" />
          <span className="hidden md:inline">{shortcut("/")}</span>
        </button>
      </div>
    </footer>
  );
}
