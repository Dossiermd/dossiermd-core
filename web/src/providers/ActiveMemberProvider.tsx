import { useQuery } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { api, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import type { Member } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

interface ActiveMemberContextValue {
  members: Member[];
  /** The logged-in account's own person (by user_id, falling back to the family root). */
  selfId: string;
  /** The globally-selected person — drives every member-scoped page. */
  activeMemberId: string;
  /** Select a person globally (the header switcher). Persists the choice AND moves the
   *  current member-scoped page to that person (via its registered navigator). */
  selectMember: (id: string) => void;
  /** Adopt a value into the global selection WITHOUT navigating — a page syncing its own
   *  deep-linked `:memberId` back up so the header reflects it. */
  adoptMember: (id: string) => void;
  /** A member-scoped page registers how to reflect a selection in its own URL, so the
   *  header switcher can move whichever page is currently open. */
  setPageNavigator: (fn: ((id: string) => void) | null) => void;
}

const ActiveMemberContext = createContext<ActiveMemberContextValue | null>(null);

const keyFor = (familyId: string) => `mm-active-member:${familyId}`;

/**
 * The one global "active person" — picked once in the header and read by every
 * member-scoped page (via `useMemberRoute`), instead of each page carrying its own picker.
 * Persisted per-family, defaults to the logged-in user's own person. The URL `:memberId`
 * deep link still works (and is adopted into this selection on load), so links stay
 * shareable; the header just becomes the single place to switch.
 */
export function ActiveMemberProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;

  const membersQuery = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
    staleTime: 5 * 60_000,
  });
  const members = useMemo(() => membersQuery.data ?? [], [membersQuery.data]);

  const selfId = useMemo(
    () =>
      members.find((m) => m.user_id === user?.id)?.id ??
      members.find((m) => m.is_self)?.id ??
      members[0]?.id ??
      "",
    [members, user?.id],
  );

  const [chosen, setChosen] = useState("");
  // Load the persisted selection when the active family changes.
  useEffect(() => {
    if (!familyId) {
      setChosen("");
      return;
    }
    try {
      setChosen(localStorage.getItem(keyFor(familyId)) ?? "");
    } catch {
      setChosen("");
    }
  }, [familyId]);

  // A session boundary removes the stored choices (LOCAL_PHI_PREFIXES); forget this one too.
  useEffect(() => {
    const clear = () => setChosen("");
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);

  // The resolved active person: the explicit choice if it's still a real member, else self.
  const activeMemberId = useMemo(() => {
    if (chosen && members.some((m) => m.id === chosen)) return chosen;
    return selfId;
  }, [chosen, members, selfId]);

  const persist = useCallback(
    (id: string) => {
      try {
        if (familyId) localStorage.setItem(keyFor(familyId), id);
      } catch {
        /* ignore */
      }
    },
    [familyId],
  );

  const pageNavigator = useRef<((id: string) => void) | null>(null);

  const adoptMember = useCallback(
    (id: string) => {
      setChosen(id);
      persist(id);
    },
    [persist],
  );

  const selectMember = useCallback(
    (id: string) => {
      setChosen(id);
      persist(id);
      pageNavigator.current?.(id);
    },
    [persist],
  );

  const setPageNavigator = useCallback((fn: ((id: string) => void) | null) => {
    pageNavigator.current = fn;
  }, []);

  const value = useMemo(
    () => ({ members, selfId, activeMemberId, selectMember, adoptMember, setPageNavigator }),
    [members, selfId, activeMemberId, selectMember, adoptMember, setPageNavigator],
  );

  return <ActiveMemberContext.Provider value={value}>{children}</ActiveMemberContext.Provider>;
}

export function useActiveMember(): ActiveMemberContextValue {
  const ctx = useContext(ActiveMemberContext);
  if (!ctx) throw new Error("useActiveMember must be used within ActiveMemberProvider");
  return ctx;
}
