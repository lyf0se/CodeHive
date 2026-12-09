import { useEffect, useMemo, useState } from "react";
import { Pencil, RotateCcw, Search } from "lucide-react";

import { Input } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { Button } from "@/components/ui/Button";
import { useI18n } from "@/i18n";
import {
  SHORTCUT_COMMANDS,
  comboFromEvent,
  conflictOf,
  formatCombo,
  loadBindings,
  resetBindings,
  saveBindings,
  type ShortcutBindings,
} from "@/lib/shortcuts";
import { cn } from "@/lib/utils";

/**
 * 快捷键设置弹窗（对照 DeepSeek Harness 的快捷键面板）：
 * 搜索、逐条查看、点铅笔重新录制、底部恢复全部默认。
 */
export function ShortcutsDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const [bindings, setBindings] = useState<ShortcutBindings>(loadBindings);
  const [editing, setEditing] = useState<string | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);

  // 重新打开时同步一次（可能在别处恢复过默认）
  useEffect(() => {
    if (open) {
      setBindings(loadBindings());
      setEditing(null);
      setConflict(null);
      setQuery("");
    }
  }, [open]);

  // 录制：捕获下一次组合键
  useEffect(() => {
    if (!editing) return;
    const handler = (event: KeyboardEvent) => {
      event.preventDefault();
      event.stopPropagation();
      if (event.key === "Escape") {
        setEditing(null);
        setConflict(null);
        return;
      }
      const combo = comboFromEvent(event);
      if (!combo) return;
      const other = conflictOf(editing, combo, bindings);
      if (other) {
        const label = SHORTCUT_COMMANDS.find((item) => item.id === other)?.labelKey;
        setConflict(t("set.shortcutConflict", { name: label ? t(label) : other }));
        return;
      }
      const next = { ...bindings, [editing]: combo };
      setBindings(next);
      saveBindings(next);
      setEditing(null);
      setConflict(null);
      window.dispatchEvent(new CustomEvent("codehive:shortcuts-changed"));
    };
    window.addEventListener("keydown", handler, true);
    return () => window.removeEventListener("keydown", handler, true);
  }, [editing, bindings, t]);

  const rows = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return SHORTCUT_COMMANDS.filter((command) => {
      if (!needle) return true;
      const label = t(command.labelKey).toLowerCase();
      const combo = formatCombo(bindings[command.id] ?? "").toLowerCase();
      return label.includes(needle) || combo.includes(needle);
    });
  }, [query, bindings, t]);

  const restore = () => {
    setBindings(resetBindings());
    setEditing(null);
    setConflict(null);
    window.dispatchEvent(new CustomEvent("codehive:shortcuts-changed"));
  };

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title={t("set.shortcuts")}
      className="max-w-lg"
      bodyClassName="p-0"
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={restore}>
            <RotateCcw className="h-3 w-3" />
            {t("set.shortcutReset")}
          </Button>
          <span className="flex-1" />
          {conflict ? (
            <span className="text-micro text-rose">{conflict}</span>
          ) : editing ? (
            <span className="text-micro text-accent">{t("set.shortcutPressKey")}</span>
          ) : null}
        </>
      }
    >
      <div className="border-b border-line px-4 py-2.5">
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t("set.shortcutSearch")}
            className="h-9 pl-8 text-meta"
          />
        </div>
      </div>

      <div>
        {rows.length === 0 ? (
          <p className="px-4 py-8 text-center text-meta text-slate-500">{t("set.shortcutEmpty")}</p>
        ) : (
          rows.map((command) => {
            const isEditing = editing === command.id;
            const parts = formatCombo(bindings[command.id] ?? "")
              .split("+")
              .map((part) => part.trim())
              .filter(Boolean);
            return (
              <div
                key={command.id}
                className={cn(
                  "group flex items-center gap-2.5 border-b border-line/60 px-4 py-2.5 transition-colors last:border-b-0",
                  isEditing ? "bg-accent/[0.08]" : "hover:bg-[var(--surface-hover)]",
                )}
              >
                <span className="min-w-0 flex-1 truncate text-ui text-slate-200">
                  {t(command.labelKey)}
                </span>
                {isEditing ? (
                  <span className="animate-pulse rounded-md border border-accent/45 bg-accent/15 px-2 py-0.5 font-mono text-micro font-medium text-accent-soft">
                    {t("set.shortcutPressKey")}
                  </span>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => {
                        setEditing(command.id);
                        setConflict(null);
                      }}
                      title={t("set.shortcutEdit")}
                      aria-label={`${t("set.shortcutEdit")} ${t(command.labelKey)}`}
                      className="cursor-pointer rounded-md p-1 text-slate-500 opacity-0 transition-colors hover:bg-[var(--surface-active)] hover:text-slate-100 group-hover:opacity-100"
                    >
                      <Pencil className="h-3 w-3" />
                    </button>
                    <div className="flex shrink-0 items-center gap-1">
                      {parts.map((keyPart, idx) => (
                        <kbd
                          key={`${command.id}-${idx}`}
                          className="min-w-[1.5rem] rounded-md border border-line-strong bg-[var(--surface-sunken)] px-1.5 py-0.5 text-center font-mono text-micro text-slate-300 shadow-[inset_0_-1px_0_0_rgba(0,0,0,0.35)]"
                        >
                          {keyPart}
                        </kbd>
                      ))}
                    </div>
                  </>
                )}
              </div>
            );
          })
        )}
      </div>
    </Modal>
  );
}
