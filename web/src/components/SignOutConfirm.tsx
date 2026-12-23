import { useState } from "react";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { KEY_CHANGE_COPY, pendingKeyChange } from "@/lib/familyKeyChange";

/** Every voluntary sign-out asks through this: at once, unless it would delete the only copy of
 *  the family's new recovery phrase. Render `signOutConfirm` where it outlives the menu or dialog
 *  that asked. Twins: Android `SignOutConfirmDialog` ↔ iOS `SignOutConfirm`. */
export function useSignOutConfirm() {
  const [leave, setLeave] = useState<(() => void) | null>(null);
  return {
    askSignOut: (signOut: () => void) => {
      if (pendingKeyChange()) setLeave(() => signOut);
      else signOut();
    },
    signOutConfirm: (
      <ConfirmDialog
        open={leave !== null}
        onOpenChange={(open) => { if (!open) setLeave(null); }}
        title="Sign out?"
        description={KEY_CHANGE_COPY.sign_out}
        confirmLabel="Sign out"
        destructive
        onConfirm={() => { setLeave(null); leave?.(); }}
      />
    ),
  };
}
