import { Loader2 } from "lucide-react";

import { cn } from "@/lib/utils";

export function Spinner({ className }: { className?: string }) {
  return <Loader2 className={cn("h-4 w-4 animate-spin text-accent", className)} />;
}

export function PageLoading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex h-full min-h-64 flex-col items-center justify-center gap-3 text-slate-500">
      <Spinner className="h-5 w-5" />
      <span className="font-mono text-[11px] uppercase tracking-[0.16em]">{label}</span>
    </div>
  );
}
