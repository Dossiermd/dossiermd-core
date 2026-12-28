import { OwnerCodeFields } from "./OwnerCodeFields";
import { useReauthOwner } from "@/lib/useOwnerAdmission";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useCallback, useState } from "react";
import { ErasureStatusCard } from "@/components/ErasureStatusCard";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SectionCard } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { reauthFactorMessage } from "@/lib/authMessages";
import { reauthErrorMessage, REAUTH_PASSKEY_NOTE } from "@/components/ReauthFields";
import { useReauthPasskey } from "@/lib/useReauthPasskey";
import { ERASURE_COPY } from "@/lib/erasure";
import { useUnitRole } from "@/lib/roles";
import type { Unit } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** Friendly copy for what the erase endpoint can refuse with (bad
 *  password/TOTP are 400, a confirm mismatch is 400, rate limiting is 429). */
function eraseError(err: unknown): string {
  if (err instanceof ApiError) {
    if ([400, 403].includes(err.status) && /password/i.test(err.message)) return "That password didn't match.";
    const factorMessage = reauthFactorMessage(err);
    if (factorMessage) return factorMessage;
    if (err.status === 429) return err.message;
    if (err.status === 400 && err.message.includes("DELETE")) {
      return 'Type "DELETE" (all caps) to confirm.';
    }
    return err.message;
  }
  return reauthErrorMessage(err) ?? "Couldn't delete this family. Try again.";
}

function Row({ label, value }: { label: string; value: number }) {
  return (
    <div>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="font-semibold tabular-nums">{value}</dd>
    </div>
  );
}

/**
 * "Your data" → "Delete this family" card + confirm dialog.
 * Owner-only — non-owners and viewers never see the card at all.
 * Whole-family crypto-shred: immediate, irreversible, every OTHER login on the family simply
 * loses access (their own accounts survive — they're not deleted). Frame 87.
 */
export function EraseFamilyCard({ unit }: { unit: Unit }) {
  const { isOwner } = useUnitRole();
  const [dialogUnit, setDialogUnit] = useState<Unit | null>(null);
  const open = dialogUnit !== null;
  if (!isOwner && !open) return null;
  return (
    <>
      {isOwner && <SectionCard label="Delete this family">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex min-w-[min(280px,100%)] flex-1 gap-3">
            <span
              className="mt-0.5 shrink-0 text-destructive [&_svg]:size-[18px]"
              aria-hidden="true"
            >
              <Trash2 />
            </span>
            <div>
              <p className="text-[15px] font-semibold leading-snug">
                Remove this family's record for good
              </p>
              <p className="mt-1 max-w-[58ch] text-[13.5px] leading-relaxed text-muted-foreground">
                Deletes {unit.name}'s people, records and documents from every device and our
                servers, right away. This cannot be undone — export your archive first if you
                want a copy.
              </p>
            </div>
          </div>
          <Button
            variant="outline"
            className="h-auto whitespace-normal border-destructive/40 py-2 text-destructive hover:bg-destructive/10 hover:text-destructive"
            onClick={() => setDialogUnit(unit)}
          >
            <Trash2 />
            Delete this family…
          </Button>
        </div>
      </SectionCard>}
      <EraseFamilyDialog
        unit={dialogUnit ?? unit}
        open={open}
        onOpenChange={(next) => { if (!next) setDialogUnit(null); }}
      />
    </>
  );
}

