/**
 * 扩展声明式 UI 槽位渲染组件（#25）：支持 status / widget / footer 三类槽位。
 * 当指定区域没有任何槽位数据时直接返回 null，不占用额外 DOM 布局空间。
 */
import type { ExtensionUiSlot, ExtensionUiSlotArea, ExtensionUiSlotTone } from "@/lib/types";

const TONE_CLASSES: Record<ExtensionUiSlotTone, string> = {
  neutral: "border-line bg-[var(--surface-hover)] text-slate-300",
  info: "border-accent/35 bg-accent/10 text-accent-soft",
  success: "border-mint/35 bg-mint/10 text-mint",
  warning: "border-amber/40 bg-amber/10 text-amber",
  danger: "border-rose/40 bg-rose/10 text-rose",
};

const MAX_SLOTS_PER_AREA = 8;

interface ExtensionSlotsProps {
  area: ExtensionUiSlotArea;
  slots: Record<string, ExtensionUiSlot> | undefined;
}

export function ExtensionSlots({ area, slots }: ExtensionSlotsProps) {
  const list = slots
    ? Object.values(slots)
        .filter((s): s is ExtensionUiSlot => Boolean(s) && typeof s === "object" && typeof s.id === "string")
        .slice(0, MAX_SLOTS_PER_AREA)
    : [];
  if (!list.length) return null;

  if (area === "status") {
    return (
      <div
        data-testid="extension-slots-status"
        className="flex flex-wrap items-center gap-1.5 px-3 py-1.5 border-b border-line/70"
      >
        {list.map((slot) => {
          const toneClass = TONE_CLASSES[slot.tone ?? "neutral"] ?? TONE_CLASSES.neutral;
          return (
            <span
              key={slot.id}
              data-slot-id={slot.id}
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-micro font-medium ${toneClass}`}
            >
              {slot.badge ? (
                <span className="font-mono text-micro opacity-80">{slot.badge}</span>
              ) : null}
              {slot.title ? <span className="font-semibold">{slot.title}</span> : null}
              {slot.text ? <span className="opacity-90">{slot.text}</span> : null}
            </span>
          );
        })}
      </div>
    );
  }

  if (area === "footer") {
    return (
      <div
        data-testid="extension-slots-footer"
        className="flex flex-wrap items-center justify-between gap-2 px-3 pb-2 pt-1 text-micro text-slate-400"
      >
        {list.map((slot) => {
          const toneClass = TONE_CLASSES[slot.tone ?? "neutral"] ?? TONE_CLASSES.neutral;
          return (
            <div
              key={slot.id}
              data-slot-id={slot.id}
              className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 ${toneClass}`}
            >
              {slot.badge ? <span className="font-mono text-micro">{slot.badge}</span> : null}
              {slot.title ? <span className="font-medium">{slot.title}</span> : null}
              {slot.text ? <span className="opacity-85">{slot.text}</span> : null}
            </div>
          );
        })}
      </div>
    );
  }

  return (
    <div data-testid="extension-slots-widget" className="space-y-2 px-3 pb-2">
      {list.map((slot) => {
        const toneClass = TONE_CLASSES[slot.tone ?? "neutral"] ?? TONE_CLASSES.neutral;
        const pct =
          typeof slot.progress === "number" && Number.isFinite(slot.progress)
            ? Math.round(Math.max(0, Math.min(1, slot.progress)) * 100)
            : null;
        const safeItems = Array.isArray(slot.items)
          ? slot.items
              .slice(0, 16)
              .filter(
                (item): item is { label: string; value: string } =>
                  Boolean(item) && typeof item === "object" && "label" in item && "value" in item,
              )
          : [];
        return (
          <div
            key={slot.id}
            data-slot-id={slot.id}
            className={`rounded-lg border px-3 py-2 text-meta ${toneClass}`}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 font-medium">
                {slot.title ? <span>{slot.title}</span> : null}
                {slot.badge ? (
                  <span className="rounded bg-black/25 px-1.5 py-0.5 font-mono text-micro">
                    {slot.badge}
                  </span>
                ) : null}
              </div>
              {pct !== null ? <span className="font-mono text-micro">{pct}%</span> : null}
            </div>
            {slot.text ? <p className="mt-1 whitespace-pre-wrap opacity-90">{slot.text}</p> : null}
            {pct !== null ? (
              <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-black/25">
                <div
                  className="h-full rounded-full bg-current transition-[color,background-color,border-color,transform,opacity]"
                  style={{ width: `${pct}%` }}
                />
              </div>
            ) : null}
            {safeItems.length ? (
              <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-micro">
                {safeItems.map((item, idx) => (
                  <div key={`${slot.id}-item-${idx}`} className="flex items-center justify-between gap-2">
                    <dt className="opacity-75">{String(item.label ?? "")}</dt>
                    <dd className="font-mono">{String(item.value ?? "")}</dd>
                  </div>
                ))}
              </dl>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
