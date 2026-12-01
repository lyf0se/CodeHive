import type { ReactNode } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";

import { cn } from "@/lib/utils";

/** 统一浮层弹窗：磨砂玻璃遮罩、内顶高光边线与清晰头部/底部层级。 */
export function Modal({
  open,
  onOpenChange,
  title,
  description,
  children,
  footer,
  className,
  bodyClassName,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm" />
        <Dialog.Content
          className={cn(
            "fixed left-1/2 top-1/2 z-50 w-[calc(100vw-2rem)] max-w-xl -translate-x-1/2 -translate-y-1/2 overflow-hidden rounded-2xl border border-line-strong bg-ink-850/95 shadow-[var(--shadow-panel)] backdrop-blur-xl outline-none [box-shadow:var(--shadow-panel),inset_0_1px_0_0_var(--surface-highlight)]",
            className,
          )}
        >
          <div className="flex items-start justify-between gap-4 border-b border-line bg-white/[0.015] px-5 py-4">
            <div>
              <Dialog.Title className="text-[15px] font-semibold tracking-tight text-slate-100">
                {title}
              </Dialog.Title>
              {description ? (
                <Dialog.Description className="mt-1 text-xs leading-relaxed text-slate-400">
                  {description}
                </Dialog.Description>
              ) : null}
            </div>
            <Dialog.Close className="cursor-pointer rounded-lg p-1.5 text-slate-500 transition hover:bg-white/[0.06] hover:text-slate-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50">
              <X className="h-4 w-4" />
            </Dialog.Close>
          </div>
          <div className={cn("max-h-[70vh] overflow-y-auto px-5 py-4", bodyClassName)}>
            {children}
          </div>
          {footer ? (
            <div className="flex items-center justify-end gap-2 border-t border-line bg-ink-900/70 px-5 py-3">
              {footer}
            </div>
          ) : null}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
