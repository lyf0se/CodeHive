export function AppShellSkeleton() {
  return (
    <div className="flex h-dvh bg-ink-950">
      <div className="hidden w-[244px] shrink-0 flex-col border-r border-line bg-ink-900/60 p-4 lg:flex">
        <div className="skeleton h-8 w-32 rounded-lg" />
        <div className="skeleton mt-6 h-9 w-full rounded-lg" />
        <div className="mt-8 space-y-2">
          {Array.from({ length: 6 }).map((_, index) => (
            <div key={index} className="skeleton h-8 w-full rounded-lg opacity-60" />
          ))}
        </div>
      </div>
      <div className="flex flex-1 flex-col">
        <div className="h-14 border-b border-line" />
        <div className="flex-1 p-6">
          <div className="skeleton h-40 w-full rounded-xl" />
          <div className="mt-4 grid grid-cols-2 gap-4 lg:grid-cols-4">
            {Array.from({ length: 4 }).map((_, index) => (
              <div key={index} className="skeleton h-28 rounded-xl" />
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
