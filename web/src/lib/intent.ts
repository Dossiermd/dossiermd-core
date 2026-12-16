import { useEffect, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { useUnitRole } from "@/lib/roles";

/**
 * Consume a one-shot `?do=<name>` deep-link intent: when it appears, clear it from the URL
 * and run `handler`. This is how the help center's "hand-holding" action buttons (e.g. "Add
 * your first person") trigger an in-app flow after navigating — the article links to
 * `/people?do=add-person`, and PeoplePage opens the add dialog.
 * Intents open write dialogs, so a read-only viewer's link just clears without running.
 *
 * Keyed on the param, not on mount: quick add's "Add a medication" navigates to
 * `/medications/<person>?do=add-supplement`, and when that page is ALREADY open nothing
 * remounts — a mount-only effect never saw the intent, so the menu item did nothing.
 */
export function useDoIntent(name: string, handler: () => void): void {
  const [params, setParams] = useSearchParams();
  const { canEdit } = useUnitRole();
  const intent = params.get("do");
  // One run per APPEARANCE of the param: StrictMode's double effect, and the render between
  // running it and the URL clearing, must not open the dialog twice. Re-armed once it's gone.
  const handled = useRef(false);
  useEffect(() => {
    if (intent !== name) {
      handled.current = false;
      return;
    }
    if (handled.current) return;
    handled.current = true;
    const next = new URLSearchParams(params);
    next.delete("do");
    setParams(next, { replace: true });
    if (canEdit) handler();
    // Runs when the intent appears — not whenever the page re-renders a new `handler`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intent, name]);
}
