import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import {
  VAULT_LOCKED_EVENT,
  familyKeyState,
  isAwaitingFamilyKey,
  notePendingFamilyKeys,
  recheckUnreadableFamily,
  subscribeFamilyKeys,
} from "@/lib/vaultCustody";

export const FAMILY_KEY_WAITING_TITLE = "Waiting for a family owner to share access";
export const FAMILY_KEY_WAITING_BODY =
  "You're signed in, and your account is set up. The records for this family open once an owner or admin shares access with you. They can do that in DossierMD on the web, from Users, under Logins and invitations.";
export const FAMILY_KEY_WAITING_STILL = "Access hasn't been shared yet.";
export const FAMILY_KEY_WAITING_UNREAD = "We couldn't check right now. Try again.";
export const FAMILY_KEY_CHECK_AGAIN = "Check again";
export const FAMILY_KEY_UNREADABLE_TITLE = "This family's records can't be opened on this device";
export const FAMILY_KEY_UNREADABLE_BODY =
  "The key that was saved for you didn't open. Your other families aren't affected. Try again with your password. If that doesn't help, ask an owner of this family to change its keys. If you're the only owner, reset your password with your recovery phrase.";
export const FAMILY_KEY_TRY_AGAIN = "Try again";

// Account, help and support pages work without the family's records.
const OPEN_PATHS = ["/security", "/settings", "/audit", "/help", "/support"];

/**
 * A login that belongs to a family but does not hold its key yet (a new member, a key rotated
 * without them, a reset that could not recover it) is WAITING, not broken: `GET /auth/vault-keys`
 * lists the family under `pending_family_keys`. No password opens it, so the pages that would
 * only show load errors are replaced by this notice until an owner shares access.
 *
 * A key that WAS shared but does not open here (`unlockFromVaultKeys`) gets the same page with its
 * own words; trying again asks for the password once more. Copy:
 * tests/fixtures/family_key_gate_v1.json. Twins: Android `ui/FamilyKeyGate.kt` ↔ iOS `UI/FamilyKeyGate.swift`.
 */
export function FamilyKeyGate({ familyId, children }: { familyId: string | undefined; children: ReactNode }) {
  const { pathname } = useLocation();
  const state = useSyncExternalStore(subscribeFamilyKeys, () => familyKeyState(familyId));
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  useEffect(() => {
    if (state !== "unreadable" || !familyId) return;
    const recheck = () => void recheckUnreadableFamily(familyId);
    recheck();
    window.addEventListener("focus", recheck);
    return () => window.removeEventListener("focus", recheck);
  }, [state, familyId]);
  if (!state || OPEN_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`))) return <>{children}</>;

  const unreadable = state === "unreadable";
  const askForPassword = () => window.dispatchEvent(
    new CustomEvent(VAULT_LOCKED_EVENT, { detail: { code: "vault_locked", family_id: familyId, asked: true } }));
  const check = async () => {
    setBusy(true);
    setNote(null);
    try {
      notePendingFamilyKeys(await api.vaultKeys());
      if (isAwaitingFamilyKey(familyId)) setNote(FAMILY_KEY_WAITING_STILL);
      // Shared: the key is sealed to this login now. Opening it needs the password once.
      else askForPassword();
    } catch {
      setNote(FAMILY_KEY_WAITING_UNREAD);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="family-key-waiting" className="mx-auto max-w-xl space-y-4 rounded-xl border bg-card p-6">
      <h1 id="family-key-waiting" className="text-lg font-semibold">{unreadable ? FAMILY_KEY_UNREADABLE_TITLE : FAMILY_KEY_WAITING_TITLE}</h1>
      <p className="text-sm text-muted-foreground">{unreadable ? FAMILY_KEY_UNREADABLE_BODY : FAMILY_KEY_WAITING_BODY}</p>
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" variant="outline" disabled={busy} onClick={() => unreadable ? askForPassword() : void check()}>
          {busy && <Spinner decorative className="size-4" />}
          {unreadable ? FAMILY_KEY_TRY_AGAIN : FAMILY_KEY_CHECK_AGAIN}
        </Button>
        <p role="status" className="text-sm text-muted-foreground">{note}</p>
      </div>
    </section>
  );
}
