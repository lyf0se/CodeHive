import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  Folder,
  Globe,
  Hand,
  ShieldCheck,
  SquareTerminal,
} from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import {
  APPROVAL_MODES,
  useApprovalMode,
  type ApprovalMode,
} from "@/store/approvalMode";

const MODE_ICONS = {
  ask: Hand,
  auto: ShieldCheck,
  full: AlertTriangle,
} as const;

const FULL_SCOPE = [
  { icon: Folder, titleKey: "chat.approvalFiles", hintKey: "chat.approvalFilesHint" },
  {
    icon: SquareTerminal,
    titleKey: "chat.approvalCommands",
    hintKey: "chat.approvalCommandsHint",
  },
  { icon: Globe, titleKey: "chat.approvalNetwork", hintKey: "chat.approvalNetworkHint" },
];

/** 输入框里的访问权限选择；“完全访问”必须经过一次确认弹窗才生效。 */
export function ApprovalModeControl() {
  const { t } = useI18n();
  const mode = useApprovalMode((state) => state.mode);
  const setMode = useApprovalMode((state) => state.setMode);
  const [open, setOpen] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const current = APPROVAL_MODES.find((item) => item.value === mode) ?? APPROVAL_MODES[0];
  const Icon = MODE_ICONS[mode];

  useEffect(() => {
    if (!open) return;
    const handler = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("mousedown", handler);
    return () => window.removeEventListener("mousedown", handler);
  }, [open]);

  const choose = (value: ApprovalMode) => {
    setOpen(false);
    if (value === "full" && mode !== "full") {
      setConfirmOpen(true);
      return;
    }
    setMode(value);
  };

  return (
    <div ref={rootRef} className="relative shrink-0">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={t("chat.approvalMode")}
        title={t("chat.approvalMode")}
        onClick={() => setOpen((value) => !value)}
        className={cn(
          "flex h-6 items-center gap-1 rounded-md px-1.5 text-micro transition",
          mode === "full"
            ? "border border-amber-500/40 bg-amber-500/10 text-amber-300 hover:bg-amber-500/15"
            : "text-slate-500 hover:bg-black/[0.05] dark:hover:bg-white/[0.06] hover:text-slate-200",
        )}
      >
        <Icon className="h-3 w-3 shrink-0" />
        <span className="max-w-[92px] truncate">{t(current.labelKey)}</span>
        <ChevronDown className="h-2.5 w-2.5 shrink-0 opacity-60" />
      </button>

      {open ? (
        <div
          role="menu"
          aria-label={t("chat.approvalMode")}
          className="float-surface popover-enter absolute bottom-full left-0 z-30 mb-1.5 w-72 rounded-xl border border-line-strong p-1"
        >
          {APPROVAL_MODES.map((item) => {
            const Meta = MODE_ICONS[item.value];
            const selected = item.value === mode;
            const danger = item.value === "full";
            return (
              <button
                key={item.value}
                type="button"
                role="menuitemradio"
                aria-checked={selected}
                onClick={() => choose(item.value)}
                className="flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left transition hover:bg-white/[0.05]"
              >
                <Meta
                  className={cn(
                    "mt-0.5 h-3.5 w-3.5 shrink-0",
                    danger ? "text-amber-400" : "text-slate-500",
                  )}
                />
                <span className="min-w-0 flex-1">
                  <span
                    className={cn(
                      "block text-micro",
                      danger ? "text-amber-300" : "text-slate-200",
                    )}
                  >
                    {t(item.labelKey)}
                  </span>
                  <span className="mt-0.5 block text-tiny leading-snug text-slate-500">
                    {t(item.hintKey)}
                  </span>
                </span>
                {selected ? (
                  <Check
                    className={cn(
                      "mt-0.5 h-3.5 w-3.5 shrink-0",
                      danger ? "text-amber-400" : "text-accent",
                    )}
                  />
                ) : null}
              </button>
            );
          })}
        </div>
      ) : null}

      <Modal
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        className="max-w-lg"
        title={
          <span className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-amber-400" />
            {t("chat.approvalFullTitle")}
          </span>
        }
        footer={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setConfirmOpen(false)}
            >
              {t("common.cancel")}
            </Button>
            <Button
              variant="danger"
              size="sm"
              onClick={() => {
                setMode("full");
                setConfirmOpen(false);
              }}
            >
              <AlertTriangle className="h-3.5 w-3.5" />
              {t("common.confirm")}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <p className="text-meta leading-relaxed text-slate-400">
            {t("chat.approvalFullBody")}
          </p>
          <div className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-white/[0.02]">
            {FULL_SCOPE.map((item) => (
              <div key={item.titleKey} className="flex items-start gap-2.5 px-3 py-2.5">
                <item.icon className="mt-0.5 h-4 w-4 shrink-0 text-accent/80" />
                <div className="min-w-0">
                  <div className="text-micro text-slate-200">{t(item.titleKey)}</div>
                  <div className="mt-0.5 text-tiny leading-snug text-slate-500">
                    {t(item.hintKey)}
                  </div>
                </div>
              </div>
            ))}
          </div>
          <p className="text-micro leading-relaxed text-slate-500">
            {t("chat.approvalWarning")}
          </p>
        </div>
      </Modal>
    </div>
  );
}
