import { personDepartureMessage } from "@/lib/invites";
import { useMutation } from "@tanstack/react-query";
import { LogOut } from "lucide-react";
import { type ReactNode, useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { ConnectionScopeNotice } from "@/components/ConnectionScopeNotice";
import { type Retention, RetentionChooser } from "@/components/RetentionChooser";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { NEW_FAMILY_REAUTH_HINT } from "@/components/CreateUnitDialog";
import { ReauthFields, useReauthForm } from "@/components/ReauthFields";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api";
import { outcomeUnknown } from "@/lib/writeOutcome";
import { useLeaveFamilyResult } from "@/providers/LeaveFamilyResultProvider";
import { useUnit } from "@/providers/UnitProvider";
import type { Member } from "@/lib/types";

// ↔ Android ui/MoveOutDialog.kt / iOS Screens/MoveOutDialog.swift.
export const BRIDGE_REQUEST_LABEL = "Send a connection request";
export const BRIDGE_REQUEST_HINT = "The other family must accept the request and confirm the person before sharing starts.";

/** Friendly copy for the errors the move-out endpoint can return. */
function moveOutError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "You don’t have permission to move this person out.";
    if (err.status === 409 && ((err.detail as { code?: string } | undefined)?.code === "person_has_login" || err.message.startsWith("person_has_login"))) return personDepartureMessage("person_has_login", err.message);
    if (err.status === 409) return "This person can’t be moved out right now — they may already have their own family.";
    if (err.status === 422) return "Only a person with their own login can move out to a new family.";
    return err.message;
  }
  return "Could not complete the move.";
}

/**
 * Move yourself out into your OWN new personal family, seeded with a copy of your data (the
 * server refuses anyone else's move). Your person stays here as a managed record (history
 * retained); optionally the two families are sent a pending connection request. The new family's
 * recovery phrase is shown ONCE. It is handed to LeaveFamilyResultProvider, above the pages,
 * because this page goes away as soon as the moved person is read again.
 */
export function MoveOutDialog({
  familyId,
  member,
  trigger,
  onOpenChange,
}: {
  familyId: string;
  member: Member;
  /** Replaces the default discreet "Move out to own family" button. */
  trigger?: ReactNode;
  onOpenChange?: (open: boolean) => void;
}) {
  const navigate = useNavigate();
  const accept = useLeaveFamilyResult();
  const { activeUnit } = useUnit();
  const [open, setShown] = useState(false);
  const setOpen = (next: boolean) => { setShown(next); onOpenChange?.(next); };
  const [keepConnected, setKeepConnected] = useState(true);
  const [retention, setRetention] = useState<Retention>("full_copy");
  const [error, setError] = useState<string | null>(null);
  // Moving out mints a new family and its recovery phrase, so it takes leave's re-auth.
  const reauth = useReauthForm(familyId, `move-out:${member.id}:${open}`, open);

  const mutation = useMutation({
    mutationFn: async () => {
      const credentials = await reauth.body();
      const familyName = activeUnit?.name ?? "";
      // Handed over here, not in onSuccess or onError: this still runs when the page has gone
      // away, and the phrase never enters the mutation cache.
      let result: Awaited<ReturnType<typeof api.moveOutMember>>;
      try {
        result = await api.moveOutMember(familyId, member.id, { create_connection: keepConnected, retention, ...credentials });
      } catch (err) {
        if (!outcomeUnknown(err)) throw err;
        accept({ familyId, familyName, result: {}, unconfirmed: true, onDismiss: () => {} });
        return;
      }
      accept({
        familyId,
        familyName,
        result: { copy_family_id: result.new_family_id, recovery_code: result.recovery_phrase },
        movedOut: { requestSent: !!result.connection_id },
        onDismiss: () => navigate("/"),
      });
    },
    onMutate: () => setError(null),
    onSuccess: () => {
      setOpen(false);
      reset();
    },
    onError: (err) => {
      const message = reauth.message(err);
      if (message) setError(message);
      else toast.error(moveOutError(err));
    },
  });

  const reset = () => {
    setKeepConnected(true);
    setRetention("full_copy");
    setError(null);
    reauth.reset();
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        // Nothing dismisses the form while the move is being sent, like the disabled Cancel.
        if (mutation.isPending) return;
        setOpen(o);
        if (!o) reset();
      }}
    >
      <DialogTrigger asChild>
        {trigger ?? (
          <Button variant="outline" size="sm" className="h-auto flex-wrap whitespace-normal py-1">
            <LogOut /> Move out to own family
          </Button>
        )}
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Move {member.display_name} out to their own family</DialogTitle>
          <DialogDescription>
            {member.display_name} leaves this family and gets their own, seeded with a copy of
            their data. Their record stays here as a managed person; choose what stays behind
            below. This can’t be undone.
          </DialogDescription>
        </DialogHeader>
        <div className="mt-4">
          <RetentionChooser value={retention} onChange={setRetention} />
        </div>
        <label
          htmlFor="move-out-keep-connected"
          className="mt-4 flex items-start justify-between gap-4 rounded-lg border p-4"
        >
          <div className="min-w-0">
            <p className="text-sm font-medium">{BRIDGE_REQUEST_LABEL}</p>
            <p className="mt-0.5 text-sm text-muted-foreground">
              {BRIDGE_REQUEST_HINT}
            </p>
          </div>
          <Switch
            id="move-out-keep-connected"
            aria-label={BRIDGE_REQUEST_LABEL}
            checked={keepConnected}
            onCheckedChange={setKeepConnected}
          />
        </label>
        {keepConnected && (
          <ConnectionScopeNotice
            stage="link"
            otherFamilyName={activeUnit?.name ?? null}
            className="mt-2"
          />
        )}
        <div className="mt-4 space-y-4">
          <ReauthFields id="move-out" form={reauth} disabled={mutation.isPending} hint={NEW_FAMILY_REAUTH_HINT} />
          {error && <FormError message={error} />}
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" onClick={() => setOpen(false)} disabled={mutation.isPending}>
            Cancel
          </Button>
          <Button onClick={() => mutation.mutate()} disabled={mutation.isPending || !reauth.complete}>
            {mutation.isPending && <Spinner className="size-4 text-primary-foreground" />}
            Move out
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
