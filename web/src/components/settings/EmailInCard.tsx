import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { safeAuthorizeUrl } from "@/lib/integrations";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyRow } from "@/components/ui/copy-row";
import { useRouteFocus } from "@/components/RouteFocus";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { CardNote, SectionCard, StatusPill } from "@/components/ui/section";
import { api, ApiError, sessionIdentity } from "@/lib/api";
import { useFeatureFlags } from "@/lib/featureFlags";
import {
  ATTACHMENTS_UNSCANNED_NOTE, trustedSenderChip, trustedSenderExplanation,
  canSubmitProcessorConsent, processorConsentAction, EMAIL_IN_CONSENT_LABEL,
  EMAIL_IN_SELF_HOSTED_CONSENT_LABEL, EMAIL_IN_ENABLE_LABEL, EMAIL_IN_NOT_NOW,
  EMAIL_IN_PAUSED_NOTE, EMAIL_IN_FORWARDING_CHANGED_NOTE, EMAIL_IN_UNAVAILABLE_NOTE,
  EMAIL_IN_SETUP_OFF_NOTE, EMAIL_IN_SENDERS_NOTE,
} from "@/lib/inbox";
import { useUnitRole } from "@/lib/roles";
import type { Schemas } from "@/lib/schema";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

type Sender = Schemas["TrustedSenderOut"];
type SessionWrite<T> = { value: T; userId: string | undefined; session: number };

const showError = (e: unknown) =>
  toast.error(
    outcomeUnknown(e)
      ? UNCONFIRMED_WRITE_MESSAGE
      : e instanceof ApiError ? e.message : "Could not save.",
  );

/** The chip's words come from the twin (`trustedSenderChip`); only the colour is web-local. */
function senderChip(s: Sender): { label: string; className: string } {
  const label = trustedSenderChip(s.origin, s.confirmed);
  if (s.origin === "accepted") return { label, className: "bg-muted text-muted-foreground" };
  return { label, className: s.confirmed ? "bg-sage-tint text-sage" : "bg-ochre-tint text-ochre" };
}

/** TWIN: Android EmailInSettings ↔ iOS EmailInSettings. Management survives receiving-off. */
export function EmailInCard({ showInboxLink = true }: { showInboxLink?: boolean }) {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const flag = useFeatureFlags();
  const receiving = flag("email_in");
  if (!user || !canEdit) return null;
  return <EmailInCardContent key={`${user.id}:${sessionIdentity()}:${activeUnit?.id}:${receiving}`}
    userId={user.id} receiving={receiving} showInboxLink={showInboxLink} />;
}

