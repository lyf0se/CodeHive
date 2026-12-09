/** 工作区加载骨架屏：与通栏分栏的最终布局同构，避免加载完成时版式跳动。 */
export function AppShellSkeleton() {
  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-[var(--workbench-bg)]">
      <div className="flex h-11 shrink-0 items-center justify-between border-b border-line bg-[var(--surface-panel)] px-3">
        <div className="skeleton h-6 w-40 rounded-md" />
        <div className="skeleton hidden h-7 w-72 rounded-md lg:block" />
        <div className="skeleton h-7 w-28 rounded-md" />
      </div>
      <div className="flex min-h-0 flex-1">
        <div className="w-11 shrink-0 border-r border-line bg-[var(--workbench-bg)] py-2">
          <div className="flex flex-col items-center gap-1">
            {Array.from({ length: 5 }).map((_, index) => (
              <div key={index} className="skeleton h-9 w-9 rounded-md opacity-60" />
            ))}
          </div>
        </div>
        <div className="hidden w-[260px] shrink-0 flex-col border-r border-line bg-[var(--surface-sunken)] p-3 lg:flex">
          <div className="skeleton h-6 w-28 rounded-md" />
          <div className="mt-4 space-y-2">
            {Array.from({ length: 8 }).map((_, index) => (
              <div key={index} className="skeleton h-6 w-full rounded-md opacity-60" />
            ))}
          </div>
        </div>
        <div className="flex min-w-0 flex-1 flex-col workbench-ambient bg-[var(--surface-raised)] p-6">
          <div className="skeleton h-8 w-56 rounded-md" />
          <div className="skeleton mt-4 h-[72%] w-full rounded-lg opacity-40" />
        </div>
      </div>
      <div className="h-6 shrink-0 border-t border-line bg-[var(--surface-panel)]" />
    </div>
  );
}
