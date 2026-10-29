export function AppShellSkeleton() {
  return (
    <div className="flex h-dvh flex-col gap-1.5 bg-ink-950 p-1.5">
      <div className="flex min-h-0 flex-1 gap-1.5">
        <div className="w-11 shrink-0 rounded-xl border border-line bg-ink-900/40" />
        <div className="hidden w-[260px] shrink-0 flex-col rounded-xl border border-line bg-ink-900/30 p-3 lg:flex">
          <div className="skeleton h-7 w-28 rounded-lg" />
          <div className="mt-4 space-y-2">
            {Array.from({ length: 7 }).map((_, index) => (
              <div key={index} className="skeleton h-6 w-full rounded-md opacity-60" />
            ))}
          </div>
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="h-10 shrink-0 rounded-xl border border-line bg-ink-900/40" />
          <div className="flex-1 rounded-xl border border-line bg-ink-950 p-6">
            <div className="skeleton h-8 w-56 rounded-lg" />
            <div className="skeleton mt-4 h-[70%] w-full rounded-xl opacity-40" />
          </div>
        </div>
      </div>
      <div className="h-6 shrink-0 rounded-lg border border-line bg-ink-900/40" />
    </div>
  );
}
