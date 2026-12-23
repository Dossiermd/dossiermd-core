import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

/**
 * What "Keep private" shows on a new item until the person chooses, from the family's "Private by
 * default" setting. It is read afresh each time the form opens, because a cached answer may predate
 * someone else turning the setting on.
 *
 * Fails closed: until that read settles the item is private and `privacyReady` is false (hold the
 * toggle and Save), and a failed read leaves it private. After that a later answer can only turn
 * privacy on, never off under the person.
 * TWIN: Android / iOS AddSupplementDialog `privacyReady`.
 */
export function useKeepPrivateDefault(familyId: string, open: boolean) {
  const qc = useQueryClient();
  const [settled, setSettled] = useState<{ familyId: string; private: boolean } | null>(null);
  // Watches the shared cache for a later answer; it never sends a read itself.
  const later = useQuery({ queryKey: ["usage", familyId], queryFn: () => api.unitUsage(familyId), enabled: false });
  useEffect(() => {
    if (!open || !familyId) return;
    let current = true;
    // Called directly: a cache read that is cancelled part way resolves with the old cached answer.
    api.unitUsage(familyId).then(
      (usage) => {
        if (!current) return;
        qc.setQueryData(["usage", familyId], usage);
        setSettled({ familyId, private: usage.default_private ?? true });
      },
      () => {
        if (current) setSettled({ familyId, private: true });
      },
    );
    return () => {
      current = false;
      setSettled(null);
    };
  }, [qc, familyId, open]);
  const answer = settled?.familyId === familyId ? settled : null;
  return {
    defaultPrivate: answer === null || answer.private || later.data?.default_private === true,
    privacyReady: answer !== null,
  };
}
