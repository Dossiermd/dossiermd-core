import { useState, useSyncExternalStore, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import {
  VAULT_LOCKED_EVENT,
  isAwaitingFamilyKey,
  notePendingFamilyKeys,
  subscribeFamilyKeys,
} from "@/lib/vaultCustody";

export const FAMILY_KEY_WAITING_TITLE = "Waiting for a family owner to share access";
export const FAMILY_KEY_WAITING_BODY =
  "You're signed in, and your account is set up. The records for this family open once an owner or admin shares access with you. They can do that from Users, under Logins and invitations.";
export const FAMILY_KEY_WAITING_STILL = "Access hasn't been shared yet.";
export const FAMILY_KEY_WAITING_UNREAD = "We couldn't check right now. Try again.";

// Account pages work without the family's records.
const OPEN_PATHS = ["/security", "/settings", "/help"];

/**
 * A login that belongs to a family but does not hold its key yet (a new member, a key rotated
 * without them, a reset that could not recover it) is WAITING, not broken: `GET /auth/vault-keys`
 * lists the family under `pending_family_keys`. No password opens it, so the pages that would
 * only show load errors are replaced by this notice until an owner shares access.
 */
export function FamilyKeyGate({ familyId, children }: { familyId: string | undefined; children: ReactNode }) {
  const { pathname } = useLocation();
  const waiting = useSyncExternalStore(subscribeFamilyKeys, () => isAwaitingFamilyKey(familyId));
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  if (!waiting || OPEN_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`))) return <>{children}</>;

  const check = async () => {
    setBusy(true);
    setNote(null);
    try {
      notePendingFamilyKeys(await api.vaultKeys());
      if (isAwaitingFamilyKey(familyId)) setNote(FAMILY_KEY_WAITING_STILL);
      // Shared: the key is sealed to this login now. Opening it needs the password once.
      else window.dispatchEvent(new CustomEvent(VAULT_LOCKED_EVENT, { detail: { code: "vault_locked", family_id: familyId } }));
    } catch {
      setNote(FAMILY_KEY_WAITING_UNREAD);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="family-key-waiting" className="mx-auto max-w-xl space-y-4 rounded-xl border bg-card p-6">
      <h1 id="family-key-waiting" className="text-lg font-semibold">{FAMILY_KEY_WAITING_TITLE}</h1>
      <p className="text-sm text-muted-foreground">{FAMILY_KEY_WAITING_BODY}</p>
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" variant="outline" disabled={busy} onClick={() => void check()}>
          {busy && <Spinner decorative className="size-4" />}
          Check again
        </Button>
        <p role="status" className="text-sm text-muted-foreground">{note}</p>
      </div>
    </section>
  );
}
