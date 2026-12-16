/**
 * "Show me everything anyway."
 *
 * The export-time toggle snapshot hides sections the owner had hidden — but an archive is
 * the copy of record, so hiding must never mean unreachable. One switch, held for the whole
 * app (the nav offers it, sections read it), turns every feature key back on without
 * touching the archive. Deliberately NOT persisted: reveal is a deliberate act, and the
 * next time you open the archive it should look like the app you exported it from.
 */
import { createContext, useContext, useMemo, useState, type ReactNode } from "react";

export interface Reveal {
  reveal: boolean;
  setReveal: (value: boolean) => void;
}

const RevealContext = createContext<Reveal>({ reveal: false, setReveal: () => {} });

export function RevealProvider({ children }: { children: ReactNode }) {
  const [reveal, setReveal] = useState(false);
  const value = useMemo(() => ({ reveal, setReveal }), [reveal]);
  return <RevealContext.Provider value={value}>{children}</RevealContext.Provider>;
}

export function useReveal(): Reveal {
  return useContext(RevealContext);
}
