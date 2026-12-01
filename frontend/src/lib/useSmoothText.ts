import { useEffect, useRef, useState } from "react";

function clampAtCodePointBoundary(text: string, index: number): number {
  if (index <= 0 || index >= text.length) return index;
  const prevCode = text.charCodeAt(index - 1);
  if (prevCode >= 0xd800 && prevCode <= 0xdbff) {
    return Math.min(text.length, index + 1);
  }
  return index;
}

function nextRevealLength(currentLen: number, targetLen: number): number {
  const pending = targetLen - currentLen;
  if (pending <= 0) return targetLen;
  const step =
    pending > 180
      ? Math.ceil(pending / 4)
      : pending > 60
        ? Math.ceil(pending / 7)
        : pending > 16
          ? Math.ceil(pending / 10)
          : Math.max(1, Math.ceil(pending / 4));
  return Math.min(targetLen, currentLen + step);
}

/**
 * 60fps 自适应平滑吐字 Hook：
 * 将大模型分块突发下发的增量文本按帧平滑追赶输出，消除“停一下蹦一大段”的顿挫感；
 * 当 `active` 关闭（流结束）时立即全量呈现，不产生拖尾延迟。
 */
export function useSmoothText(target: string, active: boolean): string {
  const [shown, setShown] = useState(() => target);
  const shownRef = useRef(shown);
  const targetRef = useRef(target);
  const rafRef = useRef<number | null>(null);

  targetRef.current = target;

  useEffect(() => {
    const cancelLoop = () => {
      if (rafRef.current !== null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };

    const canAnimate =
      active &&
      typeof window !== "undefined" &&
      typeof window.requestAnimationFrame === "function";

    if (!canAnimate) {
      cancelLoop();
      if (shownRef.current !== target) {
        shownRef.current = target;
        setShown(target);
      }
      return;
    }

    // 目标文本被重置、缩短或不再以当前展示内容为前缀时立即对齐
    if (!target.startsWith(shownRef.current)) {
      cancelLoop();
      shownRef.current = target;
      setShown(target);
      return;
    }

    if (shownRef.current.length >= target.length) {
      return;
    }

    if (rafRef.current !== null) {
      return;
    }

    const tick = () => {
      const latestTarget = targetRef.current;
      const cur = shownRef.current;
      if (!latestTarget.startsWith(cur) || cur.length >= latestTarget.length) {
        rafRef.current = null;
        if (cur !== latestTarget) {
          shownRef.current = latestTarget;
          setShown(latestTarget);
        }
        return;
      }
      const rawNext = nextRevealLength(cur.length, latestTarget.length);
      const nextLen = clampAtCodePointBoundary(latestTarget, rawNext);
      const nextSlice = latestTarget.slice(0, nextLen);
      shownRef.current = nextSlice;
      setShown(nextSlice);

      if (nextLen < latestTarget.length) {
        rafRef.current = window.requestAnimationFrame(tick);
      } else {
        rafRef.current = null;
      }
    };

    rafRef.current = window.requestAnimationFrame(tick);
  }, [target, active]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  return active ? shown : target;
}
