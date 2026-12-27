import { useQuery } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { AddEventDialog } from "@/components/AddEventDialog";
import { AddMeasurementDialog } from "@/components/AddMeasurementDialog";
import { AddMemberDialog } from "@/components/AddMemberDialog";
import { AddSleepDialog } from "@/components/AddSleepDialog";
import { LogIntimacyDialog } from "@/components/LogIntimacyDialog";
import { QuickDoseDialog } from "@/components/QuickDoseDialog";
import { UploadDocumentDialog } from "@/components/UploadDocumentDialog";
import { api, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { DialogFocusScope, isFocusTargetAvailable, type DialogFocusOptions, type FocusRef } from "@dossiermd/shared/ui/focus";
import { useRouteFocus } from "@/components/RouteFocus";
import { useUnitRole } from "@/lib/roles";
import type { Member } from "@/lib/types";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

export type QuickAction =
  | "measurement"
  | "dose"
  | "person"
  | "document"
  | "medication"
  | "event"
  | "sleep"
  | "cycle"
  | "intimacy";

/** Actions about one person, which cannot start until the family's people have loaded. */
const NEEDS_PERSON: QuickAction[] = ["measurement", "dose", "medication", "sleep", "cycle", "intimacy"];

/** The person a page picks for the header from its own address (`useMemberRoute`: the path wins over
 *  `?member=`). A relative opened from Family history, and the pages where `?member=` is only a
 *  filter, leave the header's person alone. */
function personInAddress(pathname: string, search: string, people: Member[]): Member | undefined {
  const params = new URLSearchParams(search);
  if (params.has("historySubject")) return undefined;
  const inPath = people.find((m) => pathname.split("/").includes(m.id));
  if (inPath || /^\/(calendar|reminders|reports|assistant)(\/|$)/.test(pathname)) return inPath;
  return people.find((m) => m.id === params.get("member"));
}

const QuickActionsContext = createContext<((action: QuickAction, returnFocusRef?: FocusRef) => boolean) | null>(null);
const QuickActionHandoffContext = createContext<((path: string, target: FocusRef) => void) | undefined>(undefined);
const QuickActionRouteContext = createContext<(DialogFocusOptions & { onReturnFocus: () => void }) | null>(null);

/** Page-owned dose dialogs hand their launch to the persistent shell before navigation. */
export function useQuickActionHandoff() { return useContext(QuickActionHandoffContext); }

/** Only the intended routed editor may inherit or retire a retained launcher. */
export function QuickActionRouteScope({ children }: { children: ReactNode }) {
  const options = useContext(QuickActionRouteContext);
  return options ? <DialogFocusScope {...options}>{children}</DialogFocusScope> : children;
}

/**
 * Open one of the canonical create dialogs from anywhere in the app chrome — the header
 * "+" quick-add menu and the ⌘K command palette both call this. The dialogs are mounted
 * once here (controlled + trigger-less), so a feature has exactly ONE logging modal,
 * never duplicated per surface. Member-scoped flows default to the header's active person
 * (sleep: the active person when they are held in this unit); intimacy stays the caller's own. "Add a medication" is not a dialog here: it goes to that
 * person's Medications page, which opens its own add dialog (`?do=add-supplement`); a cycle
 * day goes to that person's Cycle page, which opens its day logger (`?do=log-day`).
 */
export function useQuickActions(): (action: QuickAction, returnFocusRef?: FocusRef) => boolean {
  const ctx = useContext(QuickActionsContext);
  if (!ctx) throw new Error("useQuickActions must be used within QuickActionsProvider");
  return ctx;
}

export function QuickActionsProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const flag = useFeatureFlags();
  const { activeMemberId, adoptMember } = useActiveMember();
  const navigate = useNavigate();
  const { pathname, search, key: locationKey } = useLocation();
  const { fallbackRef, deferHeadingFocus, requestHeadingFocus, discardHeadingFocus } = useRouteFocus();
  const launch = useRef<FocusRef | undefined>(undefined);
  const release = useRef<((discard?: boolean) => void) | null>(null);
  const destination = useRef<string | null>(null);
  const returnFocusRef = useMemo<FocusRef>(() => ({ get current() {
    if (!launch.current) return null;
    const target = launch.current.current;
    // A routed editor's own Trigger was never used to start this flow.
    return isFocusTargetAvailable(target) ? target : fallbackRef.current;
  } }), [fallbackRef]);
  // A choice made before the family's people have loaded: opened by the effect below once they have.
  const waiting = useRef<{ action: QuickAction; target?: FocusRef } | null>(null);
  const clearLaunch = useCallback((discard = false) => {
    launch.current = undefined;
    destination.current = null;
    release.current?.(discard);
    release.current = null;
  }, []);
  const finish = useCallback(() => { clearLaunch(true); discardHeadingFocus(); }, [clearLaunch, discardHeadingFocus]);
  const routeFocus = useMemo(() => ({ returnFocusRef, fallbackFocusRef: fallbackRef, onReturnFocus: finish }),
    [returnFocusRef, fallbackRef, finish]);
  const handoff = useCallback((path?: string, target?: FocusRef) => {
    // Twin: Android FocusHandoffHost retains routed launches until ConsumeQuickAdd resumes;
    // disposing the source must not retire the launcher before a delayed editor can claim it.
    if (target) launch.current = target;
    destination.current = path ?? null;
    release.current ??= deferHeadingFocus();
  }, [deferHeadingFocus]);
  const [active, setActive] = useState<QuickAction | null>(null);
  useEffect(() => {
    if (!destination.current) return;
    // Leaving cancels the launch; arriving without an editor releases only the hold.
    // A failed/pending read must announce the page, but a later editor still owns return.
    if (destination.current !== pathname) { clearLaunch(); return; }
    if (!release.current) return;
    const frame = requestAnimationFrame(() => {
      // The launch may have ended since this frame was scheduled (the editor opened, restored the
      // launcher's focus and closed before the browser ran it): the heading must not take that back.
      if (!release.current) return;
      if (document.querySelector('[role="dialog"][data-state="open"]')) return;
      // A launch can target the current pathname, which has no navigation request yet.
      requestHeadingFocus();
      release.current?.();
      release.current = null;
    });
    return () => cancelAnimationFrame(frame);
  }, [pathname, locationKey, clearLaunch, requestHeadingFocus]);
  useEffect(() => {
    const clear = () => { waiting.current = null; clearLaunch(); setActive(null); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => { window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear); waiting.current = null; clearLaunch(); };
  }, [user?.id, activeUnit?.id, canEdit, clearLaunch]);
  const members = useQuery({
    queryKey: ["members", activeUnit?.id],
    queryFn: () => api.listMembers(activeUnit!.id),
    enabled: !!activeUnit,
    staleTime: 5 * 60_000,
  });
  const list = members.data ?? [];
  // The caller's own person (matched by user_id — NOT the stored `is_self` root, which is
  // the family owner on a shared family) is the default subject for member-scoped logs.
  const self =
    list.find((m) => m.user_id === user?.id) ?? list.find((m) => m.is_self) ?? list[0];
  // Readings and doses are for whoever the header shows — the person the page on screen is
  // about — so a reading logged while looking at Sam lands on Sam's chart, not on yours.
  const subject = list.find((m) => m.id === activeMemberId) ?? self;
  // Sleep is logged against a person held in THIS unit — never a linked unit's member.
  const local = list.filter((m) => !m.linked_unit_name);
  const sleepPerson =
    local.find((m) => m.id === activeMemberId) ?? local.find((m) => m.id === self?.id) ?? local[0];

  const subjectId = subject?.id;
  const { data: people, isError: peopleFailed, refetch: readPeople } = members;
  // A cycle day follows the sleep rule (a person held in this unit) and, unlike intimacy, the
  // header's person: it is how another adult's day, intimacy included, gets logged.
  const cyclePersonId = sleepPerson?.id;
  const openAction = useCallback(
    (action: QuickAction, target?: FocusRef) => {
      waiting.current = null;
      if (activeUnit && !people && NEEDS_PERSON.includes(action)) {
        // Not a handoff yet: the menu gives focus back to its launcher, which the dialog then returns to.
        waiting.current = { action, target };
        if (peopleFailed) void readPeople();
        return false;
      }
      // Unavailable destinations cannot own a handoff: there would be no dialog to finish it.
      if (!activeUnit ||
        (["measurement", "dose", "intimacy", "medication"].includes(action) && !subjectId) ||
        (action === "cycle" && (!cyclePersonId || !flag("cycle"))) ||
        (action === "sleep" && (!sleepPerson || !flag("sleep")))) return false;
      launch.current = target;
      if (action === "medication") {
        const path = `/medications/${subjectId}`;
        handoff(path);
        navigate(`${path}?do=add-supplement`);
        return true;
      }
      if (action === "cycle") {
        const path = `/cycle/${cyclePersonId}`;
        handoff(path);
        navigate(`${path}?do=log-day`);
        return true;
      }
      handoff();
      setActive(action);
      return true;
    },
    [activeUnit, navigate, subjectId, cyclePersonId, sleepPerson, flag, handoff, people, peopleFailed, readPeople],
  );
  useEffect(() => {
    const choice = waiting.current;
    if (!choice || (!people && !peopleFailed)) return;
    // The page may still be loading, so it has not yet picked the person its address names.
    const named = people && personInAddress(pathname, search, people);
    if (named && named.id !== activeMemberId) { adoptMember(named.id); return; }
    waiting.current = null;
    if (!people) toast.error("Couldn't load your people. Check your connection and try again.");
    // Never over something opened since: it may hold unsaved words.
    else if (!document.querySelector('[data-state="open"]:is([role="dialog"], [role="alertdialog"], [role="menu"])'))
      openAction(choice.action, choice.target);
  }, [people, peopleFailed, openAction, pathname, search, activeMemberId, adoptMember]);
  // Typing or going to another page means the person has moved on: the choice is dropped.
  useEffect(() => {
    const drop = () => { waiting.current = null; };
    window.addEventListener("input", drop, true);
    return () => { window.removeEventListener("input", drop, true); drop(); };
  }, [pathname]);

  // Every quick action is a create flow, so a read-only viewer gets a no-op opener and
  // no mounted dialogs — the header QuickAdd and ⌘K action rows go quiet with it.
  return (
    <QuickActionsContext.Provider value={canEdit ? openAction : () => false}>
      <QuickActionHandoffContext.Provider value={canEdit ? handoff : undefined}>
      <QuickActionRouteContext.Provider value={routeFocus}>
      <DialogFocusScope fallbackFocusRef={fallbackRef}>{children}</DialogFocusScope>
      </QuickActionRouteContext.Provider>
      <DialogFocusScope returnFocusRef={returnFocusRef} fallbackFocusRef={fallbackRef} onReturnFocus={finish}>
      {activeUnit && canEdit && (
        <>
          {sleepPerson && flag("sleep") && (
            <AddSleepDialog
              key={`${activeUnit.id}:${sleepPerson.id}`}
              familyId={activeUnit.id}
              memberId={sleepPerson.id}
              memberName={sleepPerson.display_name}
              open={active === "sleep"}
              onOpenChange={(o) => setActive(o ? "sleep" : null)}
            />
          )}
          {self && subject && (
            <>
              {/* Android MeasurementsScreen retargets a routed reading intent to PersonReadingScreen;
                  this shell-owned dialog stays on the same route. */}
              <AddMeasurementDialog
                familyId={activeUnit.id}
                member={subject}
                members={list}
                hideTrigger
                open={active === "measurement"}
                onOpenChange={(o) => setActive(o ? "measurement" : null)}
              />
              <QuickDoseDialog
                familyId={activeUnit.id}
                members={list}
                defaultMemberId={subject.id}
                onHandoff={handoff}
                open={active === "dose"}
                onOpenChange={(o) => setActive(o ? "dose" : null)}
              />
              <LogIntimacyDialog
                familyId={activeUnit.id}
                member={self}
                open={active === "intimacy"}
                onOpenChange={(o) => setActive(o ? "intimacy" : null)}
              />
            </>
          )}
          <AddMemberDialog
            familyId={activeUnit.id}
            members={list}
            hideTrigger
            open={active === "person"}
            onOpenChange={(o) => setActive(o ? "person" : null)}
          />
          <UploadDocumentDialog
            familyId={activeUnit.id}
            members={list}
            open={active === "document"}
            onOpenChange={(o) => setActive(o ? "document" : null)}
          />
          <AddEventDialog
            familyId={activeUnit.id}
            members={list}
            hideTrigger
            open={active === "event"}
            onOpenChange={(o) => setActive(o ? "event" : null)}
          />
        </>
      )}
      </DialogFocusScope>
      </QuickActionHandoffContext.Provider>
    </QuickActionsContext.Provider>
  );
}
