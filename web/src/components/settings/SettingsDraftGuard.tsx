import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode, type SetStateAction } from "react";
import { useBlocker } from "react-router-dom";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { sessionEpoch } from "@/lib/api";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

// Twins: Android ui/SettingsDraftGuard.kt ↔ iOS UI/SettingsDraftGuard.swift.
// Drafts are memory-only and the provider is keyed by the account/session/family owner.
// The shell and Settings share this guard for voluntary exits; forced session retirement never waits.
// The router honours only one useBlocker, so a page with its own reason to hold a voluntary exit
// registers here too (useLeaveGuard), with its own words.
type LeaveCopy = { title: string; description: string; cancelLabel: string; confirmLabel: string };
type Draft = { dirty: boolean; clear: () => void; copy?: LeaveCopy };
const SETTINGS_COPY: LeaveCopy = {
  title: "Unsaved changes", description: "Leave Settings and discard your changes?",
  cancelLabel: "Keep editing", confirmLabel: "Discard changes",
};
type Guard = { register: (id: string, draft: Draft | null) => void; requestLeave: (action: () => void) => void };
const Context = createContext<Guard | null>(null);
export const useSettingsDraftGuard = () => useContext(Context);

export function SettingsDraftGuard({children}: {children: ReactNode}) {
  const {user} = useAuth();
  const {activeUnit} = useUnit();
  return <DraftProvider key={`${user?.id}:${sessionEpoch()}:${activeUnit?.id}`}>{children}</DraftProvider>;
}

function DraftProvider({children}: {children: ReactNode}) {
  const drafts = useRef(new Map<string, Draft>());
  const [dirty, setDirty] = useState(false);
  const dirtyNow = useRef(false);
  const [pending, setPending] = useState<(() => void) | null>(null);
  const register = useCallback((id: string, draft: Draft | null) => {
    if (draft) drafts.current.set(id, draft); else drafts.current.delete(id);
    dirtyNow.current = [...drafts.current.values()].some(d => d.dirty);
    setDirty(dirtyNow.current);
  }, []);
  const blocker = useBlocker(({currentLocation: a, nextLocation: b}) =>
    dirtyNow.current && (a.pathname !== b.pathname || a.search !== b.search || a.hash !== b.hash));
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  const stay = () => { setPending(null); if (blocker.state === "blocked") blocker.reset(); };
  const discardAndLeave = () => {
    for (const draft of drafts.current.values()) draft.clear();
    // proceed() passes the blocker whatever is still registered, and a page that stays mounted keeps
    // its hold. A pending action navigates by itself, so it needs the guard open.
    const action = pending; setPending(null);
    if (blocker.state === "blocked") { blocker.proceed(); return; }
    dirtyNow.current = false; setDirty(false);
    action?.();
  };
  // Kept after the draft is gone, so the closing dialog doesn't change its words.
  const copy = useRef(SETTINGS_COPY);
  const held = [...drafts.current.values()].find(d => d.dirty);
  if (held) copy.current = held.copy ?? SETTINGS_COPY;
  return <Context.Provider value={{register, requestLeave: action => {
    if (dirtyNow.current) setPending(() => action); else action();
  }}}>
    {children}
    <ConfirmDialog open={pending !== null || blocker.state === "blocked"}
      onOpenChange={open => { if (!open) stay(); }} {...copy.current} onConfirm={discardAndLeave} />
  </Context.Provider>;
}

/** Ask before a voluntary exit (in-app navigation, reload, tab close) while `active`. `copy` must be
 *  a constant. */
export function useLeaveGuard(id: string, active: boolean, copy: LeaveCopy, onLeave: () => void) {
  const hold = useSettingsDraftGuard()?.register;
  const leave = useRef(onLeave); leave.current = onLeave;
  useEffect(() => {
    if (!active) return;
    hold?.(id, {dirty: true, clear: () => leave.current(), copy});
    return () => hold?.(id, null);
  }, [hold, id, active, copy]);
}

/** Shared explicit-form policy: remote events refresh pristine forms, never a dirty draft. */
export function useSettingsDraft<T>(id: string, confirmed: T, accountVersion: unknown) {
  const guard = useSettingsDraftGuard();
  const [value, setValue] = useState(confirmed);
  const [baseline, setBaseline] = useState(confirmed);
  const [changedElsewhere, setChangedElsewhere] = useState(false);
  const [phase, setPhase] = useState<"idle" | "saving" | "saved" | "failed">("idle");
  const saving = useRef(false);
  const revision = useRef(0);
  const current = useRef(confirmed); current.current = confirmed;
  const previous = useRef(accountVersion);
  const dirty = JSON.stringify(value) !== JSON.stringify(baseline);
  const clear = useCallback(() => {
    ++revision.current; saving.current = false;
    setValue(current.current); setBaseline(current.current); setChangedElsewhere(false); setPhase("idle");
  }, []);
  useEffect(() => {
    if (previous.current === accountVersion) return;
    previous.current = accountVersion;
    if (saving.current) return;
    if (dirty) setChangedElsewhere(true);
    else if (JSON.stringify(current.current) !== JSON.stringify(baseline)) clear();
  }, [accountVersion, dirty, clear, baseline]);
  const register = guard?.register;
  useEffect(() => { register?.(id, {dirty, clear}); return () => register?.(id, null); }, [register, id, dirty, clear]);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  async function save(write: (current: () => boolean) => Promise<T>) {
    if (saving.current) return;
    const attempt = ++revision.current;
    const currentAttempt = () => alive.current && attempt === revision.current;
    saving.current = true; setPhase("saving");
    try {
      const receipt = await write(currentAttempt);
      if (!currentAttempt()) return;
      setValue(receipt); setBaseline(receipt); setChangedElsewhere(false); setPhase("saved");
    } catch {
      if (currentAttempt()) setPhase("failed");
    } finally { if (currentAttempt()) saving.current = false; }
  }
  return {value, setValue: (next: SetStateAction<T>) => { setValue(next); setPhase("idle"); }, dirty, changedElsewhere, phase, save};
}