function EraseFamilyDialog({
  unit,
  open,
  onOpenChange,
}: {
  unit: Unit;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const qc = useQueryClient();
  const { setActiveUnitId } = useUnit();
  const { refreshUser } = useAuth();
  const owner = useReauthOwner(`${unit.id}:${open}`);
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [typed, setTyped] = useState("");
  const [requestId, setRequestId] = useState<string | null>(null);
  const [completed, setCompleted] = useState(false);
  const onCompleted = useCallback(() => setCompleted(true), []);

  const preview = useQuery({
    queryKey: ["erase-preview", unit.id],
    queryFn: () => api.erasePreview(unit.id),
    enabled: open && !requestId,
  });
  // Whether to show the TOTP field at all — the server only asks for one when 2FA is on.
  const twofa = useQuery({
    queryKey: ["twofa-status"],
    queryFn: () => api.twofaStatus(),
    enabled: open && !requestId,
  });

  // A passkey-only account erases with its passkey as well.
  const passkey = useReauthPasskey(twofa.data?.enabled, unit.id);

  const erase = useMutation({
    mutationFn: async () => {
      const proof = await passkey.reauth("password", password);
      return api.eraseFamily(unit.id, {
        ...owner.take(),
        totp_code: twofa.data?.enabled ? totpCode || undefined : undefined,
        confirm: typed,
        ...proof,
      });
    },
    onError: (err) => { passkey.learn(err); },
    onSuccess: (result) => {
      // The old family is gone — nothing cached under its id is safe to keep around, and a
      // background refetch of one of its queries would now 404. Clear the lot rather than
      // invalidate: everything reloads fresh under whatever family the caller lands on.
      qc.clear();
      if (result.new_family_id) setActiveUnitId(result.new_family_id);
      void refreshUser();
      setRequestId(result.request_id);
    },
  });

  const reset = () => {
    owner.clear();
    setPassword("");
    setTotpCode("");
    setTyped("");
    setRequestId(null);
    setCompleted(false);
    erase.reset();
  };

  const close = () => {
    if (erase.isPending) return;
    reset();
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) close(); }}>
      <DialogContent className="sm:max-w-md">
        {requestId ? (
          <>
            <DialogHeader>
              <DialogTitle>
                {unit.name} {completed ? "has been deleted" : "is being deleted"}
              </DialogTitle>
              <DialogDescription>
                {completed
                  ? "Its record is gone from every device and this server. Any other login on the family lost access to it; their own accounts are untouched."
                  : "Access to it has ended and its encryption key is destroyed, so nothing in it can be read. The remaining records are being removed now. Any other login on the family lost access; their own accounts are untouched."}
              </DialogDescription>
            </DialogHeader>
            <ErasureStatusCard requestId={requestId} onCompleted={onCompleted} />
            <p className="text-sm text-muted-foreground">{ERASURE_COPY.notReached}</p>
            <div className="mt-4 flex justify-end">
              <Button onClick={close}>Done</Button>
            </div>
          </>
        ) : (
          <>
            <DialogHeader>
              <DialogTitle>Delete {unit.name}?</DialogTitle>
              <DialogDescription>
                This is immediate and cannot be undone — not even by support.{" "}
                <a
                  href="#portable-archive"
                  onClick={close}
                  className="font-medium text-primary hover:underline"
                >
                  Download your archive first
                </a>{" "}
                if you want a copy.
              </DialogDescription>
            </DialogHeader>

            {preview.isLoading ? (
              <div className="flex justify-center py-6">
                <Spinner className="size-5" />
              </div>
            ) : preview.isError ? (
              <div className="space-y-2 text-sm">
                <p role="alert" className="text-destructive">Couldn't load what this would remove.</p>
                <Button variant="outline" size="sm" onClick={() => preview.refetch()}>
                  Try again
                </Button>
              </div>
            ) : preview.data ? (
              <dl className="mt-1 grid grid-cols-2 gap-x-4 gap-y-2 rounded-xl border border-border bg-muted/40 p-3 text-[13px]">
                <Row label="People" value={preview.data.members} />
                <Row label="Logins affected" value={preview.data.logins_affected} />
                <Row label="Records" value={preview.data.records} />
                <Row label="Documents" value={preview.data.documents} />
                <Row label="Shares revoked" value={preview.data.shares_revoked} />
              </dl>
            ) : null}

            <div className="mt-4 space-y-3">
              <OwnerCodeFields owner={owner} disabled={erase.isPending} />
              <Field label="Your password" htmlFor="erase-password">
                <Input
                  id="erase-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </Field>
              {twofa.data?.enabled && (
                <Field label="Authentication code" htmlFor="erase-totp">
                  <Input
                    id="erase-totp"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    value={totpCode}
                    onChange={(e) => setTotpCode(e.target.value)}
                  />
                </Field>
              )}
              <Field label='Type "DELETE" to confirm' htmlFor="erase-confirm">
                <Input
                  id="erase-confirm"
                  autoComplete="off"
                  value={typed}
                  onChange={(e) => setTyped(e.target.value)}
                />
              </Field>
              {passkey.needed && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
              {erase.isError && <FormError message={eraseError(erase.error)} />}
            </div>

            <div className="mt-4 flex justify-end gap-2">
              <Button variant="outline" onClick={close} disabled={erase.isPending}>
                Cancel
              </Button>
              <Button
                variant="destructive"
                disabled={erase.isPending || owner.busy || typed !== "DELETE" || !password || !preview.data}
                onClick={() => { if (!owner.busy) erase.mutate(); }}
              >
                {erase.isPending && <Spinner className="size-4" />}
                Delete everything
              </Button>
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
