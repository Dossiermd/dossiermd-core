import { personDepartureMessage } from "@/lib/invites";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { LogOut } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ConnectionScopeNotice } from "@/components/ConnectionScopeNotice";
import { RecoveryReveal } from "@/components/RecoveryReveal";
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
import type { Schemas } from "@/lib/schema";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";
import type { Member } from "@/lib/types";

// ↔ Android ui/MoveOutDialog.kt / iOS Screens/MoveOutDialog.swift.
export const BRIDGE_REQUEST_LABEL = "Send a connection request";
export const BRIDGE_REQUEST_HINT = "The other family must accept the request and confirm the person before sharing starts.";
export const BRIDGE_REQUEST_SENT = "Connection request sent. Sharing starts after both confirmations.";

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
 * Move a login member out into their OWN new personal family, seeded with a copy of their data.
 * Their person stays here as a managed record (history retained); optionally the two families are
 * sent a pending connection request. A rare, heavy action — when the person
 * moves THEMSELVES out, the NEW family's recovery phrase is revealed ONCE on success (never shown
 * again), reusing the shared RecoveryReveal with the same "write this down" framing as
 * registration. When an owner/admin moves someone else out, the phrase is never displayed: it
 * belongs to the person who left, and the server refuses it for account recovery (see
 * `recovery_phrase_disclosed`), so they create their own once signed in. The response still
 * carries it for older clients.
 */
export function MoveOutDialog({
  familyId,
  member,
  trigger,
}: {
  familyId: string;
  member: Member;
  /** Replaces the default discreet "Move out to own family" button. */
  trigger?: ReactNode;
}) {
  const qc = useQueryClient();
  const { user, refreshUser } = useAuth();
  const { activeUnit } = useUnit();
  const [open, setOpen] = useState(false);
  const [keepConnected, setKeepConnected] = useState(true);
  const [retention, setRetention] = useState<Retention>("full_copy");
  const [error, setError] = useState<string | null>(null);
  // Moving out mints a new family and its recovery phrase, so it takes leave's re-auth.
  const reauth = useReauthForm(familyId, `move-out:${member.id}:${open}`, open);
  // Mirrors PersonPage's `isMe`. Captured into `done` on success: the refetched member has no
  // login any more, so recomputing it afterwards would read every move as someone else's.
  const movingSelf = !!user && member.user_id === user.id;
  const [done, setDone] = useState<{ result: Schemas["MoveOutResult"]; self: boolean } | null>(
    null,
  );
  // Refreshing this person and /me waits until the result is dismissed: the refetched person has
  // no login, and PersonPage renders this dialog only while they do — refreshing on success
  // unmounted it within a second, taking a self mover's one-time phrase with it. The cleanup
  // still runs the refresh if the page goes away with the result open.
  const refreshMoved = useRef<(() => void) | null>(null);
  useEffect(() => () => refreshMoved.current?.(), []);

  const mutation = useMutation({
    mutationFn: async () =>
      api.moveOutMember(familyId, member.id, {
        create_connection: keepConnected,
        retention,
        ...await reauth.body(),
      }),
    onMutate: () => setError(null),
    onSuccess: (res) => {
      reauth.reset();
      setDone({ result: res, self: movingSelf });
      // The person is now managed here (login detached) and a new family exists — refresh
      // the people list, both trees and connections now; the person and the caller's own /me
      // (their units may have changed if they moved themselves out) once the result closes.
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      qc.invalidateQueries({ queryKey: ["tree", familyId] });
      qc.invalidateQueries({ queryKey: ["connected-tree", familyId] });
      qc.invalidateQueries({ queryKey: ["connections", familyId] });
      refreshMoved.current = () => {
        refreshMoved.current = null;
        qc.invalidateQueries({ queryKey: ["member", familyId, member.id] });
        void refreshUser();
      };
    },
    onError: (err) => {
      const message = reauth.message(err);
      if (message) setError(message);
      else toast.error(moveOutError(err));
    },
  });

  const reset = () => {
    refreshMoved.current?.();
    setKeepConnected(true);
    setRetention("full_copy");
    setDone(null);
    setError(null);
    reauth.reset();
    mutation.reset();
  };
  // Done goes through reset too, so it runs the held-back refresh.
  const close = () => {
    setOpen(false);
    reset();
  };

  const purgedTotal = done?.result.purged_counts
    ? Object.values(done.result.purged_counts).reduce((sum, n) => sum + n, 0)
    : 0;

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (!o) reset();
      }}
    >
      <DialogTrigger asChild>
        {trigger ?? (
          <Button variant="outline" size="sm">
            <LogOut /> Move out to own family
          </Button>
        )}
      </DialogTrigger>
      <DialogContent>
        {done ? (
          <>
            <DialogHeader>
              <DialogTitle>{member.display_name}’s new family is ready</DialogTitle>
              <DialogDescription>
                {done.self
                  ? "You now have your own family with a copy of your data. It has its own recovery phrase, shown once below — your last-resort key. Forget just your password? Reset it by email; you won't need this."
                  : `${member.display_name} now has their own family with a copy of their data. Its recovery phrase isn't shown to you, because it belongs to ${member.display_name}: once they've signed in, they can create their own under Settings → Security.`}
              </DialogDescription>
            </DialogHeader>
            {done.result.connection_id && <p className="text-sm">{BRIDGE_REQUEST_SENT}</p>}
            {done.self ? (
              <div className="mt-2">
                <RecoveryReveal
                  code={done.result.recovery_phrase}
                  continueLabel="Done"
                  onContinue={close}
                />
              </div>
            ) : (
              <Button className="mt-2 w-full" onClick={close}>
                Done
              </Button>
            )}
            {purgedTotal > 0 && (
              <p className="mt-3 text-xs text-muted-foreground">
                {purgedTotal} record{purgedTotal === 1 ? "" : "s"} removed from this family — their
                copy moved with them.
              </p>
            )}
          </>
        ) : (
          <>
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
                otherFamilyName={movingSelf ? (activeUnit?.name ?? null) : "their new family"}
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
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
