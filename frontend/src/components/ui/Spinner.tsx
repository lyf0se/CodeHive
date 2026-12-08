import { Loader2 } from "lucide-react";

import { cn } from "@/lib/utils";

export function Spinner({ className }: { className?: string }) {
  return <Loader2 className={cn("h-4 w-4 animate-spin text-accent", className)} />;
}

/** 页面级加载态：只给一个转圈 + 简短文字，不加大写加宽字距的标签。 */
export function PageLoading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex h-full min-h-64 flex-col items-center justify-center gap-3 text-slate-500">
      <Spinner className="h-5 w-5" />
      <span className="text-meta">{label}</span>
    </div>
  );
}
