import { useEffect } from "react";

import { applyPresentation, usePresentationStore } from "@/store/presentation";

/** Keeps the persisted presentation flag in sync with <html data-presentation>. */
export function PresentationSync() {
  const enabled = usePresentationStore((state) => state.enabled);

  useEffect(() => {
    applyPresentation(enabled);
  }, [enabled]);

  return null;
}
