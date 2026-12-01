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
 * 底部 24px 精密状态栏：展示工作区连通态、Git 分支与改动、知识库索引状态、
 * 当前打开文件语言与快捷键 / 终端 / AI 助手快捷入口。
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

  return (
    <footer className="flex h-6 shrink-0 items-center justify-between gap-3 border-t border-line bg-ink-900/70 px-2.5 font-mono text-[10px] text-slate-500 select-none">
      <div className="flex min-w-0 items-center gap-2">
        <span className="inline-flex items-center gap-1.5 text-slate-400">
          <span
            className={cn(
              "h-1.5 w-1.5 rounded-full",
              current ? "bg-mint" : "bg-accent",
            )}
          />
          <span className="hidden sm:inline">CodeHive Studio</span>
        </span>

        {current ? (
          <>
            <span className="text-slate-700">/</span>
            {branch ? (
              <button
                type="button"
                onClick={onOpenScm}
                title={t("scm.changes", { count: changesCount })}
                className="inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-slate-400 transition hover:bg-white/[0.06] hover:text-slate-200"
              >
                <GitBranch className="h-2.5 w-2.5 text-accent/80" />
                <span className="max-w-[140px] truncate">{branch}</span>
                {changesCount > 0 ? (
                  <span className="rounded bg-amber/15 px-1 text-[9px] text-amber">
                    {changesCount}
                  </span>
                ) : null}
              </button>
            ) : null}

            <button
              type="button"
              onClick={() => openSettings("knowledge")}
              title={indexed ? t("ws.indexReady") : t("ws.noIndex")}
              className={cn(
                "hidden cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 transition hover:bg-white/[0.06] md:inline-flex",
                indexed ? "text-slate-400 hover:text-slate-200" : "text-amber/90",
              )}
            >
              <Database className="h-2.5 w-2.5" />
              <span>{indexed ? t("ws.indexReady") : t("ws.noIndex")}</span>
            </button>
          </>
        ) : (
          <span className="hidden text-slate-600 sm:inline">· 智能研发工作台</span>
        )}
      </div>

      <div className="flex shrink-0 items-center gap-1.5">
        {current && activePath ? (
          <span
            className="hidden items-center gap-1 rounded bg-white/[0.03] px-1.5 py-0.5 text-slate-400 lg:inline-flex"
            title={activePath}
          >
            <FileCode2 className="h-2.5 w-2.5 text-accent/70" />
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
              className={cn(
                "inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 transition",
                panelOpen
                  ? "bg-white/[0.08] text-slate-200"
                  : "text-slate-500 hover:bg-white/[0.05] hover:text-slate-300",
              )}
            >
              <Terminal className="h-2.5 w-2.5" />
              <span className="hidden sm:inline">{t("panel.terminal")}</span>
            </button>
            <button
              type="button"
              onClick={onToggleAi}
              title={t("topbar.toggleAi")}
              className={cn(
                "inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 transition",
                aiOpen
                  ? "bg-accent/15 text-accent-soft"
                  : "text-slate-500 hover:bg-white/[0.05] hover:text-slate-200",
              )}
            >
              <Sparkles className="h-2.5 w-2.5" />
              <span className="hidden sm:inline">Agent</span>
            </button>
          </>
        ) : null}

        <button
          type="button"
          onClick={() => openShortcuts(true)}
          title={`${t("cmd.shortcuts")} (${shortcut("/")})`}
          className="inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-300"
        >
          <Keyboard className="h-2.5 w-2.5" />
          <span className="hidden md:inline">{shortcut("/")}</span>
        </button>
      </div>
    </footer>
  );
}
