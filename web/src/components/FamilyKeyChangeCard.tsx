import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import { RecoveryReveal } from "@/components/RecoveryReveal";
import { reauthErrorMessage, SecondFactorFields, useSecondFactor } from "@/components/ReauthFields";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SectionCard } from "@/components/ui/section";
import { api, sessionIdentity } from "@/lib/api";
import {
  forgetKeyChange,
  KEY_CHANGE_COPY,
  KEY_CHANGE_FLAG,
  keyChangeFailure,
  pendingKeyChange,
  requestKeyChange,
  settleKeyChange,
  subscribeKeyChange,
} from "@/lib/familyKeyChange";
import { useOptionalOperatorFlag } from "@/lib/featureFlags";
import { useUnitRole } from "@/lib/roles";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

const POLL_MS = 3000;

function useKeyChangeState(poll = false) {
  const { activeUnit } = useUnit();
  const { isOwner } = useUnitRole();
  const operatorFlag = useOptionalOperatorFlag();
  const familyId = activeUnit?.id;
  const on = isOwner && !!familyId && !!operatorFlag?.(KEY_CHANGE_FLAG);
  const queryKey = ["family-key-change", familyId, sessionIdentity()] as const;
  const state = useQuery({
    queryKey,
    queryFn: () => api.familyKeyChange(familyId!),
    enabled: on,
    refetchInterval: (query) => {
      const status = query.state.data?.attempt?.status;
      return poll || status === "pending" || status === "running" ? POLL_MS : false;
    },
  });
  return { on, familyId, queryKey, state };
}

/** Beside the family's logins: somebody who held the keys has left. */
export function FamilyKeyChangeOffer() {
  const { on, state } = useKeyChangeState();
  if (!on || !state.data?.recommended) return null;
  return (
    <p role="status" className="rounded-xl border border-border bg-muted/40 p-3 text-sm">
      {KEY_CHANGE_COPY.recommended}{" "}
      <Link className="font-medium text-primary underline" to="/security">{KEY_CHANGE_COPY.offer_action}</Link>
    </p>
  );
}

