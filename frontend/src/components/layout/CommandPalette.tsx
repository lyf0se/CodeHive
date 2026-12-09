import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen,
  Folder,
  MessageSquare,
  PanelBottom,
  PanelLeft,
  RefreshCw,
  Search,
  Settings,
  Sparkles,
  SunMoon,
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
    return items;
  }, [
    current,
    workspaces,
    conversations.data,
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
      className="fixed inset-0 z-[60] flex items-start justify-center bg-black/55 px-4 pt-[12vh]"
      onMouseDown={() => onOpenChange(false)}
    >
      <div
        role="dialog"
        aria-label={t("cmd.title")}
        className="float-surface popover-enter relative w-full max-w-[560px] overflow-hidden rounded-lg border border-line-strong"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="flex items-center gap-2 border-b border-line px-3 py-2.5">
          <Search className="h-4 w-4 shrink-0 text-accent" />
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
            className="min-w-0 flex-1 bg-transparent text-[14px] text-slate-200 outline-none placeholder:text-slate-600 focus-visible:shadow-none"
          />
          <span className="shrink-0 rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-500">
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
                      "relative flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition-colors",
                      index === active
                        ? "bg-[var(--surface-selected)] text-slate-100"
                        : "text-slate-400 hover:bg-[var(--surface-hover)] hover:text-slate-200",
                    )}
                  >
                    {/* 键盘/悬浮选中指示条：与文件树、设置页导航同一套语言 */}
                    <span
                      aria-hidden="true"
                      className={cn(
                        "pointer-events-none absolute inset-y-1.5 left-0 w-[2px] origin-center rounded-r-full bg-accent transition-transform duration-150",
                        index === active ? "scale-y-100" : "scale-y-0",
                      )}
                    />
                    <item.icon
                      className={cn(
                        "h-3.5 w-3.5 shrink-0 transition-colors duration-150",
                        index === active && "text-accent",
                      )}
                    />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-meta">{item.label}</span>
                      {item.hint ? (
                        <span className="block truncate font-mono text-micro text-slate-600">
                          {item.hint}
                        </span>
                      ) : null}
                    </span>
                    {item.shortcut ? (
                      <span className="shrink-0 font-mono text-micro text-slate-600">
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

        <div className="border-t border-line px-3 py-1.5 font-mono text-micro text-slate-600">
          {t("cmd.hint")}
        </div>
      </div>
    </div>
  );
}
