import { createContext, useContext, useEffect } from "react";
import type { RecapItem } from "@/lib/onboardingRecap";

/** A form tells the wizard whether it holds typed-but-unsaved input. The wizard's one `guard`
 *  asks "Discard what you've typed?" before Skip step, Back, the close button or the dialog's
 *  dismiss throws it away. A form clears it on a successful save and when it unmounts. */
export const StarterDirtyContext = createContext<(dirty: boolean) => void>(() => {});

/** A form reports what it saved; the wizard's closing recap lists it with an "Open" link. */
export const StarterRecapContext = createContext<(item: RecapItem) => void>(() => {});

/** Report a form's dirtiness to the wizard; clears it when the form unmounts. Returns the setter so
 *  a form can also clear it the moment a save lands. */
export function useReportDirty(dirty: boolean): (dirty: boolean) => void {
  const setDirty = useContext(StarterDirtyContext);
  useEffect(() => { setDirty(dirty); }, [setDirty, dirty]);
  useEffect(() => () => setDirty(false), [setDirty]);
  return setDirty;
}

/** The recap items saved so far this run, read on demand. A step that leaves the page (connecting
 *  a device) hands them to the resume marker so the recap survives the round trip. */
export const StarterSavedContext = createContext<() => RecapItem[]>(() => []);

/** The wizard's "a save has no confirmed answer yet" flag. While set, the wizard asks before
 *  leaving (a lost answer must be retried with the same key, never silently dropped). */
export const StarterWriteContext = createContext<((pending: boolean) => void) | null>(null);

/** Report an unresolved write (a held `useFormWrite` snapshot) to the wizard; clears on unmount. */
export function useReportWritePending(unresolved: boolean): void {
  const setPending = useContext(StarterWriteContext);
  useEffect(() => { setPending?.(unresolved); }, [setPending, unresolved]);
  useEffect(() => () => setPending?.(false), [setPending]);
}
