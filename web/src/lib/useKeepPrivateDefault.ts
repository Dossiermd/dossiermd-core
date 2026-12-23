import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

/**
 * What "Keep private" shows on a new item until the person chooses, from the family's "Private by
 * default" setting. It is read afresh each time the form opens, because a cached answer may predate
 * someone else turning the setting on.
 *
 * Fails closed: until that read settles the item is private and `privacyReady` is false (hold the
 * toggle and Save), and a failed read leaves it private. Once settled the answer stays for this
 * opening, so nothing changes under the person.
 * TWIN: Android / iOS AddSupplementDialog `privacyReady`.
 */
export function useKeepPrivateDefault(familyId: string, open: boolean) {
  const qc = useQueryClient();
  const [settled, setSettled] = useState<{ familyId: string; private: boolean } | null>(null);
  useEffect(() => {
    if (!open || !familyId) return;
    let current = true;
    const settle = (value: boolean) => {
      if (current) setSettled({ familyId, private: value });
    };
    qc.fetchQuery({ queryKey: ["usage", familyId], queryFn: () => api.unitUsage(familyId), staleTime: 0 }).then(
      (usage) => settle(usage.default_private ?? true),
      () => settle(true),
    );
    return () => {
      current = false;
      setSettled(null);
    };
  }, [qc, familyId, open]);
  const answer = settled?.familyId === familyId ? settled : null;
  return { defaultPrivate: answer?.private ?? true, privacyReady: answer !== null };
}
