import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen,
  FileDiff,
  FlaskConical,
  Folder,
  MessageSquare,
  PanelBottom,
  PanelLeft,
  RefreshCw,
  Search,
  Settings,
  Sparkles,
  SunMoon,
  Workflow,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { cn, shortcut, timeAgo } from "@/lib/utils";
import { useChatCommands } from "@/store/chatCommands";
import { useSettingsStore } from "@/store/settings";
import { useThemeStore } from "@/store/theme";

interface CommandItem {
  id: string;
  group: string;
  label: string;
  hint?: string;
  keywords?: string;
  shortcut?: string;
  icon: typeof Search;
  action: () => void | Promise<void>;
}

export function CommandPalette({
  open,
  onOpenChange,
  current,
  workspaces,
  onOpenAi,
  onOpenDocs,
  onToggleSide,
  onTogglePanel,
  onToggleAi,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  current?: Workspace;
  workspaces: Workspace[];
  onOpenAi: () => void;
  onOpenDocs: () => void;
  onToggleSide: () => void;
  onTogglePanel: () => void;
  onToggleAi: () => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const openSettings = useSettingsStore((state) => state.openSettings);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const conversations = useQuery({
    queryKey: ["command-conversations", current?.id],
    queryFn: () => api.conversations(current!.id, false, "", 6),
    enabled: open && Boolean(current),
  });
  const runs = useQuery({
    queryKey: ["runs", current?.id],
    queryFn: () => api.listRuns(current!.id),
    enabled: open && Boolean(current),
  });

  const applyLatestDiff = async () => {
    if (!current) return;
    const latest = runs.data?.[0];
    if (!latest) {
      toast.info(t("cmd.noRuns"));
      return;
    }
    try {
      const diff = await api.getRunDiff(latest.id);
      if (diff.status !== "proposed") {
        toast.info(t("cmd.noDiff"));
        return;
      }
      if (!window.confirm(t("cmd.applyConfirm", { count: diff.files.length }))) {
        return;
      }
      const result = await api.applyRunDiff(latest.id);
      toast.success(t("cmd.diffApplied", { count: result.files.length }));
      queryClient.invalidateQueries({ queryKey: ["runs", current.id] });
      queryClient.invalidateQueries({ queryKey: ["run", latest.id] });
      queryClient.invalidateQueries({ queryKey: ["run-diff", latest.id] });
    } catch (error) {
      toast.error(t("cmd.applyFailed"), {
        description: error instanceof Error ? error.message : undefined,
      });
    }
  };

  const commands = useMemo<CommandItem[]>(() => {
    const items: CommandItem[] = [];
    if (current) {
      items.push({
        id: "new-session",
        group: t("cmd.actions"),
        label: t("cmd.newSession"),
        icon: Sparkles,
        action: () => {
          useChatCommands.getState().requestNewSession();
          onOpenAi();
        },
      });
    }
    items.push({
      id: "settings",
      group: t("cmd.actions"),
      label: t("cmd.settings"),
      icon: Settings,
      action: () => openSettings("general"),
    });
    if (current) {
      items.push(
        {
          id: "docs",
          group: t("cmd.actions"),
          label: t("cmd.docs"),
          icon: BookOpen,
          action: onOpenDocs,
        },
        {
          id: "tests",
          group: t("cmd.actions"),
          label: t("cmd.tests"),
          icon: FlaskConical,
          action: () => navigate(`/w/${current.id}/tests`),
        },
        {
          id: "reindex",
          group: t("cmd.actions"),
          label: t("cmd.reindex"),
          icon: RefreshCw,
          action: async () => {
            try {
              await api.startIndex(current.id);
              toast.success(t("cmd.reindexStarted"));
              queryClient.invalidateQueries({ queryKey: ["index-jobs", current.id] });
              queryClient.invalidateQueries({ queryKey: ["index", current.id] });
            } catch (error) {
              toast.error(t("cmd.reindexFailed"), {
                description: error instanceof Error ? error.message : undefined,
              });
            }
          },
        },
        {
          id: "apply-diff",
          group: t("cmd.actions"),
          label: t("cmd.applyDiff"),
          icon: FileDiff,
          action: applyLatestDiff,
        },
      );
    }
    items.push(
      {
        id: "toggle-side",
        group: t("cmd.interface"),
        label: t("cmd.toggleSide"),
        shortcut: shortcut("B"),
        icon: PanelLeft,
        action: onToggleSide,
      },
      {
        id: "toggle-panel",
        group: t("cmd.interface"),
        label: t("cmd.togglePanel"),
        shortcut: shortcut("J"),
        icon: PanelBottom,
        action: onTogglePanel,
      },
    );
    if (current) {
      items.push({
        id: "toggle-ai",
        group: t("cmd.interface"),
        label: t("cmd.toggleAi"),
        shortcut: shortcut("I"),
        icon: Sparkles,
        action: onToggleAi,
      });
    }
    items.push({
      id: "theme",
      group: t("cmd.interface"),
      label: t("cmd.theme"),
      icon: SunMoon,
      action: () => useThemeStore.getState().cycle(),
    });

    for (const workspace of workspaces.filter((item) => item.id !== current?.id).slice(0, 6)) {
      items.push({
        id: `workspace-${workspace.id}`,
        group: t("cmd.workspaces"),
        label: t("cmd.switchTo", { name: workspace.name }),
        hint: workspace.root_path,
        icon: Folder,
        action: () => navigate(`/w/${workspace.id}/code`),
      });
    }
    for (const conversation of conversations.data ?? []) {
      items.push({
        id: `conversation-${conversation.id}`,
        group: t("cmd.conversations"),
        label: conversation.title,
        hint: timeAgo(conversation.updated_at),
        icon: MessageSquare,
        action: () => {
          useChatCommands.getState().requestConversation(conversation.id);
          onOpenAi();
        },
      });
    }
    for (const run of (runs.data ?? []).slice(0, 5)) {
      items.push({
        id: `run-${run.id}`,
        group: t("cmd.runs"),
        label: run.goal,
        hint: timeAgo(run.created_at),
        icon: Workflow,
        action: () => navigate(`/w/${current?.id}/runs/${run.id}`),
      });
    }
    return items;
    // applyLatestDiff 刻意不进依赖：它是每次渲染新建的回调，
    // 加入会让 commands 数组在无关渲染时全部重建。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    current,
    workspaces,
    conversations.data,
    runs.data,
    t,
    navigate,
    openSettings,
    onOpenAi,
    onOpenDocs,
    onToggleSide,
    onTogglePanel,
    onToggleAi,
    queryClient,
  ]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return commands;
    return commands.filter((item) =>
      `${item.group} ${item.label} ${item.hint ?? ""} ${item.keywords ?? ""}`
        .toLowerCase()
        .includes(needle),
    );
  }, [commands, query]);

  useEffect(() => {
    setActive(0);
  }, [query, open]);

  useEffect(() => {
    if (!open) return;
    requestAnimationFrame(() => inputRef.current?.focus());
  }, [open]);

  useEffect(() => {
    const element = listRef.current?.querySelector<HTMLElement>(
      `[data-command-index="${active}"]`,
    );
    element?.scrollIntoView({ block: "nearest" });
  }, [active]);

  if (!open) return null;

  const execute = (item: CommandItem) => {
    onOpenChange(false);
    void Promise.resolve(item.action()).catch((error) => {
      toast.error(t("cmd.failed"), {
        description: error instanceof Error ? error.message : undefined,
      });
    });
  };

  return (
    <div
      className="fixed inset-0 z-[60] flex items-start justify-center bg-black/50 px-4 pt-[12vh] backdrop-blur-sm"
      onMouseDown={() => onOpenChange(false)}
    >
      <div
        role="dialog"
        aria-label={t("cmd.title")}
        className="relative w-full max-w-[560px] overflow-hidden rounded-xl border border-line-strong bg-ink-850 shadow-2xl"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="flex items-center gap-2 border-b border-line px-3 py-2">
          <Search className="h-3.5 w-3.5 shrink-0 text-slate-500" />
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "ArrowDown") {
                event.preventDefault();
                setActive((index) => Math.min(index + 1, filtered.length - 1));
              } else if (event.key === "ArrowUp") {
                event.preventDefault();
                setActive((index) => Math.max(index - 1, 0));
              } else if (event.key === "Enter") {
                event.preventDefault();
                const item = filtered[active];
                if (item) execute(item);
              } else if (event.key === "Escape") {
                event.preventDefault();
                onOpenChange(false);
              }
            }}
            placeholder={t("cmd.placeholder")}
            className="min-w-0 flex-1 bg-transparent text-ui text-slate-200 outline-none placeholder:text-slate-600"
          />
          <span className="rounded border border-line bg-ink-950/60 px-1 py-0.5 font-mono text-tiny text-slate-600">
            Esc
          </span>
        </div>

        <div ref={listRef} className="max-h-[55vh] overflow-y-auto p-1">
          {filtered.length ? (
            filtered.map((item, index) => {
              const showGroup =
                index === 0 || filtered[index - 1].group !== item.group;
              return (
                <div key={item.id}>
                  {showGroup ? (
                    <div className="mono-label px-2 pb-1 pt-2">{item.group}</div>
                  ) : null}
                  <button
                    type="button"
                    data-command-index={index}
                    onMouseEnter={() => setActive(index)}
                    onClick={() => execute(item)}
                    className={cn(
                      "flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition",
                      index === active
                        ? "bg-accent/10 text-accent-soft"
                        : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200",
                    )}
                  >
                    <item.icon className="h-3.5 w-3.5 shrink-0" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-meta">{item.label}</span>
                      {item.hint ? (
                        <span className="block truncate font-mono text-tiny text-slate-600">
                          {item.hint}
                        </span>
                      ) : null}
                    </span>
                    {item.shortcut ? (
                      <span className="shrink-0 font-mono text-tiny text-slate-600">
                        {item.shortcut}
                      </span>
                    ) : null}
                  </button>
                </div>
              );
            })
          ) : (
            <p className="px-2 py-5 text-center text-meta text-slate-600">{t("cmd.empty")}</p>
          )}
        </div>

        <div className="border-t border-line px-3 py-1.5 font-mono text-tiny text-slate-600">
          {t("cmd.hint")}
        </div>
      </div>
    </div>
  );
}