/** An owner changes the family's keys (`lib/familyKeyChange.ts`), usually after somebody left. */
export function FamilyKeyChangeCard() {
  const { activeUnit, units } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const pending = useSyncExternalStore(subscribeKeyChange, pendingKeyChange);
  const mine = pending?.familyId === activeUnit?.id ? pending : null;
  const { on, familyId, queryKey, state } = useKeyChangeState(!!mine && !mine.done);

  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [secretKey, setSecretKey] = useState("");
  // Why this page's attempt changed nothing, by the family it ran for.
  const [ended, setEnded] = useState<{ familyId: string; message: string } | null>(null);
  const factor = useSecondFactor(familyId, open);
  const vaultKeys = useQuery({ queryKey: ["vault-keys", sessionIdentity()], queryFn: api.vaultKeys, enabled: on, retry: false });
  const needsSecretKey = !!vaultKeys.data?.has_secret_key;

  const attempt = state.data?.attempt;
  const working = attempt?.status === "pending" || attempt?.status === "running" || (!!mine && !mine.done);

  useEffect(() => {
    if (!familyId || !mine || mine.done || !state.data) return;
    void settleKeyChange(state.data.attempt).then((message) => {
      if (message) setEnded({ familyId, message });
      else if (pendingKeyChange()?.done) void qc.invalidateQueries();
    });
  }, [familyId, mine, state.data, state.dataUpdatedAt, qc]);

  // The new phrase exists on this page only.
  useEffect(() => {
    if (!pending) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [pending]);

  const close = () => {
    setOpen(false);
    setPassword("");
    setSecretKey("");
    factor.reset();
  };
  const change = useMutation({
    mutationFn: () =>
      requestKeyChange({
        familyId: familyId!,
        email: user!.email,
        password,
        secretKey,
        secondFactor: factor.fields,
      }),
    onSuccess: () => {
      close();
      setEnded(null);
    },
    onError: (err) => {
      factor.message(err);
    },
    onSettled: () => qc.invalidateQueries({ queryKey }),
  });

  if (!on || !familyId) return null;

  const elsewhere = pending && !mine ? units.find((u) => u.id === pending.familyId)?.name : undefined;
  const failure = ended?.familyId === familyId
    ? ended.message
    : attempt?.status === "failed" ? keyChangeFailure(attempt.error) : null;
  const ready = !!password && factor.complete && (!needsSecretKey || !!secretKey.trim()) && !change.isPending;

  return (
    <SectionCard label={KEY_CHANGE_COPY.title}>
      {elsewhere && (
        <p role="status" className="text-sm font-medium">
          The keys of {elsewhere} are being changed. Switch back to it for its new recovery phrase.
        </p>
      )}
      {mine?.done ? (
        <div className="space-y-3">
          <p role="status" className="text-sm font-medium">{KEY_CHANGE_COPY.done}</p>
          <RecoveryReveal code={mine.recoveryPhrase} continueLabel="Done" onContinue={forgetKeyChange} />
        </div>
      ) : working ? (
        <p role="status" className="flex items-start gap-2 text-sm">
          <Spinner decorative className="mt-0.5 size-4 shrink-0" />
          {mine ? KEY_CHANGE_COPY.running : KEY_CHANGE_COPY.running_elsewhere}
        </p>
      ) : (
        <div className="space-y-3 text-sm">
          <p className="text-muted-foreground">{KEY_CHANGE_COPY.intro}</p>
          {state.data?.recommended && (
            <p role="status" className="rounded-xl border border-border bg-muted/40 p-3 font-medium">
              {KEY_CHANGE_COPY.recommended}
            </p>
          )}
          {attempt?.status === "done" && (
            <p className="text-muted-foreground">
              {KEY_CHANGE_COPY.done} {KEY_CHANGE_COPY.done_elsewhere}
            </p>
          )}
          <FormError message={failure} />
          {/* One change at a time: another family's phrase is still waiting to be saved. */}
          <Button type="button" variant="outline" disabled={!state.data || !!pending} onClick={() => { change.reset(); setOpen(true); }}>
            {KEY_CHANGE_COPY.start}
          </Button>
        </div>
      )}

      <Dialog open={open} onOpenChange={(next) => { if (!next && !change.isPending) close(); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{KEY_CHANGE_COPY.confirm_title}</DialogTitle>
            <DialogDescription>{KEY_CHANGE_COPY.confirm_body}</DialogDescription>
          </DialogHeader>
          <div className="space-y-2 text-sm">
            <p className="font-medium">{KEY_CHANGE_COPY.effects_heading}</p>
            <ul className="list-disc space-y-1 pl-5 text-muted-foreground">
              {KEY_CHANGE_COPY.effects.map((effect) => <li key={effect}>{effect}</li>)}
            </ul>
          </div>
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (ready) change.mutate();
            }}
          >
            <Field label="Current password" htmlFor="key-change-password">
              <Input
                id="key-change-password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
            {needsSecretKey && (
              <Field label="Current Secret Key" htmlFor="key-change-secret-key">
                <Input
                  id="key-change-secret-key"
                  autoComplete="off"
                  spellCheck={false}
                  placeholder="DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX"
                  className="font-mono text-xs uppercase"
                  value={secretKey}
                  onChange={(e) => setSecretKey(e.target.value)}
                />
              </Field>
            )}
            <SecondFactorFields id="key-change" factor={factor} disabled={change.isPending} />
            <FormError message={change.error ? reauthErrorMessage(change.error) ?? change.error.message : null} />
            {change.isPending && <p role="status" className="text-sm text-muted-foreground">{KEY_CHANGE_COPY.preparing}</p>}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" disabled={change.isPending} onClick={close}>Cancel</Button>
              <Button type="submit" disabled={!ready}>
                {change.isPending && <Spinner decorative className="size-4 text-primary-foreground" />}
                {KEY_CHANGE_COPY.start}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </SectionCard>
  );
}
