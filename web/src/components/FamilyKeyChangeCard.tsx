import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, useSyncExternalStore } from "react";
import { Link, useLocation } from "react-router-dom";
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
  endedKeyChange,
  forgetKeyChange,
  KEY_CHANGE_COPY,
  KEY_CHANGE_FLAG,
  KEY_CHANGE_POLL_MS,
  keyChangeFailure,
  keyChangeUnreadable,
  pendingKeyChange,
  requestKeyChange,
  subscribeKeyChange,
} from "@/lib/familyKeyChange";
import { useOptionalOperatorFlag } from "@/lib/featureFlags";
import { useUnitRole } from "@/lib/roles";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

function useKeyChangeState() {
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
      return status === "pending" || status === "running" ? KEY_CHANGE_POLL_MS : false;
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

/** On every page: the new phrase is ready and exists only here until it is saved. */
export function FamilyKeyChangeBanner() {
  const pending = useSyncExternalStore(subscribeKeyChange, pendingKeyChange);
  const { pathname } = useLocation();
  if (!pending?.done || pathname === "/security") return null;
  return (
    <div role="status" className="border-b border-primary/20 bg-primary/10 px-4 py-1.5 text-center text-[12.5px] font-medium backdrop-blur">
      {KEY_CHANGE_COPY.phrase_ready}{" "}
      <Link className="font-semibold text-primary underline" to="/security">{KEY_CHANGE_COPY.offer_action}</Link>
    </div>
  );
}

/** An owner changes the family's keys (`lib/familyKeyChange.ts`), usually after somebody left. */
export function FamilyKeyChangeCard() {
  const { activeUnit, units } = useUnit();
  const { user, refreshUser } = useAuth();
  const qc = useQueryClient();
  const pending = useSyncExternalStore(subscribeKeyChange, pendingKeyChange);
  const ended = useSyncExternalStore(subscribeKeyChange, endedKeyChange);
  const mine = pending?.familyId === activeUnit?.id ? pending : null;
  const { on, familyId, queryKey, state } = useKeyChangeState();

  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [secretKey, setSecretKey] = useState("");
  const factor = useSecondFactor(familyId, open);
  const vaultKeys = useQuery({ queryKey: ["vault-keys", sessionIdentity()], queryFn: api.vaultKeys, enabled: on, retry: false });
  const needsSecretKey = !!vaultKeys.data?.has_secret_key;

  const attempt = state.data?.attempt;
  const working = attempt?.status === "pending" || attempt?.status === "running" || (!!mine && !mine.done);

  // The attempt ended: read its last state, and the family's records under the new keys.
  const done = !!mine?.done;
  useEffect(() => {
    if (done) void qc.invalidateQueries();
    else if (ended) void qc.invalidateQueries({ queryKey: ["family-key-change"] });
  }, [done, ended, qc]);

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
    onSuccess: close,
    onError: (err) => {
      factor.message(err);
    },
    onSettled: () => qc.invalidateQueries({ queryKey }),
  });

  // Before anything about THIS family: the only copy of the other one's phrase is in this page.
  if (pending && !mine) {
    return (
      <SectionCard label={KEY_CHANGE_COPY.title}>
        <p role="status" className="text-sm font-medium">
          The keys of {units.find((u) => u.id === pending.familyId)?.name ?? "another family"} are being changed. Switch back to it for its new recovery phrase.
        </p>
      </SectionCard>
    );
  }

  // Only a family whose keys live on its members' devices can change them here.
  const holdsKeys = (vaultKeys.data?.family_keys ?? []).some((k) => k.family_id === familyId);
  // An attempt from this page stays, whatever became of the role or the feature: its phrase is here.
  if (!mine && !(on && holdsKeys)) return null;

  const failure = ended && ended.familyId === familyId
    ? ended.message
    : attempt?.status === "failed" ? keyChangeFailure(attempt.error) : null;
  const unreadable = keyChangeUnreadable(attempt);
  const ready = !!password && factor.complete && (!needsSecretKey || !!secretKey.trim()) && !change.isPending;

  return (
    <SectionCard label={KEY_CHANGE_COPY.title}>
      {mine?.done ? (
        <div className="space-y-3">
          <p role="status" className="text-sm font-medium">{KEY_CHANGE_COPY.done}</p>
          {unreadable && <p role="status" className="text-sm">{unreadable}</p>}
          <RecoveryReveal code={mine.recoveryPhrase} continueLabel="Done" onContinue={() => { forgetKeyChange(); void refreshUser(); }} />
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
          {unreadable && <p>{unreadable}</p>}
          <FormError message={failure} />
          <Button type="button" variant="outline" disabled={!state.data} onClick={() => { change.reset(); setOpen(true); }}>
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
