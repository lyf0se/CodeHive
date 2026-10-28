import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";

export function LocaleToggle({ className }: { className?: string }) {
  const { locale, setLocale, t } = useI18n();
  const next = locale === "zh" ? "en" : "zh";
  const title = t("topbar.language", { name: t(next === "zh" ? "locale.zh" : "locale.en") });

  return (
    <button
      type="button"
      onClick={() => setLocale(next)}
      title={title}
      aria-label={title}
      className={cn(
        "flex h-8 items-center justify-center rounded-lg border border-line bg-white/[0.02] px-2 font-mono text-[10px] uppercase tracking-[0.08em] text-slate-400 transition hover:border-line-strong hover:text-slate-100",
        className,
      )}
    >
      {locale === "zh" ? "中" : "EN"}
    </button>
  );
}
