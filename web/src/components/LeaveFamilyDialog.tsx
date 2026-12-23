import { ReauthFields, useReauthForm } from "./ReauthFields";
import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useRef, useState } from "react";
import { NewOwnerPicker, NoOwnerWarning, RetentionChooser } from "@/components/RetentionChooser";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api";
import { ERASURE_COPY, STAYS_OPTIONS, type Stays } from "@/lib/erasure";
import type { Schemas } from "@/lib/schema";
import { outcomeUnknown } from "@/lib/writeOutcome";
import { useLeaveFamilyResult } from "@/providers/LeaveFamilyResultProvider";

function leaveError(error: unknown, reauthMessage: string | null): string {
  if (error instanceof ApiError) {
    if (error.message.includes("nothing_to_copy")) return "You don't have a person record in this family to copy. Turn off the copy option to leave.";
    if (error.message.includes("sole_login")) return "You are the only login in this family. Use Delete this family in Your data to remove it.";
    if (error.message.includes("no_owner_left")) return ERASURE_COPY.noOwnerLeft;
    if (error.message.includes("new_owner_required")) return "Choose a new owner before leaving this family.";
    return reauthMessage ?? error.message;
  }
  return reauthMessage ?? "We couldn't confirm whether you left. Check your families before trying again.";
}

/** Any login role may leave. Accepted results are held above the family-scoped pages. */
export function LeaveFamilyDialog({
  familyId,
  familyName,
  isLastOwner,
  leftWithoutOwner,
  candidates,
  trigger,
  open: controlledOpen,
  onOpenChange,
  onLeft,
}: {
  familyId: string;
  familyName: string;
  isLastOwner?: boolean;
  leftWithoutOwner?: boolean;
  candidates?: Schemas["OwnerCandidate"][];
  trigger?: ReactNode;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Called after dismissing an accepted leave, so a profile can navigate away. */
  onLeft?: () => void;
}) {
  const accept = useLeaveFamilyResult();
  const [uncontrolledOpen, setOpen] = useState(false);
  const [accepted, setAccepted] = useState(false);
  // The parent keeps its leave guard active until the accepted result is dismissed.
  const open = !accepted && (controlledOpen ?? uncontrolledOpen);
  const [stays, setStays] = useState<Stays>("everything");
  const [takeCopy, setTakeCopy] = useState(false);
  const [newOwner, setNewOwner] = useState("");
  // The server found no possible owner although the preview still offered one or said nothing.
  const [noOwnerRefused, setNoOwnerRefused] = useState(false);
  const reauth = useReauthForm(familyId, `${familyId}:${open}`, open);
  const [pending, setPending] = useState(false);
  const submitting = useRef(false);
  const [error, setError] = useState<string | null>(null);

  const preview = useQuery({
    queryKey: ["close-account-preview"], queryFn: api.getCloseAccountPreview,
    enabled: open && isLastOwner === undefined,
  });
  const family = preview.data?.shared.find((f) => f.family_id === familyId);
  const noOwnerLeft = noOwnerRefused || (leftWithoutOwner ?? family?.left_without_owner ?? false);
  const lastOwner = !noOwnerLeft && (isLastOwner ?? family?.is_last_owner);
  const ownerCandidates = candidates ?? family?.candidates ?? [];

  const changeOpen = (next: boolean) => {
    if (submitting.current) return;
    setOpen(next);
    onOpenChange?.(next);
    if (!next) {
      reauth.reset();
      setStays("everything");
      setTakeCopy(false);
      setNewOwner("");
      setNoOwnerRefused(false);
      setError(null);
    }
  };

  const submit = async () => {
    if (submitting.current || reauth.owner.busy) return;
    submitting.current = true;
    setPending(true);
    setError(null);
    try {
      const credentials = await reauth.body();
      // Keep the recovery phrase in component memory, never in a query/mutation cache.
      const { result, unconfirmed } = await api.leaveFamily(familyId, {
        ...credentials,
        stays, take_copy: takeCopy, new_owner_user_id: lastOwner ? newOwner : undefined,
        accept_no_owner: noOwnerLeft,
      }).then((left) => ({ result: left, unconfirmed: false }), (err: unknown) => {
        // With a copy, a lost answer may have taken the new family's phrase with it.
        if (takeCopy && outcomeUnknown(err)) return { result: {}, unconfirmed: true };
        throw err;
      });
      setOpen(false);
      setAccepted(true);
      setStays("everything");
      setTakeCopy(false);
      setNewOwner("");
      reauth.reset();
      accept({ familyId, familyName, result, unconfirmed, onDismiss: () => { setAccepted(false); onOpenChange?.(false); if (!unconfirmed) onLeft?.(); } });
    } catch (err) {
      if (err instanceof ApiError && err.message.includes("no_owner_left")) setNoOwnerRefused(true);
      // The other way round: someone can take over after all, so accepting no owner is not enough.
      if (err instanceof ApiError && err.message.includes("new_owner_required")) {
        setNoOwnerRefused(false);
        void preview.refetch(); // Also the source of the props a parent passes in.
      }
      setError(leaveError(err, reauth.message(err)));
    } finally {
      submitting.current = false;
      setPending(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      {controlledOpen === undefined && <DialogTrigger asChild>{trigger ?? <Button variant="outline" size="sm">Leave family…</Button>}</DialogTrigger>}
      <DialogContent aria-busy={pending}
        onEscapeKeyDown={(e) => { if (submitting.current) e.preventDefault(); }}
        onInteractOutside={(e) => { if (submitting.current) e.preventDefault(); }}>
        <DialogHeader>
          <DialogTitle>Leave {familyName}?</DialogTitle>
          <DialogDescription>Choose what stays with this family. You lose access as soon as you leave. Your account stays open.</DialogDescription>
        </DialogHeader>
        {isLastOwner === undefined && !family ? (
          preview.isError ? <LoadError variant="inline" title="Couldn't check this family's owners." onRetry={() => void preview.refetch()} retrying={preview.isFetching} />
            : preview.isPending ? <Spinner /> : <p>You are the only login in this family. Use Delete this family in Your data to remove it.</p>
        ) : (
          <form onSubmit={(e) => { e.preventDefault(); void submit(); }} className="space-y-4">
            <RetentionChooser value={stays} onChange={setStays} options={STAYS_OPTIONS} disabled={pending} />
            <Field label="Take a copy into a new personal family" htmlFor={`leave-copy-${familyId}`}>
              <Switch id={`leave-copy-${familyId}`} checked={takeCopy} onCheckedChange={setTakeCopy} disabled={pending} />
            </Field>
            {noOwnerLeft && <NoOwnerWarning family={familyName} />}
            {lastOwner && <NewOwnerPicker candidates={ownerCandidates} value={newOwner} onChange={setNewOwner} disabled={pending} />}
            <ReauthFields id={`leave-${familyId}`} form={reauth} disabled={pending} />
            <p className="text-sm text-muted-foreground">{ERASURE_COPY.notReached}</p>
            {error && <FormError message={error} />}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={() => changeOpen(false)} disabled={pending}>Cancel</Button>
              <Button type="submit" disabled={pending || !reauth.complete || (lastOwner && !newOwner)}>
                {pending && <span aria-hidden="true"><Spinner className="size-4" /></span>}Leave family
              </Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
