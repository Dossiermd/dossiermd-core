import { useCallback, useEffect, useRef } from "react";

/** A signal that aborts when the person leaves the page, for a sign-in step that is still waiting.
 *  Made in the effect: React's development double mount would leave one made at render aborted. */
export function useLeaveSignal(onLeave?: () => void): () => AbortSignal | undefined {
  const controller = useRef<AbortController | null>(null);
  const left = useRef(onLeave);
  left.current = onLeave;
  useEffect(() => {
    const own = new AbortController();
    controller.current = own;
    return () => { own.abort(); left.current?.(); };
  }, []);
  return useCallback(() => controller.current?.signal, []);
}
