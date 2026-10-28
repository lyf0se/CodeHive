import { Monitor, Moon, Sun } from "lucide-react";

import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { useThemeStore, type ThemeMode } from "@/store/theme";

const META: Record<ThemeMode, { icon: typeof Sun; labelKey: string }> = {
  system: { icon: Monitor, labelKey: "theme.system" },
  light: { icon: Sun, labelKey: "theme.light" },
  dark: { icon: Moon, labelKey: "theme.dark" },
};

export function ThemeToggle({ className }: { className?: string }) {
  const mode = useThemeStore((state) => state.mode);
  const cycle = useThemeStore((state) => state.cycle);
  const { t } = useI18n();
  const Icon = META[mode].icon;
  const label = t(META[mode].labelKey);
  const title = t("topbar.theme", { name: label });

  return (
    <button
      type="button"
      onClick={cycle}
      title={title}
      aria-label={title}
      className={cn(
        "flex h-8 w-8 items-center justify-center rounded-lg border border-line bg-white/[0.02] text-slate-400 transition hover:border-line-strong hover:text-slate-100",
        className,
      )}
    >
      <Icon className="h-3.5 w-3.5" />
    </button>
  );
}
