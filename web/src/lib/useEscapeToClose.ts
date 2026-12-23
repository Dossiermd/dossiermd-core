import { type RefObject, useEffect, useRef } from "react";

/**
 * While `open`, Escape pressed inside `within` calls `close` and goes no further, so suggestions
 * showing in a dialog close before the dialog does. It listens on the window's capture phase
 * because Radix dialogs listen on the document's: a field's own key handler runs after them.
 */
export function useEscapeToClose(open: boolean, within: RefObject<HTMLElement | null>, close: () => void) {
  const latest = useRef(close);
  latest.current = close;
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || !within.current?.contains(event.target as Node)) return;
      event.stopImmediatePropagation();
      latest.current();
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [open, within]);
}
