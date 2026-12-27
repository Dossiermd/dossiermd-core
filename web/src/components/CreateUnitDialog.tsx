import { Plus } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { RecoveryReveal } from "@/components/RecoveryReveal";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { ReauthFields, useReauthForm } from "@/components/ReauthFields";
import { api, ApiError } from "@/lib/api";
import { quotaRefusalOf } from "@/lib/quotaMessages";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** Under the new-family and move-out buttons. Twins: Android/iOS move-out dialogs. */
export const NEW_FAMILY_REAUTH_HINT = "Confirm it's you. Your new family gets its own recovery phrase.";

/** An account already in a family cannot create another (409 family_already_exists), so
 *  the action shows only for a membershipless account's first family. An old tab that still
 *  shows it gets the server's fixed copy inline, with the name kept. */
export function CreateUnitDialog({ trigger }: { trigger?: ReactNode }) {
  const { user, refreshUser } = useAuth();
  const { activeUnit, setActiveUnitId } = useUnit();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [recovery, setRecovery] = useState<{ code: string; id: string } | null>(null);
  // A new family gets its own recovery phrase, so it takes the same re-auth as leave.
  const reauth = useReauthForm(activeUnit?.id, `create-unit:${open}`, open);

  const reset = () => {
    setName("");
    setRecovery(null);
    setBusy(false);
    setError(null);
    reauth.reset();
  };

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !reauth.complete) return;
    setBusy(true);
    setError(null);
    try {
      const unit = await api.createUnit({ name, ...await reauth.body() });
      reauth.reset();
      await refreshUser();
      setRecovery({ code: unit.recovery_code, id: unit.id });
    } catch (err) {
      const message = reauth.message(err) ?? quotaRefusalOf(err);
      if (message) setError(message);
      else toast.error(err instanceof ApiError ? err.message : "Could not create the family.");
    } finally {
      setBusy(false);
    }
  };

  if ((user?.units?.length ?? 0) > 0 && !open) return null;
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
          <Button>
            <Plus /> New family
          </Button>
        )}
      </DialogTrigger>
      <DialogContent>
        {recovery ? (
          <>
            <DialogHeader>
              <DialogTitle>Family created</DialogTitle>
              <DialogDescription>Save this family’s recovery phrase before you continue.</DialogDescription>
            </DialogHeader>
            <RecoveryReveal
              code={recovery.code}
              onContinue={() => {
                setActiveUnitId(recovery.id);
                setOpen(false);
                reset();
                toast.success("Family created");
              }}
            />
          </>
        ) : (
          <form onSubmit={onSubmit}>
            <DialogHeader>
              <DialogTitle>Create a new family</DialogTitle>
              <DialogDescription>
                A family is a private space — for a household, your parents, or anyone whose history
                you want to keep separate.
              </DialogDescription>
            </DialogHeader>
            <div className="mt-4 space-y-4">
              <Field label="Family name" htmlFor="unit-name">
                <Input
                  id="unit-name"
                  required
                  autoFocus
                  value={name}
                  maxLength={200}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="e.g. Mum & Dad"
                />
              </Field>
              <ReauthFields id="create-unit" form={reauth} disabled={busy} hint={NEW_FAMILY_REAUTH_HINT} />
              {error && <FormError message={error} />}
              <Button type="submit" className="w-full" disabled={busy || !reauth.complete}>
                {busy && <Spinner className="size-4 text-primary-foreground" />}
                Create family
              </Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
