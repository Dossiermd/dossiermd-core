/**
 * Who the viewer is currently showing.
 *
 * An archive holds a whole family, but almost every section is about ONE person, so the
 * scope is picked once (in the shell) and read everywhere — the offline counterpart of
 * web's member pickers. "Everyone" is an explicit choice (`memberId === null`), not the
 * absence of one, so a household view can never be mistaken for "nothing selected".
 *
 * The default is the archive's own `is_self` person — whoever exported it — falling back
 * to the first person listed. The choice is remembered best-effort (see
 * `~/compat/safeStorage`): under `file://` storage may be unavailable, and losing a
 * dropdown selection is not worth an error.
 */
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { safeStorage } from "~/compat/safeStorage";
import type { MemberRow } from "./datasets";
import { useDataset } from "./hooks";
import type { DatasetStatus } from "./store";

const STORAGE_KEY = "dmd.viewer.member";
/** Stored marker for the explicit "everyone" choice (vs. no choice made yet). */
const EVERYONE = "__everyone__";

export interface MemberScope {
  /** Everyone in the archive, in export order. */
  members: MemberRow[];
  /** The selected person, or null for "everyone". */
  memberId: string | null;
  /** The selected person's row, when one is selected. */
  member: MemberRow | null;
  setMemberId: (id: string | null) => void;
  /** The members dataset's own status: no people means "none" only once it has been read. */
  status: DatasetStatus;
  /** How many times someone CHOSE a person (`setMemberId`) — the default applied at start is
   *  not a choice. A page that addressed one person can tell a later pick from its own load. */
  choices: number;
}

const ScopeContext = createContext<MemberScope | null>(null);

export function MemberScopeProvider({ children }: { children: ReactNode }) {
  const { rows: members, status } = useDataset("members");
  // undefined = nothing chosen yet (so the default can still apply once people arrive).
  const [choice, setChoice] = useState<string | null | undefined>(undefined);
  const [choices, setChoices] = useState(0);

  useEffect(() => {
    if (choice !== undefined || members.length === 0) return;
    const stored = safeStorage.get(STORAGE_KEY);
    if (stored === EVERYONE) {
      setChoice(null);
      return;
    }
    if (stored && members.some((m) => m.id === stored)) {
      setChoice(stored);
      return;
    }
    setChoice(members.find((m) => m.is_self)?.id ?? members[0].id);
  }, [choice, members]);

  const value = useMemo<MemberScope>(() => {
    const memberId = choice ?? null;
    return {
      members,
      memberId,
      member: members.find((m) => m.id === memberId) ?? null,
      status,
      choices,
      setMemberId: (id) => {
        setChoice(id);
        setChoices((n) => n + 1);
        safeStorage.set(STORAGE_KEY, id ?? EVERYONE);
      },
    };
  }, [choice, choices, members, status]);

  return <ScopeContext.Provider value={value}>{children}</ScopeContext.Provider>;
}

export function useMemberScope(): MemberScope {
  const scope = useContext(ScopeContext);
  if (!scope) {
    throw new Error("useMemberScope must be used inside <MemberScopeProvider>");
  }
  return scope;
}
