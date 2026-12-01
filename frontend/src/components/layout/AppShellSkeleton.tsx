/** 工作区加载骨架屏：匹配新版顶栏、侧轨、侧栏、主区与底栏结构。 */
export function AppShellSkeleton() {
  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-[var(--workbench-bg)]">
      <div className="flex h-11 shrink-0 items-center justify-between border-b border-line bg-ink-900/75 px-3">
        <div className="skeleton h-6 w-40 rounded-lg" />
        <div className="skeleton hidden h-7 w-72 rounded-lg lg:block" />
        <div className="skeleton h-7 w-28 rounded-lg" />
      </div>
      <div className="flex min-h-0 flex-1 gap-1.5 p-1.5">
        <div className="w-12 shrink-0 rounded-xl border border-line bg-ink-900/55" />
        <div className="hidden w-[260px] shrink-0 flex-col rounded-xl border border-line bg-ink-900/40 p-3 lg:flex">
          <div className="skeleton h-6 w-28 rounded-lg" />
          <div className="mt-4 space-y-2">
            {Array.from({ length: 8 }).map((_, index) => (
              <div key={index} className="skeleton h-6 w-full rounded-md opacity-60" />
            ))}
          </div>
        </div>
        <div className="flex min-w-0 flex-1 flex-col rounded-xl border border-line bg-ink-950 p-6">
          <div className="skeleton h-8 w-56 rounded-lg" />
          <div className="skeleton mt-4 h-[72%] w-full rounded-xl opacity-40" />
        </div>
      </div>
      <div className="h-6 shrink-0 border-t border-line bg-ink-900/70" />
    </div>
  );
}
