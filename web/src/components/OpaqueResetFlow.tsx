import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { NewPasswordField } from "@/components/NewPasswordField";
import { passwordResetError } from "@/components/PasswordResetOutcome";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError, NetworkError } from "@/lib/api";
import {
  newPasswordLengthError,
  recoverFamilyBundleFromPhrase,
  startOpaqueReset,
  type OpaqueResetCeremony,
  type ResetAuthority,
  type ResetFamily,
} from "@/lib/opaqueAccount";
import { RECOVERY_ESCROW_COPY, recoveryEscrowOffered, recoveryEscrowRefusal } from "@/lib/recoveryEscrow";
import { RecoveryStartUnconfirmed, RecoveryStorageUnavailable, startRecoveryEscrow } from "@/lib/recoveryEscrowDevice";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { outcomeUnknown } from "@/lib/writeOutcome";

export const RESET_PHRASE_HINT = "The 24 words you saved when this family's records were set up, separated by spaces.";
export const RESET_SOLE_HOLDER_NOTE =
  "You are the only person who can open this family's records, so resetting your password needs your recovery phrase.";
export const RESET_OPTIONAL_PHRASE_NOTE =
  "Without your recovery phrase you can still reset your password. You will then wait for another owner to share access to this family's records.";
export const RESET_MEMBER_NOTE =
  "After the reset, a family owner shares access to the records with you again. Until they do, you can sign in but the records stay closed.";
export const RESET_NO_PHRASE_TITLE = "I don't have my recovery phrase";
/** The next action after a refusal on the first step: a spent or expired link only works again
 *  as a new one, so the way forward is always named. */
export const RESET_NEW_LINK = "Request a new reset link";
export const RESET_HELD_NOTE =
  "Your new password does not take effect straight away. We email you, and it starts working after a waiting period, unless you cancel it.";
/** The server's reset_unavailable says "reset link"; with only a phrase there is no link. */
export const RESET_PHRASE_UNAVAILABLE = "That email and recovery phrase don't match an account.";
export const RESET_NOW_NOTE =
  "Your new password takes effect straight away. Every device is signed out, and we email you to say so.";
export const RESET_PHRASE_SENT_NOTE =
  "Your new password is used on this device only. Your recovery phrase is checked by the server once and is not kept.";
export const RESET_NO_PHRASE_BODY =
  "Without the phrase, the only way back into records that nobody else can open is the 72-hour recovery. Nothing has been changed: your current password and your records are as they were.";

/** A lost answer to a reset by link: it is only staged, so the new password does not work yet. */
export const RESET_OUTCOME_UNKNOWN =
  "We couldn't confirm the reset. It may already be waiting: check your email for the date it takes effect. Until then your current password works. If no email arrives, request a new link.";
/** A lost answer to the first step, which changes nothing. */
export const RESET_NO_ANSWER = "DossierMD didn't answer. Nothing was changed. Try again.";

const PHRASE_CLASS =
  "flex w-full rounded-xl border border-input bg-card px-3 py-2 text-sm shadow-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

function refusalMessage(err: unknown, unknown = RESET_NO_ANSWER): string {
  if (err instanceof ApiError) {
    const detail = err.detail as { code?: unknown; message?: unknown } | undefined;
    // The server's own sentence for its typed refusals (reset_unavailable, recovery_key_required,
    // possession_proof_invalid, stale_credential_version); a status-0 error was built here.
    if (typeof detail?.message === "string" && detail.message) return detail.message;
    if (err.status === 0) return err.message;
  } else if (err instanceof Error && !("status" in err) && !(err instanceof NetworkError)) {
    return err.message;
  }
  return outcomeUnknown(err) ? unknown : passwordResetError(err);
}

/**
 * Password reset for a login whose password is never sent to the server
 * (`lib/opaqueAccount.ts` `startOpaqueReset`). Two steps in one tab: the email and new password
 * start the reset and build a new set of login keys here; then each family's key is recovered
 * with its recovery phrase and wrapped to the new keys. A reset link only STAGES the change: it
 * takes effect after the hold shown at the end, and can be cancelled until then. With the
 * recovery phrase as the authority (no inbox) the first step asks for it too, the second step
 * is shown only when another family needs its own phrase, and the reset applies at once. The outcome is
 * the page's to show (`onComplete`), inside its own layout.
 */
