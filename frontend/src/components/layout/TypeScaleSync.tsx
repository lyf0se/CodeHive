import { useEffect } from "react";

import { applyTypeScale, useTypeScaleStore } from "@/store/typeScale";

/** Keeps the persisted type scale in sync with <html data-type-scale>. */
export function TypeScaleSync() {
  const scale = useTypeScaleStore((state) => state.scale);

  useEffect(() => {
    applyTypeScale(scale);
  }, [scale]);

  return null;
}
