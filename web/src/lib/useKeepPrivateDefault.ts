import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

/**
 * What "Keep private" shows on a new item until the person chooses, from the family's "Private by
 * default" setting. It is read afresh each time the form opens, because a cached answer may predate
 * someone else turning the setting on.
 *
 * Fails closed: until that read settles the item is private and `privacyReady` is false (hold the
 * toggle and Save), and a failed read leaves it private. A shared read that answers "private" while
 * the form is open turns it on too, and it then stays on until the form closes.
 * TWIN: Android / iOS AddSupplementDialog `privacyReady`.
 */
export function useKeepPrivateDefault(familyId: string, open: boolean) {
  const [form, setForm] = useState<{ familyId: string; openedAt: number; answer: boolean | null } | null>(null);
  // Watches the shared cache; it never sends a read itself.
  const shared = useQuery({ queryKey: ["usage", familyId], queryFn: () => api.unitUsage(familyId), enabled: false });
  useEffect(() => {
    if (!open || !familyId) return;
    let current = true;
    const openedAt = Date.now();
    setForm({ familyId, openedAt, answer: null });
    // A private answer seen meanwhile wins over this one, which may have been overtaken.
    const settle = (value: boolean) => {
      if (current) setForm((f) => ({ familyId, openedAt, answer: f?.answer || value }));
    };
    // Called directly: a shared read that is cancelled part way resolves with the old cached answer.
    api.unitUsage(familyId).then((usage) => settle(usage.default_private ?? true), () => settle(true));
    return () => {
      current = false;
      setForm(null);
    };
  }, [familyId, open]);
  const mine = form?.familyId === familyId ? form : null;
  const turnedOn = mine !== null && shared.data?.default_private === true && shared.dataUpdatedAt >= mine.openedAt;
  useEffect(() => {
    if (turnedOn) setForm((f) => f && { ...f, answer: true });
  }, [turnedOn]);
  const answer = turnedOn || (mine?.answer ?? null);
  return { defaultPrivate: answer ?? true, privacyReady: answer !== null };
}