export function OpaqueResetFlow({ authority, retryScope, onComplete }: {
  /** The reset link's token (or a released recovery's grant), read when the reset starts; or
   *  "phrase": no inbox, the first step asks for the recovery phrase and that is the authority. */
  authority: (() => Promise<ResetAuthority>) | "phrase";
  retryScope: string;
  /** The reset finished: `held` is when a staged change takes effect, or null when it already has. */
  onComplete: (held: string | null) => void;
}) {
  const byPhrase = authority === "phrase";
  const [email, setEmail] = useState("");
  const [startPhrase, setStartPhrase] = useState("");
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string>();
  const [ceremony, setCeremony] = useState<OpaqueResetCeremony | null>(null);
  const [phrases, setPhrases] = useState<Record<string, string>>({});
  const [noPhrase, setNoPhrase] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [escrowError, setEscrowError] = useState<{ message: string; newLink: boolean } | null>(null);
  // Whether this server runs the 72-hour recovery (public vault-epoch). Unknown (still loading, or
  // unreadable) does not hide the offer: a server without it refuses the start with its own code.
  const [escrowServer, setEscrowServer] = useState<boolean | null>(null);
  const navigate = useNavigate();
  const retry = useAuthRetry(retryScope);
  const live = useRef<OpaqueResetCeremony | null>(null);
  live.current = ceremony;
  // Leaving the page ends the reset: the keys built for it are wiped, never kept.
  useEffect(() => () => live.current?.discard(), []);

  useEffect(() => {
    if (!noPhrase || escrowServer !== null) return;
    let live = true;
    api.vaultEpoch().then((epoch) => { if (live) setEscrowServer(epoch.recovery_escrow_enabled); }, () => undefined);
    return () => { live = false; };
  }, [noPhrase, escrowServer]);

  const restart = (message: string | null) => {
    live.current?.discard();
    setCeremony(null);
    setPhrases({});
    setNoPhrase(false);
    setEscrowError(null);
    setError(message);
  };

  /** Start the 72-hour recovery with this reset link instead: the reset built here is discarded
   *  (nothing of it was sent), and the request continues on `/recovery`. */
  const startEscrow = async () => {
    if (!ceremony || busy || !retry.canRetry("escrow") || authority === "phrase") return;
    setBusy(true);
    setEscrowError(null);
    try {
      const link = await authority();
      if (!("reset_token" in link)) throw new Error(RECOVERY_ESCROW_COPY.error_refused);
      await startRecoveryEscrow({ email, resetToken: link.reset_token });
      retry.clear("escrow");
      ceremony.discard();
      setCeremony(null);
      navigate("/recovery");
    } catch (err) {
      if (err instanceof RecoveryStartUnconfirmed) {
        // The server may have opened a hold: say so, keep the device key, and offer a new link.
        retry.record("escrow", err.cause);
        setEscrowError({ message: err.message, newLink: true });
        return;
      }
      if (retry.record("escrow", err)) return;
      const refusal = err instanceof ApiError ? recoveryEscrowRefusal(err.status, err.detail) : null;
      if (refusal) setEscrowError({ message: refusal.message, newLink: refusal.outcome === "new_link" });
      else if (err instanceof RecoveryStorageUnavailable) setEscrowError({ message: err.message, newLink: false });
      else setEscrowError({ message: refusalMessage(err), newLink: false });
    } finally {
      setBusy(false);
    }
  };

  const begin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry("start")) return;
    const short = newPasswordLengthError(password);
    if (short) { setPasswordError(short); return; }
    setBusy(true);
    setError(null);
    setPasswordError(undefined);
    try {
      const phrase = startPhrase.trim();
      const next = await startOpaqueReset({
        email,
        authority: authority === "phrase" ? { recovery_phrase: phrase } : await authority(),
        newPassword: password,
      });
      retry.clear("start");
      // The new credential is built; the password is not needed again and is not kept.
      setPassword("");
      setStartPhrase("");
      if (authority !== "phrase") {
        setCeremony(next);
        return;
      }
      // The phrase opens the family it was issued for (and any other it also wraps): fill it in
      // there. The next step still shows, so the owner can add another family's phrase and reads
      // that the reset applies at once before choosing to finish.
      const filled: Record<string, string> = {};
      for (const family of next.families.filter((f) => !!f.recovery_wrapped)) {
        try {
          (await recoverFamilyBundleFromPhrase(family, phrase)).fill(0);
          filled[family.family_id] = phrase;
        } catch {
          /* another family's phrase */
        }
      }
      setPhrases(filled);
      setCeremony(next);
      live.current = next;
    } catch (err) {
      if (!retry.record("start", err)) {
        const code = err instanceof ApiError ? (err.detail as { code?: unknown } | undefined)?.code : undefined;
        setError(authority === "phrase" && code === "reset_unavailable" ? RESET_PHRASE_UNAVAILABLE : refusalMessage(err));
      }
    } finally {
      setBusy(false);
    }
  };

  /** Recover each family's key with its phrase and finish. Throws for the caller to show. */
  const complete = async (current: OpaqueResetCeremony, typed: Record<string, string>) => {
    const bundles = new Map<string, Uint8Array>();
    try {
      for (const family of current.families) {
        const phrase = typed[family.family_id]?.trim();
        if (!phrase) continue;
        bundles.set(family.family_id, await recoverFamilyBundleFromPhrase(family, phrase));
      }
      const out = await current.finish(bundles);
      retry.clear("finish");
      setPhrases({});
      setCeremony(null);
      onComplete(out.held ? out.release_at ?? null : null);
    } finally {
      for (const bundle of bundles.values()) bundle.fill(0);
    }
  };

  const finishFailed = (err: unknown) => {
    if (retry.record("finish", err)) return;
    const message = refusalMessage(err, byPhrase ? passwordResetError(err, true) : RESET_OUTCOME_UNKNOWN);
    const code = err instanceof ApiError ? (err.detail as { code?: unknown } | undefined)?.code : undefined;
    // A reset that can no longer finish goes back to the first step with the reason.
    if (code === "stale_credential_version" || code === "reset_unavailable") restart(message);
    else setError(message);
  };

  const finish = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ceremony || busy || !retry.canRetry("finish")) return;
    setBusy(true);
    setError(null);
    try {
      await complete(ceremony, phrases);
    } catch (err) {
      finishFailed(err);
    } finally {
      setBusy(false);
    }
  };

  if (!ceremony) {
    return (
      <Card>
        <CardContent className="pt-5">
          <form onSubmit={begin} className="space-y-4">
            <Field label="Email" htmlFor="orp-email" hint="The email address you sign in with.">
              <Input id="orp-email" type="email" autoComplete="email" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />
            </Field>
            {byPhrase && (
              <Field label="Recovery phrase" htmlFor="orp-start-phrase" hint={RESET_PHRASE_HINT}>
                <textarea
                  id="orp-start-phrase"
                  rows={3}
                  autoComplete="off"
                  spellCheck={false}
                  required
                  className={PHRASE_CLASS}
                  value={startPhrase}
                  onChange={(e) => setStartPhrase(e.target.value)}
                />
              </Field>
            )}
            <NewPasswordField id="orp-pass" label="New password" value={password}
              onChange={(e) => { setPassword(e.target.value); setPasswordError(undefined); }} error={passwordError} />
            <p className="text-sm text-muted-foreground">
              {byPhrase ? RESET_PHRASE_SENT_NOTE : "Your new password is used on this device only. It is not sent to us."}
            </p>
            <FormError message={retry.message("start") ?? error} />
            <Button type="submit" className="w-full" disabled={busy || !retry.canRetry("start")}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              {retry.label("start", "Continue")}
            </Button>
            {error && !byPhrase && (
              <p className="text-sm text-muted-foreground">
                If this link no longer works:{" "}
                <Link to="/forgot" className="font-medium text-primary hover:underline">{RESET_NEW_LINK}</Link>
              </p>
            )}
          </form>
        </CardContent>
      </Card>
    );
  }

  const owned = ceremony.families.filter((f) => !!f.recovery_wrapped);
  const soleWithoutPhrase = ceremony.families.some((f) => f.sole_key_holder && !phrases[f.family_id]?.trim());
  const escrowOffered = recoveryEscrowOffered(escrowServer !== false, ceremony.families);
  const waiting = ceremony.families.filter((f) => !f.recovery_wrapped);
  const label = (family: ResetFamily) =>
    owned.length > 1 ? `Recovery phrase (family ${owned.indexOf(family) + 1} of ${owned.length})` : "Recovery phrase";

  return (
    <Card>
      <CardContent className="pt-5">
        <form onSubmit={finish} className="space-y-4">
          {owned.map((family) => (
            <div key={family.family_id} className="space-y-2">
              <p className="text-sm text-muted-foreground">
                {family.sole_key_holder ? RESET_SOLE_HOLDER_NOTE : RESET_OPTIONAL_PHRASE_NOTE}
              </p>
              <Field label={label(family)} htmlFor={`orp-phrase-${family.family_id}`} hint={RESET_PHRASE_HINT}>
                <textarea
                  id={`orp-phrase-${family.family_id}`}
                  rows={3}
                  autoComplete="off"
                  spellCheck={false}
                  required={family.sole_key_holder}
                  className={PHRASE_CLASS}
                  value={phrases[family.family_id] ?? ""}
                  onChange={(e) => setPhrases((p) => ({ ...p, [family.family_id]: e.target.value }))}
                />
              </Field>
            </div>
          ))}
          {waiting.length > 0 && <p className="text-sm text-muted-foreground">{RESET_MEMBER_NOTE}</p>}
          <p className="text-sm text-muted-foreground">{byPhrase ? RESET_NOW_NOTE : RESET_HELD_NOTE}</p>
          <FormError message={retry.message("finish") ?? error} />
          <Button type="submit" className="w-full" disabled={busy || !retry.canRetry("finish") || soleWithoutPhrase}>
            {busy && <Spinner className="size-4 text-primary-foreground" />}
            {retry.label("finish", "Reset my password")}
          </Button>
          {!byPhrase && owned.some((f) => f.sole_key_holder || f.recovery_escrow) && (
            <Button type="button" variant="link" disabled={busy} aria-expanded={noPhrase} onClick={() => setNoPhrase((v) => !v)}>
              {RESET_NO_PHRASE_TITLE}
            </Button>
          )}
          {noPhrase && (
            <div role="status" className="space-y-2 rounded-lg border bg-muted/50 p-3 text-sm text-muted-foreground">
              <p>{RESET_NO_PHRASE_BODY}</p>
              {escrowOffered ? (
                <div data-testid="recovery.start" className="space-y-2">
                  <p className="font-medium text-foreground">{RECOVERY_ESCROW_COPY.start_title}</p>
                  <p>{RECOVERY_ESCROW_COPY.entry_body}</p>
                  <ul className="list-disc space-y-1 pl-5">
                    {RECOVERY_ESCROW_COPY.start_points.map((point) => <li key={point}>{point}</li>)}
                  </ul>
                  <FormError message={retry.message("escrow") ?? escrowError?.message ?? null} />
                  {escrowError?.newLink && (
                    <p><Link to="/forgot" className="font-medium text-primary hover:underline">{RESET_NEW_LINK}</Link></p>
                  )}
                  <Button type="button" variant="outline" disabled={busy || !retry.canRetry("escrow")} onClick={() => void startEscrow()}>
                    {busy && <Spinner className="size-4" />}
                    {retry.label("escrow", RECOVERY_ESCROW_COPY.start_button)}
                  </Button>
                </div>
              ) : (
                <p>{RECOVERY_ESCROW_COPY.start_unavailable}</p>
              )}
              <p className="flex flex-wrap gap-x-4 gap-y-1">
                <Link to="/login" className="font-medium text-primary hover:underline">Sign in with your current password</Link>
                <Link to="/help/recovery-and-access" className="font-medium text-primary hover:underline">{RECOVERY_ESCROW_COPY.help_link}</Link>
              </p>
            </div>
          )}
          <Button type="button" variant="ghost" disabled={busy} onClick={() => restart(null)}>Start again</Button>
        </form>
      </CardContent>
    </Card>
  );
}
