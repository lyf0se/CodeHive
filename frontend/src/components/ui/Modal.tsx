import type { ReactNode } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * 统一浮层弹窗：纯色抬升面 + 1px 描边 + 单层阴影。
 * 遮罩只压暗背景，不做毛玻璃（模糊会让下层文字与浮层文字互相干扰）。
 *
 * 入场动画由 .modal-overlay / .modal-content 提供，只驱动 transform / opacity，
 * 由合成层完成；prefers-reduced-motion 下自动降级为直接显示。
 */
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
        <Dialog.Overlay className="modal-overlay fixed inset-0 z-50 bg-black/55" />
        <Dialog.Content
          className={cn(
            "modal-content fixed left-1/2 top-1/2 z-50 w-[calc(100vw-2rem)] max-w-xl overflow-hidden rounded-xl border border-line-strong bg-ink-850 shadow-[var(--shadow-panel)] outline-none",
            className,
          )}
        >
          <div className="flex items-start justify-between gap-4 border-b border-line px-5 py-3.5">
            <div>
              <Dialog.Title className="text-ui font-semibold text-slate-100">
                {title}
              </Dialog.Title>
              {description ? (
                <Dialog.Description className="mt-1 text-meta leading-relaxed text-slate-400">
                  {description}
                </Dialog.Description>
              ) : null}
            </div>
            <Dialog.Close className="cursor-pointer rounded-md p-1.5 text-slate-500 transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-200">
              <X className="h-4 w-4" />
            </Dialog.Close>
          </div>
          <div className={cn("max-h-[70vh] overflow-y-auto px-5 py-4", bodyClassName)}>
            {children}
          </div>
          {footer ? (
            <div className="flex items-center justify-end gap-2 border-t border-line px-5 py-3">
              {footer}
            </div>
          ) : null}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