function EmailInCardContent({ userId, receiving, showInboxLink }: {
  userId: string; receiving: boolean; showInboxLink: boolean;
}) {
  const qc = useQueryClient();
  const { hash } = useLocation();
  const { discardHeadingFocus } = useRouteFocus();
  const [confirm, setConfirm] = useState<Schemas["InboundAddressAction"] | null>(null);
  const [accepted, setAccepted] = useState<{ version: string; fingerprint: string } | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const [previousId, setPreviousId] = useState<string | null>(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [newSender, setNewSender] = useState("");

  const address = useQuery({
    queryKey: ["inbound-address", userId],
    queryFn: api.getInboundAddress,
    enabled: true,
  });
  const policy = address.data?.processor_policy;
  const setupAvailable = receiving && address.isSuccess && canSubmitProcessorConsent(
    policy?.version ?? null, policy?.fingerprint ?? null, address.data?.setup_available === true, true, false,
  );
  const enabled = setupAvailable && address.data?.enabled === true && address.data.consent_current === true
    && address.data.consent_required === false && !!address.data.address_id;
  const agreed = !!accepted && accepted.version === policy?.version && accepted.fingerprint === policy?.fingerprint;
  useEffect(() => { setAccepted(null); setConfirm(null); setDismissed(false); }, [policy?.version, policy?.fingerprint]);
  const senders = useQuery({
    queryKey: ["trusted-senders", userId],
    queryFn: api.listTrustedSenders,
    enabled: true,
  });

  // /settings#email-in (the Help article's link) lands on this card. The route's own heading
  // focus runs a frame after navigation: when the address is already known (cached, or answered
  // within that frame) the card is focused first, so drop the queued heading focus or it moves
  // focus off the card the link was for.
  useEffect(() => {
    if (hash === "#email-in" && address.isSuccess) {
      const card = document.getElementById("email-in");
      card?.scrollIntoView({ block: "start" });
      card?.focus({ preventScroll: true });
      if (card && document.activeElement === card) discardHeadingFocus();
    }
  }, [hash, address.isSuccess, discardHeadingFocus]);

  // Capture at the tap, before mutation dispatch can yield or the card can unmount.
  function capture<T>(value: T): SessionWrite<T> {
    return { value, userId, session: sessionIdentity() };
  }
  const sameSession = (write: SessionWrite<unknown>) =>
    mounted.current && write.session === sessionIdentity() && write.userId === userId;
  async function sendForSession<T, R>(write: SessionWrite<T>, send: (value: T) => Promise<R>) {
    if (!sameSession(write)) throw new Error("Session changed.");
    const data = await send(write.value);
    // Drop late payloads before TanStack can retain them in its mutation cache, too.
    if (!sameSession(write)) throw new Error("Session changed.");
    return data;
  }
  const writeError = (error: unknown, write: SessionWrite<unknown>) => {
    if (sameSession(write)) showError(error);
  };

  const addressKey = ["inbound-address", userId];
  const update = useMutation({
    mutationFn: (write: SessionWrite<Schemas["InboundAddressAction"]>) =>
      sendForSession(write, api.updateInboundAddress),
    onMutate: async () => { await qc.cancelQueries({ queryKey: addressKey }); },
    onSuccess: (data, write) => {
      if (!sameSession(write)) return;
      const current = qc.getQueryData<Schemas["InboundAddressOut"]>(addressKey)?.processor_policy;
      const receipt = write.value.processor_consent;
      // A response under an older displayed policy cannot republish its address.
      if (receipt && (receipt.version !== current?.version || receipt.fingerprint !== current?.fingerprint)) {
        void qc.invalidateQueries({ queryKey: addressKey });
        return;
      }
      qc.setQueryData(addressKey, data);
      void qc.invalidateQueries({ queryKey: ["trusted-senders", write.userId] });
      setAccepted(null);
      setConfirm(null);
    },
    onError: (error, write) => {
      if (!sameSession(write)) return;
      setAccepted(null);
      setConfirm(null);
      // 409 and a lost answer both retire local authority. Recover by GET, never replay rotate.
      // Reset cancels reads started during the write before clearing data and fetching again.
      // ↔ Android/iOS EmailInSettings: replacing the read task retires its pending result.
      void qc.resetQueries({ queryKey: addressKey, exact: true });
      writeError(error, write);
    },
  });
  const busy = update.isPending;
  const enableBody = processorConsentAction("enable", accepted?.version ?? null,
    accepted?.fingerprint ?? null, null, setupAvailable, agreed, busy);
  function submit(body: Schemas["InboundAddressAction"] | null) {
    if (!body || busy) return;
    setPreviousId(address.data?.address_id ?? null);
    update.mutate(capture(body));
  }
  const add = useMutation({
    mutationFn: (write: SessionWrite<string>) => sendForSession(write, api.addTrustedSender),
    onSuccess: (data, write) => {
      if (!sameSession(write)) return;
      // A verified sign-in email is trusted at once; anything else waits on its link.
      toast.success(data.confirmed ? `Added ${write.value}` : `Confirmation sent to ${write.value}`);
      setNewSender("");
      void qc.invalidateQueries({ queryKey: ["trusted-senders", write.userId] });
    },
    onError: writeError,
  });
  const remove = useMutation({
    mutationFn: (write: SessionWrite<string>) => sendForSession(write, api.removeTrustedSender),
    onSuccess: (_data, write) => {
      if (!sameSession(write)) return;
      void qc.invalidateQueries({ queryKey: ["trusted-senders", write.userId] });
    },
    onError: writeError,
  });


  return (
    <div id="email-in" tabIndex={-1} role="group" aria-label="Email in" className="scroll-mt-28">
    <SectionCard label="Email in">
      <CardNote>
        Forward results, letters and appointment emails to your own address and they'll wait in
        your Inbox for you to file.
      </CardNote>

      {address.isPending ? (
        <Spinner className="size-4" />
      ) : address.isError ? (
        <LoadError variant="inline" title="Couldn't load your forwarding address."
          onRetry={() => void address.refetch()} retrying={address.isFetching} />
      ) : (
        <div className="space-y-4">
          {policy?.disclosure && <p className="text-xs text-muted-foreground">{policy.disclosure}</p>}
          {address.data?.attachments_scanned === false && <p className="text-xs text-muted-foreground">{ATTACHMENTS_UNSCANNED_NOTE}</p>}
          {policy?.privacy_url && safeAuthorizeUrl(policy.privacy_url) && <a className="text-sm font-medium text-primary hover:underline" href={safeAuthorizeUrl(policy.privacy_url)!}
            target="_blank" rel="noreferrer">Email-processing policy</a>}
          {!setupAvailable ? (
            <>
              <CardNote>{EMAIL_IN_UNAVAILABLE_NOTE}</CardNote>
              <Button variant="outline" disabled={busy || address.isFetching} onClick={() => void address.refetch()}>Retry</Button>
            </>
          ) : !enabled ? (
            <>
              <CardNote>{address.data?.address_id ? EMAIL_IN_PAUSED_NOTE : EMAIL_IN_SETUP_OFF_NOTE}</CardNote>
              {dismissed ? <Button variant="outline" onClick={() => setDismissed(false)}>Review email-processing policy</Button> : (
                <div className="space-y-3">
                  <label className="flex items-start gap-3 text-sm">
                    <input type="checkbox" className="mt-1 size-4 shrink-0" checked={agreed} disabled={busy}
                      onChange={(e) => setAccepted(e.target.checked && policy ? { version: policy.version, fingerprint: policy.fingerprint } : null)} />
                    <span>{policy?.processor === "postmark" && policy.processing_region === "us" ? EMAIL_IN_CONSENT_LABEL : EMAIL_IN_SELF_HOSTED_CONSENT_LABEL}</span>
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <Button disabled={!enableBody} onClick={() => submit(enableBody)}>{EMAIL_IN_ENABLE_LABEL}</Button>
                    <Button variant="ghost" disabled={busy} onClick={() => { setAccepted(null); setDismissed(true); }}>{EMAIL_IN_NOT_NOW}</Button>
                  </div>
                </div>
              )}
            </>
          ) : (
            <>
              {previousId && address.data?.address_id !== previousId && <p role="status">{EMAIL_IN_FORWARDING_CHANGED_NOTE}</p>}
              {address.data?.address && <CopyRow label="Your address" value={address.data.address} />}
              <Button variant="outline" size="sm" disabled={busy || add.isPending || remove.isPending}
                onClick={() => setConfirm(processorConsentAction("rotate", policy?.version ?? null, policy?.fingerprint ?? null,
                  address.data?.address_id ?? null, setupAvailable, true, busy))}>Get a new address</Button>
            </>
          )}
          {address.data?.address_id && <Button variant="ghost" size="sm" disabled={busy || add.isPending || remove.isPending}
            onClick={() => setConfirm({ action: "disable" })}>Turn off</Button>}
          <p className="text-xs text-muted-foreground">Add #private to the subject to keep an email private — we won't read it.</p>
        </div>
      )}
      <div className="flex flex-wrap gap-3">
        <Link to="/help/email-in" className="text-sm font-medium text-primary hover:underline">How to forward</Link>
        {showInboxLink && <Link to="/inbox" className="text-sm font-medium text-primary hover:underline">Open Inbox</Link>}
      </div>

      <section aria-labelledby="trusted-senders-title" className="border-t border-border pt-4">
        <h3 id="trusted-senders-title" className="text-sm font-semibold">
          Trusted senders
        </h3>
        <p className="mb-2 mt-0.5 text-xs text-muted-foreground">
          {EMAIL_IN_SENDERS_NOTE}
        </p>
        {senders.isPending ? (
          <Spinner className="size-4" />
        ) : senders.isError ? (
          <LoadError
            variant="inline"
            title="Couldn't load your trusted senders."
            onRetry={() => void senders.refetch()}
            retrying={senders.isFetching}
          />
        ) : (
          <ul className="divide-y divide-border">
            {(senders.data ?? []).map((s) => {
              const chip = senderChip(s);
              return (
                <li key={s.id} className="flex flex-wrap items-start gap-2 py-2">
                  <div className="min-w-0 flex-1 text-sm"><span className="break-all">{s.address}</span>
                    <p className="text-xs text-muted-foreground">{trustedSenderExplanation(s.origin, s.confirmed, s.address)}</p>
                  </div>
                  <StatusPill className={chip.className}>{chip.label}</StatusPill>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Remove ${s.address}`}
                    disabled={remove.isPending || update.isPending}
                    onClick={() => remove.mutate(capture(s.id))}
                  >
                    Remove
                  </Button>
                </li>
              );
            })}
          </ul>
        )}
        {enabled && <form
          className="mt-2 flex items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            const addr = newSender.trim().toLowerCase();
            if (addr) add.mutate(capture(addr));
          }}
        >
          <div className="min-w-0 flex-1">
            <Field label="Email address" htmlFor="trusted-sender-new">
              <Input
                id="trusted-sender-new"
                type="email"
                required
                value={newSender}
                onChange={(e) => setNewSender(e.target.value)}
              />
            </Field>
          </div>
          <Button type="submit" disabled={add.isPending || update.isPending}>
            Add
          </Button>
        </form>}
      </section>

      <ConfirmDialog
        open={confirm?.action === "rotate"}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Get a new address?"
        description="Your current address will stop working straight away."
        confirmLabel="Get a new address"
        loading={update.isPending}
        onConfirm={() => submit(confirm)}
      />
      <ConfirmDialog
        open={confirm?.action === "disable"}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Turn off email in?"
        description="Emails sent to your address will be ignored until you turn it back on."
        confirmLabel="Turn off"
        destructive
        loading={update.isPending}
        onConfirm={() => submit(confirm)}
      />
    </SectionCard></div>
  );
}
