import { useEffect } from "react";

import { useThemeStore } from "@/store/theme";

/** Applies the persisted theme and keeps "system" in sync with the OS. */
export function ThemeSync() {
  const mode = useThemeStore((state) => state.mode);
  const syncSystem = useThemeStore((state) => state.syncSystem);

  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const handleChange = () => syncSystem();
    media.addEventListener("change", handleChange);
    syncSystem();
    return () => media.removeEventListener("change", handleChange);
  }, [mode, syncSystem]);

  return null;
}
