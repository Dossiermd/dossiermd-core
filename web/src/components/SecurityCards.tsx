import { OwnerCodeFields } from "./OwnerCodeFields";
import { useReauthOwner } from "@/lib/useOwnerAdmission";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import QRCode from "qrcode";
import { useContext, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Disclosure } from "@/components/ui/disclosure";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { CardNote, SectionCard } from "@/components/ui/section";
import { WriteGate } from "@/components/WriteGate";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NewPasswordField } from "@/components/NewPasswordField";
import { reauthFactorMessage, RESET_HOLD_PROOF_REQUIRED } from "@/lib/authMessages";
import { ACCOUNT_KIND_UNREADABLE, changeOpaquePassword, checkRecoveryPhrase, newPasswordLengthError, opaqueEmailChangeFields, PasswordProofRefusal } from "@/lib/opaqueAccount";
import { RecentAuthDialog } from "@/components/RecentAuthDialog";
import { REAUTH_PASSKEY_NOTE, reauthErrorMessage, SecondFactorFields, useSecondFactor } from "@/components/ReauthFields";
import { RECENT_AUTH_CANCELLED, RECENT_AUTH_PASSKEY_UNAVAILABLE } from "@/lib/recentAuth";
import { reauthPasskeyProof, usePasswordProof, usePasswordProofOmitting, useReauthPasskey } from "@/lib/useReauthPasskey";
import { CurrentPasswordFields } from "@/components/CurrentPasswordFields";
import { RecoveryReveal } from "@/components/RecoveryReveal";
import { EmailCodeStep } from "@/components/EmailCodeStep";
import { api, ApiError, isApiTokenExpired, sessionIdentity } from "@/lib/api";
import {
  b64uDecode,
  b64uEncode,
  generateClientSecretKey,
  opaqueClientFinishLogin,
  opaqueClientStartLogin,
  oprfBlind,
  sealTier1ToRecovery,
} from "@/lib/tnoCrypto";
import {
  VAULT_LOCKED_EVENT,
  buildSecretKeyRebind,
  ensureServerKeysPinned,
  getUnlockedTier1ForEscrow,
  parseSignedEpoch,
  unlockFromVaultKeys,
  verifyPinnedRecoveryKey,
} from "@/lib/vaultCustody";
import { deviceIpLine, deviceRowReference, deviceSoftwareLine } from "@/lib/deviceIdentity";
import { authRetryFromError } from "@/lib/authMessages";
import { SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE } from "@/lib/aiAssistants";
import { KEY_CHANGE_COPY, KEY_CHANGE_FLAG, pendingKeyChange, subscribeKeyChange } from "@/lib/familyKeyChange";
import { useFeatureFlags, useOperatorFlag, useOperatorFlagOff } from "@/lib/featureFlags";
import { canVerify, CANCEL_CHANGE_COPY, CANCEL_CHANGE_FAILED_COPY, CHANGE_CANCELLED_COPY, changeCodeSentCopy, emailBadge, PENDING_COPY, RESEND_COPY } from "@/lib/emailVerification";
import { readState, type ReadState } from "@/lib/readState";
import { securityActivityLabel } from "@/lib/securityActivity";
import { acknowledgeBody, afterAcknowledge, canFinish, recoveryStepFrom, recoveryStepNotShown, type RecoveryStep } from "@/lib/twoFactorRecovery";
import { RECOVERY_ACK_RETRY, RECOVERY_FINISH, RECOVERY_GET_NEW, RECOVERY_NOT_SHOWN, RECOVERY_REISSUE_WARNING, RECOVERY_REPLACED, RECOVERY_SAVED_LABEL, SECRET_KEY_SAVED, SECRET_KEY_UNCONFIRMED } from "@/lib/authMessages";
import { useUnitRole } from "@/lib/roles";
import { holdBanner, keysReleasedNotice, RECOVERY_ESCROW_COPY } from "@/lib/recoveryEscrow";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { formatDate, formatDateTime } from "@/lib/utils";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { AuthContext, useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Account-security cards — password, two-factor, passkeys and the encryption-key
 * explainer. One home: the Security page (reachable from the top-right account menu).
 * These were split out of Settings so security lives on its own dedicated page.
 */

/** A held password reset: the signed-in way to stop it. Cancelling needs
 *  the current password or a passkey made before the reset was requested, asked for
 *  in the canonical re-auth prompt. */
export function ResetHoldBanner() {
  useFormatPreferences();
  const { user, refreshUser } = useAuth();
  const { activeUnit } = useUnit();
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const owner = useReauthOwner(open ? "reset-hold" : "closed");
  const retry = useAuthRetry();
  const provePassword = usePasswordProofOmitting();
  const close = () => { owner.clear(); retry.clear("cancel"); setError(null); setOpen(false); };
  const cancel = useMutation({
    onMutate: () => { setError(null); return retry.record; },
    mutationFn: async (password: string | null) => {
      // Exactly one proof: the password, or a passkey assertion (begun under any own family).
      const familyId = activeUnit?.id ?? user?.units?.[0]?.id;
      if (password === null && !familyId) throw new Error(RESET_HOLD_PROOF_REQUIRED);
      // The mailed code goes with the step that waits: the password's proof, or the passkey's cancel.
      if (password !== null) return api.cancelResetHold(await provePassword(password, owner.take));
      return api.cancelResetHold({ ...await reauthPasskeyProof(familyId!), ...owner.take() });
    },
    onSuccess: ({ keys_released }) => {
      close();
      // `KeysReleasedNotice` stays on the page with the next step.
      if (keys_released) toast.warning(RECOVERY_ESCROW_COPY.cancelled_keys_released);
      else toast.success(kind === "reset" ? RECOVERY_ESCROW_COPY.cancelled_reset : RECOVERY_ESCROW_COPY.cancelled_recovery);
    },
    onError: (err, _password, recordRetry) => {
      if (recordRetry?.("cancel", err)) return;
      setError(resetHoldCancelMessage(err));
    },
    // Either way /me knows whether a hold is still waiting.
    onSettled: () => refreshUser(),
  });
  // An older server sends no kind: a release time alone is a reset hold.
  const kind = user?.reset_hold_kind ?? (user?.reset_hold_release_at ? "reset" : null);
  const banner = holdBanner(kind, user?.reset_hold_release_at ? formatDateTime(user.reset_hold_release_at) : null);
  if (!banner) return null;
  return (
    <div role="status" className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-destructive/40 bg-destructive/10 p-4 text-sm">
      <p className="min-w-0 flex-1">{banner.text}</p>
      <Button variant="outline" size="sm" disabled={cancel.isPending} onClick={() => { cancel.reset(); setError(null); setOpen(true); }}>
        {cancel.isPending && <Spinner decorative className="size-4" />}
        {banner.button}
      </Button>
      <RecentAuthDialog open={open} description={RESET_HOLD_PROOF_REQUIRED} factorRequired={false} busy={cancel.isPending}
        error={retry.message("cancel") ?? error} passwordDisabled={owner.busy || (!owner.ready && !retry.canRetry("cancel"))}
        passkeyDisabled={owner.busy || (!owner.ready && !retry.canRetry("cancel"))}
        ownerFields={<OwnerCodeFields owner={owner} disabled={cancel.isPending} />}
        onPassword={(password) => cancel.mutate(password)} onPasskey={() => cancel.mutate(null)}
        onCancel={() => { if (!cancel.isPending) close(); }} />
    </div>
  );
}

/** A 72-hour recovery gave a device this person's family keys. It stays until the keys change: no
 *  cancel, and no finished reset, takes the copy back. So it has no "dismiss". */
export function KeysReleasedNotice() {
  useFormatPreferences();
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const changeOff = useOperatorFlagOff(KEY_CHANGE_FLAG);
  return user?.keys_released?.map(({ family_id, released_at, can_change }) => (
    <p key={family_id} role="status" className="mb-4 rounded-xl border border-destructive/40 bg-destructive/10 p-4 text-sm">
      {keysReleasedNotice(formatDate(released_at), user.units.find((u) => u.id === family_id)?.name ?? "your family", family_id === activeUnit?.id, can_change, changeOff)}
    </p>
  ));
}

/** The reset-hold cancel's refusals: typed codes by `detail.code`, a wrong password, a ceremony
 *  that ended without an assertion, else DossierMD's own message. */
export function resetHoldCancelMessage(err: unknown): string {
  const name = (err as { name?: unknown } | null)?.name;
  if (name === "NotAllowedError" || name === "AbortError") return RECENT_AUTH_CANCELLED;
  if (name === "NotSupportedError" || name === "SecurityError") return RECENT_AUTH_PASSKEY_UNAVAILABLE;
  return reauthErrorMessage(err) ?? (err instanceof Error ? err.message : "Could not cancel the reset.");
}

export function PasswordCard() {
  const retry = useAuthRetry();
  const owner = useReauthOwner();
  const user = useContext(AuthContext)?.user;
  const email = user?.email;
  // A passkey-only account confirms a password change with its passkey too.
  const twofa = useQuery({ queryKey: ["2fa-status"], queryFn: () => api.twofaStatus(), enabled: !!user?.mfa_enrolled });
  const passkeyReauth = useReauthPasskey(twofa.data?.enabled);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [passwordError, setPasswordError] = useState<string>();

  const mutation = useMutation({
    onMutate: () => retry.record,
    mutationFn: async () => {
      // The change is an exchange in this browser (the keys are wrapped again here); neither
      // password leaves it.
      if (!email) throw new PasswordProofRefusal(ACCOUNT_KIND_UNREADABLE);
      // The exchange proves the password; the enrolled factor rides the finish.
      const factor = owner.takeFactor();
      // The passkey comes first, so a cancelled prompt leaves the mailed code unspent. A restart
      // (the credential changed underneath) asks for a new one: an assertion is good once.
      let passkey: Awaited<ReturnType<typeof passkeyReauth.proof>> | undefined = await passkeyReauth.proof();
      return changeOpaquePassword({
        email, currentPassword: current, newPassword: next, admission: owner.take,
        secondFactor: async () => {
          const proof = passkey ?? await passkeyReauth.proof();
          passkey = undefined;
          return { ...factor, ...proof };
        },
      });
    },
    onSuccess: () => {
      retry.clear("password");
      owner.clear();
      toast.success("Password changed");
      setCurrent("");
      setNext("");
      setConfirm("");
    },
    onError: (err, _variables, recordRetry) => {
      if (recordRetry?.("password", err)) return;
      passkeyReauth.learn(err);
      const ceremony = err instanceof ApiError ? reauthFactorMessage(err) : reauthErrorMessage(err);
      if (ceremony) { toast.error(ceremony); return; }
      toast.error(
        outcomeUnknown(err)
          ? "We couldn't confirm the change. If you get signed out, sign in with your new password; otherwise try again."
          : err.message,
      );
    },
  });

  const mismatch = confirm.length > 0 && next !== confirm;

  return (
    <SectionCard label="Password">
      <CardNote>Change the password you use to sign in.</CardNote>
      <form
        className="max-w-sm space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (mutation.isPending || (owner.busy || !owner.ready && !retry.canRetry("password")) || next !== confirm) return;
          const short = newPasswordLengthError(next);
          setPasswordError(short ?? undefined);
          if (!short) mutation.mutate();
        }}
      >
        <Field label="Current password" htmlFor="cur-pw">
          <Input
            id="cur-pw"
            type="password"
            autoComplete="current-password"
            required
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
          />
        </Field>
        <NewPasswordField id="new-pw" label="New password" value={next}
          onChange={(e) => { setNext(e.target.value); setPasswordError(undefined); }}
          error={passwordError} />
        <Field
          label="Confirm new password"
          htmlFor="confirm-pw"
          error={mismatch ? "Passwords don’t match." : undefined}
        >
          <Input
            id="confirm-pw"
            type="password"
            autoComplete="new-password"
            required
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
          />
        </Field>
        <OwnerCodeFields owner={owner} disabled={mutation.isPending} factorInput />
        {passkeyReauth.needed && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
        <FormError message={retry.message("password")} />
        <Button type="submit" disabled={mutation.isPending || (owner.busy || !owner.ready && !retry.canRetry("password")) || mismatch || !next}>
          {mutation.isPending && <Spinner className="size-4 text-primary-foreground" />}
          {retry.label("password", "Change password")}
        </Button>
      </form>
    </SectionCard>
  );
}

export function EmailCard() {
  const retry = useAuthRetry();
  const owner = useReauthOwner();
  const { user, logout, refreshUser } = useAuth();
  // A passkey-only account confirms an email change with its passkey too.
  const twofa = useQuery({ queryKey: ["2fa-status"], queryFn: () => api.twofaStatus(), enabled: !!user?.mfa_enrolled });
  const passkeyReauth = useReauthPasskey(twofa.data?.enabled);
  const qc = useQueryClient();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [step, setStep] = useState<{ purpose: "verify" | "change"; email: string } | null>(null);
  const badge = user ? emailBadge(user.email_status) : null;
  const pendingEmail = user?.pending_email;
  // Changing the email signs this browser out, which deletes a new recovery phrase not saved yet.
  const unsavedPhrase = useSyncExternalStore(subscribeKeyChange, pendingKeyChange);

  useEffect(() => {
    setStep((current) => {
      if (!current) return null;
      if (pendingEmail) return { purpose: "change", email: pendingEmail };
      return current.purpose === "verify" && user?.email
        ? { purpose: "verify", email: user.email }
        : null;
    });
  }, [pendingEmail, user?.email]);

  const refreshEmail = async () => {
    await refreshUser();
    await qc.invalidateQueries({ queryKey: ["me"] });
  };

  const signOut = (message: string) => {
    toast.success(message);
    // Changing the sign-in email bumps token_version, invalidating every session
    // (including this one), so sign out and send the user to log in afresh. Through logout(),
    // not a bare clearTokens(): a sign-out the user caused is not announced as one that
    // happened to them.
    logout();
    window.location.assign("/login");
  };

  const mutation = useMutation({
    onMutate: () => retry.record,
    mutationFn: async () => {
      // The password is proven and the login record rebuilt under the new address here; the
      // password stays on this device.
      // In the form the server stores (NFC): a rebuilt login record is bound to these exact bytes.
      const newEmail = email.trim().normalize("NFC");
      if (!user?.email) throw new PasswordProofRefusal(ACCOUNT_KIND_UNREADABLE);
      const passkey = await passkeyReauth.proof();
      // Read before the proof, whose start hides this field: a refused proof must not keep an old code.
      const factor = owner.takeFactor();
      const rebind = await opaqueEmailChangeFields({ email: user.email, newEmail, password, admission: owner.take });
      return api.changeEmail(newEmail, "", { ...factor, ...passkey, ...rebind });
    },
    onSuccess: async (result) => {
      retry.clear("change");
      if (result === undefined) signOut("Email changed — sign in with your new address.");
      else {
        owner.clear();
        setPassword("");
        setStep({ purpose: "change", email: result.pending_email });
        await refreshEmail();
      }
    },
    onError: (err, _variables, recordRetry) => {
      if (err instanceof PasswordProofRefusal) {
        setPassword("");
        toast.error(err.message);
        return;
      }
      if (recordRetry?.("change", err)) return;
      passkeyReauth.learn(err);
      // A passkey ceremony that ended without an assertion sent nothing; say why.
      toast.error(err instanceof ApiError ? err.message : reauthErrorMessage(err) ?? "Could not change email.");
    },
  });

  const verify = useMutation({
    onMutate: () => retry.record,
    mutationFn: () => api.startEmailVerify(),
    onSuccess: async () => {
      retry.clear("verify");
      if (user) setStep({ purpose: "verify", email: user.email });
      await refreshEmail();
    },
    onError: (err, _variables, recordRetry) => { if (!recordRetry?.("verify", err)) toast.error(err instanceof ApiError ? err.message : "Could not start email verification."); },
  });

  const resend = useMutation({
    onMutate: () => retry.record,
    mutationFn: () => api.resendEmailCode(),
    onSuccess: async () => {
      retry.clear("resend");
      toast.success("Sent.");
      await refreshEmail();
    },
    onError: (err, _variables, recordRetry) => { if (!recordRetry?.("resend", err)) toast.error(err instanceof ApiError ? err.message : "Could not resend email code."); },
  });

  const cancelChange = useMutation({
    onMutate: () => retry.record,
    mutationFn: () => api.cancelEmailChange(),
    onSuccess: async () => {
      retry.clear("cancel");
      toast.success(CHANGE_CANCELLED_COPY);
      await refreshEmail();
    },
    onError: (err, _variables, recordRetry) => { if (!recordRetry?.("cancel", err)) toast.error(err instanceof ApiError ? err.message : CANCEL_CHANGE_FAILED_COPY); },
  });
  const busy = mutation.isPending || verify.isPending || resend.isPending || cancelChange.isPending;

  return (
    <SectionCard label="Email address">
      <CardNote>
        The email you sign in with
        {user?.email ? (
          <>
            {" "}
            — currently <span className="font-medium text-foreground">{user.email}</span>
            {badge && (
              <>
                {" "}
                <Badge variant={user.email_status === "verified" ? "success" : "warning"}>{badge}</Badge>
              </>
            )}
          </>
        ) : null}
        . Changing it signs you out of every device; sign back in with the new address. We'll email
        both your old and new addresses to confirm.
      </CardNote>
      {unsavedPhrase && <p className="mb-4 text-sm text-destructive">{KEY_CHANGE_COPY.sign_out}</p>}
      {step ? (
        <div className="max-w-sm">
          <EmailCodeStep
            key={`${step.purpose}:${step.email}`}
            email={step.email}
            onBack={() => { setStep(null); void refreshEmail(); }}
            backLabel={step.purpose === "verify" ? "Back" : undefined}
            submitErrorCopy="Couldn't confirm the code. Try again."
            resendErrorCopy="Couldn't send a new code. Try again."
            sentCopy={
              step.purpose === "change"
                ? changeCodeSentCopy(step.email)
                : undefined
            }
            onSubmit={async (code) => {
              await api.confirmEmail(code);
              if (step.purpose === "change") signOut("Email changed — sign in with your new address.");
              else {
                await refreshEmail();
                setStep(null);
              }
            }}
            onResend={async () => {
              await api.resendEmailCode();
              await refreshEmail();
            }}
          />
        </div>
      ) : (
        <div className="space-y-4">
          <FormError message={retry.message("verify")} />
          {user && canVerify(user.email_status) && (
            <Button
              type="button"
              variant="outline"
              disabled={busy || !retry.canRetry("verify")}
              onClick={() => { if (retry.canRetry("verify")) verify.mutate(); }}
            >
              {verify.isPending && <Spinner className="size-4" />}
              {retry.label("verify", "Verify")}
            </Button>
          )}
          {pendingEmail && (
            <div className="space-y-2">
              <FormError message={retry.message("resend") ?? retry.message("cancel")} />
              <p className="text-sm text-muted-foreground">{PENDING_COPY}: {pendingEmail}</p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy}
                  onClick={() => setStep({ purpose: "change", email: pendingEmail })}
                >
                  Enter code
                </Button>
                <Button
                  type="button"
                  variant="link"
                  disabled={busy || !retry.canRetry("resend")}
                  onClick={() => { if (retry.canRetry("resend")) resend.mutate(); }}
                >
                  {retry.label("resend", RESEND_COPY)}
                </Button>
                <Button
                  type="button"
                  variant="link"
                  disabled={busy || !retry.canRetry("cancel")}
                  onClick={() => { if (retry.canRetry("cancel")) cancelChange.mutate(); }}
                >
                  {retry.label("cancel", CANCEL_CHANGE_COPY)}
                </Button>
              </div>
            </div>
          )}
          <form
            className="max-w-sm space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!busy && (!owner.busy && (owner.ready || retry.canRetry("change"))) && email.trim() && password) mutation.mutate();
            }}
          >
            <Field label="New email address" htmlFor="new-email">
              <Input
                id="new-email"
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </Field>
            <Field label="Current password" htmlFor="email-pw" hint="Required — proves it's you.">
              <Input
                id="email-pw"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
            <OwnerCodeFields owner={owner} disabled={busy} factorInput />
            {passkeyReauth.needed && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
            <FormError message={retry.message("change")} />
            <Button type="submit" disabled={busy || (owner.busy || !owner.ready && !retry.canRetry("change")) || !email.trim() || !password}>
              {mutation.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {retry.label("change", "Change email")}
            </Button>
          </form>
        </div>
      )}
    </SectionCard>
  );
}

function TotpQr({ uri }: { uri: string }) {
  const [src, setSrc] = useState<string>("");
  useEffect(() => {
    let alive = true;
    void QRCode.toDataURL(uri, { margin: 1, width: 200 }).then((d) => alive && setSrc(d));
    return () => {
      alive = false;
    };
  }, [uri]);
  if (!src) return null;
  return (
    <img
      src={src}
      alt="Two-factor QR code"
      className="rounded-md border bg-white p-2"
      width={180}
      height={180}
    />
  );
}

export function TwoFactorCard() {
  const retry = useAuthRetry();
  const owner = useReauthOwner();
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ["2fa-status"], queryFn: () => api.twofaStatus(), retry: false });
  const statusRead = readState(status);
  const [setup, setSetup] = useState<{ secret: string; uri: string } | null>(null);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  // ↔ Android ui/TwoFactorRecovery.kt ↔ iOS UI/TwoFactorRecovery.swift: the codes and their
  // generation live only here, after the replacement session published.
  const [recovery, setRecovery] = useState<RecoveryStep | null>(null);
  const [disableCode, setDisableCode] = useState("");
  const [reissueCode, setReissueCode] = useState("");
  const [enableUnknown, setEnableUnknown] = useState(false);
  const [enableProof, setEnableProof] = useState<ReadState<{ enabled: boolean }>>({ state: "pending" });
  const prove = usePasswordProof();

  // ↔ Android ui/Screens.kt TwoFactorSettings ↔ iOS Screens/TwoFactorSettings.swift: proof is one
  // four-second attempt, independent of the normal read and its cached status.
  const checkEnableStatus = async () => {
    setEnableProof({ state: "pending" });
    try {
      setEnableProof({ state: "known", value: await api.twofaStatus({ timeoutMs: 4_000 }) });
    } catch {
      setEnableProof({ state: "unavailable" });
    }
  };

  const begin = useMutation({
    onMutate: () => retry.record,
    mutationFn: async () => api.twofaSetup(await prove("current_password", password)),
    onSuccess: (s) => { retry.clear("setup"); setSetup(s); },
    onError: (e, _variables, recordRetry) => { if (!recordRetry?.("setup", e)) toast.error(outcomeUnknown(e) ? UNCONFIRMED_WRITE_MESSAGE : e.message); },
  });
  const enable = useMutation({
    onMutate: () => retry.record,
    mutationFn: async () => api.twofaEnable({ code: code.trim(), ...await prove("current_password", password, owner.take) }),
    onSuccess: (r) => {
      retry.clear("enable");
      setEnableUnknown(false);
      setRecovery(r ? recoveryStepFrom(r.recovery_codes, r.recovery_generation) : recoveryStepNotShown());
      setSetup(null);
      setCode("");
      setPassword("");
      qc.invalidateQueries({ queryKey: ["2fa-status"] });
      toast.success("Two-factor authentication enabled");
    },
    onError: async (e, _variables, recordRetry) => {
      if (recordRetry?.("enable", e)) return;
      if (outcomeUnknown(e)) {
        setEnableUnknown(true);
        await checkEnableStatus();
      } else toast.error(e instanceof ApiError && e.status === 422
        ? "Enter your current password and the 6-digit code from your app."
        : e.message);
    },
  });
  const disable = useMutation({
    onMutate: () => retry.record,
    mutationFn: async () => api.twofaDisable(disableCode.trim(), { ...await prove("current_password", password, owner.take) }),
    onSuccess: () => {
      retry.clear("disable");
      setDisableCode("");
      setPassword("");
      setRecovery(null);
      qc.invalidateQueries({ queryKey: ["2fa-status"] });
      toast.success("Two-factor authentication disabled");
    },
    onError: async (e, _variables, recordRetry) => {
      if (recordRetry?.("disable", e)) return;
      if (outcomeUnknown(e)) {
        toast.error(UNCONFIRMED_WRITE_MESSAGE);
        await status.refetch();
      } else toast.error(e instanceof ApiError && e.status === 422
        ? "Enter the 6-digit code from your app or a recovery code."
        : e.message);
    },
  });

  // "Get new recovery codes": a new, explicit mutation with fresh password + factor proof;
  // never a transport retry of an earlier enable.
  const reissue = useMutation({
    onMutate: () => retry.record,
    mutationFn: async () => api.twofaEnable({ code: reissueCode.trim(), ...await prove("current_password", password, owner.take) }),
    onSuccess: (r) => {
      retry.clear("reissue");
      setRecovery(r ? recoveryStepFrom(r.recovery_codes, r.recovery_generation) : recoveryStepNotShown());
      setReissueCode("");
      setPassword("");
      qc.invalidateQueries({ queryKey: ["2fa-status"] });
    },
    onError: (e, _variables, recordRetry) => {
      if (recordRetry?.("reissue", e)) return;
      toast.error(outcomeUnknown(e) ? UNCONFIRMED_WRITE_MESSAGE : e.message);
    },
  });
  const acknowledge = useMutation({
    mutationFn: async () => {
      const body = recovery && acknowledgeBody(recovery);
      if (!body) throw new Error(RECOVERY_ACK_RETRY);
      setRecovery((step) => step && { ...step, phase: "sending" });
      await api.twofaAcknowledge(body);
    },
    onSuccess: () => {
      setRecovery(null);
      qc.invalidateQueries({ queryKey: ["2fa-status"] });
    },
    onError: (e) => {
      const status = e instanceof ApiError ? e.status : 0;
      setRecovery((step) => step && afterAcknowledge(step, status));
      // Replaced codes mean the factor changed elsewhere: re-read it so Get new recovery codes shows.
      if (status === 409) qc.invalidateQueries({ queryKey: ["2fa-status"] });
    },
  });

  const enabled = enableUnknown
    ? enableProof.state === "known" ? enableProof.value.enabled : undefined
    : statusRead.state === "known" ? statusRead.value.enabled : undefined;

  return (
    <SectionCard label="Two-factor authentication">
      <CardNote>Require a one-time code from an authenticator app when you sign in.</CardNote>
      <div className="space-y-3">
        {enableUnknown && (
          <div role="alert" className="space-y-2 text-sm">
            <p>{UNCONFIRMED_WRITE_MESSAGE}</p>
            {/* ↔ Android ui/Screens.kt TwoFactorSettings ↔ iOS Screens/TwoFactorSettings.swift */}
            {enableProof.state !== "pending" && <p>{enableProof.state === "unavailable"
              ? "Two-factor status couldn't be checked. Connect to the internet and try again."
              : enabled
                ? "Two-factor authentication is on, but the recovery codes weren't received. Press Get recovery codes to replace them and see the codes that work."
                : "Two-factor authentication is off. Press Confirm & enable to try again."}</p>}
            {enableProof.state === "unavailable" && <Button variant="outline" onClick={() => void checkEnableStatus()}>Retry</Button>}
          </div>
        )}
        {!enableUnknown && statusRead.state === "unavailable" && (
          <div role="alert" className="space-y-2 text-sm">
            <p>Two-factor status couldn't be checked. Connect to the internet and try again.</p>
            <Button variant="outline" disabled={status.isFetching} onClick={() => void status.refetch()}>Retry</Button>
          </div>
        )}
        {recovery && recovery.phase === "replaced" && (
          <p role="alert" className="text-sm">{RECOVERY_REPLACED}</p>
        )}
        {recovery && recovery.phase === "not_shown" && (
          <p role="alert" className="text-sm">{RECOVERY_NOT_SHOWN}</p>
        )}
        {recovery && recovery.codes.length > 0 && (
          <div className="rounded-md border border-primary/40 bg-primary/5 p-3">
            <p className="text-sm font-medium">Save your recovery codes</p>
            <p className="mb-2 text-xs text-muted-foreground">
              Each works once if you lose your device. Store them somewhere safe — they won't be
              shown again.
            </p>
            <div className="grid grid-cols-2 gap-1 font-mono text-sm">
              {recovery.codes.map((c) => (
                <span key={c}>{c}</span>
              ))}
            </div>
            <label className="mt-2 flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={recovery.saved}
                disabled={recovery.phase === "sending"}
                onChange={(e) => setRecovery((step) => step && { ...step, saved: e.target.checked })}
              />
              {RECOVERY_SAVED_LABEL}
            </label>
            {recovery.phase === "retry" && <p role="alert" className="mt-1 text-sm">{RECOVERY_ACK_RETRY}</p>}
            <Button variant="outline" size="sm" className="mt-2" disabled={!canFinish(recovery) || acknowledge.isPending}
              onClick={() => { if (canFinish(recovery)) acknowledge.mutate(); }}>
              {RECOVERY_FINISH}
            </Button>
          </div>
        )}

        {!setup && statusRead.state === "pending" ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : enabled && !setup ? (
          <div className="max-w-sm space-y-2">
            <p className="text-sm">
              <span className="font-medium text-primary">On.</span> Codes are required at sign-in.
            </p>
            <Field label="Disable — enter a current code" htmlFor="dis-2fa">
              <Input id="dis-2fa" value={disableCode} onChange={(e) => setDisableCode(e.target.value)} />
            </Field>
            <OwnerCodeFields owner={owner} disabled={disable.isPending} />
            <Field label="Current password" htmlFor="disable-owner-password"><Input id="disable-owner-password" type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} /></Field>
            <FormError message={retry.message("disable")} />
            <Button variant="outline" disabled={disable.isPending || reissue.isPending || (owner.busy || !owner.ready && !retry.canRetry("disable")) || !disableCode.trim() || !password} onClick={() => { if (!owner.busy && password && (owner.ready || retry.canRetry("disable"))) disable.mutate(); }}>
              {retry.label("disable", "Disable")}
            </Button>
            {/* ↔ Android ui/Screens.kt TwoFactorSettings ↔ iOS Screens/TwoFactorSettings.swift */}
            <p className="pt-2 text-sm">{RECOVERY_REISSUE_WARNING}</p>
            <Field label="Code for new recovery codes" htmlFor="reissue-2fa">
              <Input id="reissue-2fa" inputMode="numeric" value={reissueCode} onChange={(e) => setReissueCode(e.target.value)} />
            </Field>
            <FormError message={retry.message("reissue")} />
            <Button variant="outline" disabled={reissue.isPending || disable.isPending || owner.busy || (!owner.ready && !retry.canRetry("reissue")) || !reissueCode.trim() || !password}
              onClick={() => { if (!owner.busy && password && (owner.ready || retry.canRetry("reissue"))) reissue.mutate(); }}>
              {retry.label("reissue", RECOVERY_GET_NEW)}
            </Button>
          </div>
        ) : setup ? (
          <div className="max-w-sm space-y-2">
            <p className="text-sm text-muted-foreground">
              Scan this with your authenticator app (Google Authenticator, Authy, 1Password…),
              then enter the 6-digit code to confirm.
            </p>
            <TotpQr uri={setup.uri} />
            <p className="text-xs text-muted-foreground">Or type the secret in manually:</p>
            <code className="block break-all rounded bg-muted px-2 py-1 font-mono text-sm">{setup.secret}</code>
            {/* Only the authenticator scheme: a server-supplied `javascript:` link must not render. */}
            {/^otpauth:\/\/totp\//i.test(setup.uri) && (
              <a href={setup.uri} className="text-xs text-primary underline">
                Open in authenticator app
              </a>
            )}
            <Field label="Code from app" htmlFor="en-2fa">
              <Input id="en-2fa" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} />
            </Field>
            <Field label="Current password" htmlFor="en-2fa-password">
              <Input id="en-2fa-password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <OwnerCodeFields owner={owner} disabled={enable.isPending} />
            <div className="flex gap-2">
              <Button disabled={enable.isPending || (owner.busy || !owner.ready && !retry.canRetry("enable")) || (enableUnknown && enableProof.state !== "known") || !code.trim() || !password} onClick={() => { if (!owner.busy && (owner.ready || retry.canRetry("enable"))) enable.mutate(); }}>
                {retry.label("enable", enableUnknown && enabled ? "Get recovery codes" : "Confirm & enable")}
              </Button>
              <Button variant="ghost" disabled={enable.isPending || enableUnknown} onClick={() => { owner.clear(); retry.clear("enable"); setSetup(null); setPassword(""); setCode(""); }}>
                Cancel
              </Button>
            </div>
            <FormError message={retry.message("enable")} />
          </div>
        ) : statusRead.state === "known" ? (
          <div className="max-w-sm space-y-2">
            <Field label="Current password" htmlFor="setup-2fa-password">
              <Input id="setup-2fa-password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <FormError message={retry.message("setup")} />
            <Button disabled={begin.isPending || !password || !retry.canRetry("setup")} onClick={() => { if (password && retry.canRetry("setup")) begin.mutate(); }}>
              {retry.label("setup", "Set up two-factor authentication")}
            </Button>
          </div>
        ) : null}
      </div>
    </SectionCard>
  );
}

/** The re-auth line while adding a passkey. TWIN: Android ui/SignInProtection.kt ↔ iOS Screens/SignInProtection.swift. */
const PASSKEY_ADD_NOTE = "You'll confirm with a passkey you already have, then create the new one.";

export function PasskeysCard() {
  useFormatPreferences();
  const retry = useAuthRetry();
    const qc = useQueryClient();
  const status = useQuery({ queryKey: ["2fa-status"], queryFn: () => api.twofaStatus() });
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<{ id: string; name: string } | null>(null);
  const owner = useReauthOwner(adding ? "add" : removing?.id ?? "closed");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [factorRequired, setFactorRequired] = useState(false);
  const requiresCode = factorRequired || status.data?.enabled;
  // An account whose only second factor is a passkey confirms these with it too.
  const passkeyReauth = useReauthPasskey(status.data?.enabled);
  // /me.mfa_enrolled changes with the passkey list; outside an AuthProvider (tests) skip it.
  const auth = useContext(AuthContext);
  const list = useQuery({ queryKey: ["passkeys"], queryFn: () => api.listPasskeys() });
  const add = useMutation({
    onMutate: () => retry.record,
    mutationFn: async () => {
      const proof = await passkeyReauth.reauth("current_password", password, owner.take);
      const optionsJSON = await api.passkeyRegisterBegin({ ...(requiresCode ? { totp_code: code.trim() } : {}), ...proof });
      const { startRegistration } = await import("@simplewebauthn/browser");
      let credential;
      try {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        credential = await startRegistration({ optionsJSON: optionsJSON as any });
      } catch (error) {
        const failure = error as { name?: string; code?: string; cause?: { name?: string } };
        if (failure.name === "InvalidStateError" || failure.code === "ERROR_AUTHENTICATOR_PREVIOUSLY_REGISTERED") {
          throw new Error("This device already has a passkey for your account.");
        }
        if (failure.name === "NotAllowedError" || failure.cause?.name === "NotAllowedError" || failure.name === "AbortError" || failure.code === "ERROR_CEREMONY_ABORTED") {
          throw new Error("The passkey prompt was cancelled or timed out. Try again.");
        }
        throw new Error("Your browser couldn't create a passkey on this device. Check the browser's security settings and try again.");
      }
      const name =
        // Friendly default name from the platform.
        /iPhone|iPad|Android/.test(navigator.userAgent) ? "Phone" : "This device";
      return api.passkeyRegisterComplete({ credential, name });
    },
    onSuccess: () => {
      retry.clear("add");
      setAdding(false);
      setPassword("");
      setCode("");
      toast.success("Passkey added");
      qc.invalidateQueries({ queryKey: ["passkeys"] });
      void auth?.refreshUser();
    },
    onError: (e, _variables, recordRetry) => {
      if (recordRetry?.("add", e)) return;
      if (passkeyReauth.learn(e) || !(e instanceof ApiError) && reauthErrorMessage(e)) {
        toast.error(reauthErrorMessage(e)!);
        return;
      }
      if (!code.trim() && e instanceof ApiError && /two-factor code/i.test(e.message) && /required|invalid/i.test(e.message)) {
        setFactorRequired(true);
        void status.refetch();
      }
      setCode("");
      toast.error(e.message);
    },
  });
  const del = useMutation({
    onMutate: () => retry.record,
    mutationFn: async (id: string) => {
      const proof = await passkeyReauth.reauth("current_password", password, owner.take);
      return api.deletePasskey(id, {
        ...(requiresCode ? { totp_code: code.trim() } : {}),
        ...proof,
      });
    },
    onSuccess: () => {
      retry.clear("remove");
      setRemoving(null);
      setPassword("");
      setCode("");
      qc.invalidateQueries({ queryKey: ["passkeys"] });
      void auth?.refreshUser();
    },
    onError: (e, _variables, recordRetry) => {
      if (recordRetry?.("remove", e)) return;
      passkeyReauth.learn(e);
      if (e instanceof ApiError && /two-factor code/i.test(e.message) && /required|invalid/i.test(e.message)) {
        setFactorRequired(true);
        void status.refetch();
      }
      setCode("");
    },
  });
  const keys = list.data ?? [];

  return (
    <SectionCard label="Passkeys">
      <CardNote>
        Sign in with your fingerprint, face, or device PIN instead of a password —
        phishing-resistant and nothing secret leaves your device.
      </CardNote>
      <div className="space-y-3">
        {keys.length > 0 ? (
          <ul className="space-y-1">
            {keys.map((k) => (
              <li
                key={k.id}
                className="flex items-center justify-between gap-3 rounded-xl border border-border bg-muted/40 p-2.5 text-sm"
              >
                <span className="min-w-0">
                  <span className="font-medium">{k.name}</span>
                  <span className="block text-xs text-muted-foreground">
                    Added {formatDate(k.created_at)}
                    {k.last_used_at ? ` · last used ${formatDate(k.last_used_at)}` : ""}
                  </span>
                </span>
                <Button variant="ghost" size="sm" onClick={() => {
                  setAdding(false);
                  setPassword("");
                  setCode("");
                  setFactorRequired(false);
                  void status.refetch();
                  del.reset();
                  setRemoving({ id: k.id, name: k.name });
                }} disabled={add.isPending || del.isPending || !status.data}>
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-muted-foreground">No passkeys yet.</p>
        )}
        {status.isError && (
          <div className="space-y-2">
            <p role="alert" className="text-sm text-muted-foreground">Two-factor status couldn't be checked. Connect to the internet and try again.</p>
            <Button variant="outline" onClick={() => void status.refetch()} disabled={status.isFetching}>Retry</Button>
          </div>
        )}
        {adding ? (
          <div className="max-w-sm space-y-2">
            <OwnerCodeFields owner={owner} disabled={add.isPending || del.isPending} />
            <CurrentPasswordFields
              id="passkey-add"
              password={password}
              onPasswordChange={setPassword}
              twoFactorEnabled={!!requiresCode}
              code={code}
              onCodeChange={setCode}
            />
            {passkeyReauth.needed && <p className="text-sm text-muted-foreground">{PASSKEY_ADD_NOTE}</p>}
            <FormError message={retry.message("add")} />
            <div className="flex gap-2">
              <Button onClick={() => { if (!owner.busy && (owner.ready || retry.canRetry("add"))) add.mutate(); }} disabled={add.isPending || (owner.busy || !owner.ready && !retry.canRetry("add")) || status.isFetching || status.isError || !status.data || !password || (requiresCode && !code.trim())}>
                {add.isPending ? "Follow your device prompt…" : retry.label("add", "Confirm & add passkey")}
              </Button>
              <Button variant="ghost" disabled={add.isPending} onClick={() => { owner.clear(); retry.clear("add"); setAdding(false); setPassword(""); setCode(""); }}>Cancel</Button>
            </div>
          </div>
        ) : (
          <>
            {keys.length > 0 && (
              <p className="text-sm text-muted-foreground">Add one for another device or password manager, so losing one doesn't lock you out.</p>
            )}
            <Button onClick={() => { setAdding(true); setFactorRequired(false); void status.refetch(); }} disabled={!status.data}>{keys.length > 0 ? "Add another passkey" : "Add a passkey"}</Button>
          </>
        )}
      </div>
      <Dialog open={!!removing} onOpenChange={(open) => {
        if (!open && !del.isPending) {
          owner.clear();
          retry.clear("remove");
          setRemoving(null);
          setPassword("");
          setCode("");
          del.reset();
        }
      }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Remove “{removing?.name}”?</DialogTitle>
            <DialogDescription>This passkey will no longer work to sign in.</DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={(e) => {
            e.preventDefault();
            if (removing && !del.isPending && (!owner.busy && (owner.ready || retry.canRetry("remove"))) && !status.isFetching && !status.isError && status.data && password && (!requiresCode || code.trim())) del.mutate(removing.id);
          }}>
            <OwnerCodeFields owner={owner} disabled={add.isPending || del.isPending} />
            <CurrentPasswordFields
              id="passkey-remove"
              password={password}
              onPasswordChange={setPassword}
              twoFactorEnabled={!!requiresCode}
              code={code}
              onCodeChange={setCode}
            />
            <FormError message={retry.message("remove")} />
            {passkeyReauth.needed && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
            {del.isError && !authRetryFromError(del.error) && (
              <p role="alert" className="text-sm text-destructive">
                {del.error instanceof ApiError ? reauthFactorMessage(del.error) ?? del.error.message : reauthErrorMessage(del.error) ?? "Could not remove the passkey."}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" disabled={del.isPending} onClick={() => {
                owner.clear();
                retry.clear("remove");
                setRemoving(null);
                setPassword("");
                setCode("");
                del.reset();
              }}>Cancel</Button>
              <Button type="submit" variant="destructive" disabled={del.isPending || (owner.busy || !owner.ready && !retry.canRetry("remove")) || status.isFetching || status.isError || !status.data || !password || (requiresCode && !code.trim())}>
                {del.isPending && <Spinner className="size-4" />}
                {retry.label("remove", "Remove passkey")}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </SectionCard>
  );
}

/**
 * Reissue the family's recovery phrase — owner/admin only, re-authenticated with the current
 * password. Rotating it invalidates the old phrase immediately and shows a fresh one ONCE, with
 * the same "write this down, it won't be shown again" framing as registration (shared RecoveryReveal).
 */
export function RecoveryPhraseCard() {
  const { activeUnit, units } = useUnit();
  const { canManage } = useUnitRole();
  const retry = useAuthRetry();
  const owner = useReauthOwner(activeUnit?.id);
  const action = `reissue:${activeUnit?.id ?? ""}`;
  const [password, setPassword] = useState("");
  // New phrases not yet acknowledged, by the unit they were issued for. The card stays mounted
  // across a unit switch, and each phrase is that unit's ONLY copy: one landing after a switch
  // must not show under the other unit, and a second unit's reissue must not overwrite it.
  const [phrases, setPhrases] = useState<ReadonlyMap<string, string>>(new Map());
  // Units whose reissue answer was lost: the new phrase existed only in that answer, and the old
  // one may already be void. Sticky until a reissue for that unit lands — a later 403/429 is only
  // the RETRY being refused and says nothing about the lost attempt. Keyed by unit because this
  // card stays mounted across a unit switch, where the notice would point at the wrong phrase.
  const [unconfirmed, setUnconfirmed] = useState<ReadonlySet<string>>(new Set());
  // A new phrase on a passkey-only account needs the passkey too. Only
  // an enrolled account can be one, so only it asks for the 2FA status up front.
  const auth = useContext(AuthContext);
  const user = auth?.user;
  const twofa = useQuery({ queryKey: ["2fa-status"], queryFn: () => api.twofaStatus(), enabled: canManage && !!user?.mfa_enrolled });
  const passkeyReauth = useReauthPasskey(twofa.data?.enabled, activeUnit?.id);

  const reissue = useMutation({
    onMutate: () => ({ record: retry.record, clear: retry.clear }),
    // The unit rides as the mutation variable so the outcome is filed under the unit it ran for.
    mutationFn: async (familyId: string) => {
      // Read before the proof, as on the email card.
      const factor = owner.takeFactor();
      const { password: confirmed, ...passkey } = await passkeyReauth.reauth("password", password, owner.take);
      return api.reissueRecoveryPhrase(familyId, confirmed, { ...factor, ...passkey });
    },
    onSuccess: (res, familyId, flow) => {
      flow?.clear(`reissue:${familyId}`);
      owner.clear();
      setPhrases((prev) => new Map(prev).set(familyId, res.recovery_phrase));
      setPassword("");
      setUnconfirmed((s) => new Set([...s].filter((id) => id !== familyId)));
    },
    // A 4xx is the server refusing before it touched the key: THIS attempt changed nothing, so a
    // toast saying why is enough (an earlier lost attempt's notice stays). Any other failure gets
    // the notice below instead.
    onError: (err, familyId, flow) => {
      if (flow?.record(`reissue:${familyId}`, err)) return;
      passkeyReauth.learn(err);
      // A passkey ceremony that ended without an assertion sent nothing: not an unknown outcome.
      const ceremony = err instanceof ApiError ? null : reauthErrorMessage(err);
      if (ceremony) toast.error(ceremony);
      else if (outcomeUnknown(err)) setUnconfirmed((s) => new Set(s).add(familyId));
      else toast.error(err instanceof ApiError ? reauthFactorMessage(err) ?? err.message : reauthErrorMessage(err) ?? err.message);
    },
  });

  // Reissuing rewraps the family key — an owner/admin action, matching the backend guard.
  if (!canManage) return null;

  const phrase = activeUnit ? phrases.get(activeUnit.id) : undefined;
  const waitingElsewhere = [...phrases.keys()].filter((id) => id !== activeUnit?.id);

  return (
    <SectionCard label="Recovery phrase">
      <CardNote>
        Replace your recovery phrase — for example if you lost the copy you saved, or it may have
        been seen by someone else. This invalidates the old phrase immediately and shows a new one
        once.
      </CardNote>
      {waitingElsewhere.map((id) => (
        <p key={id} role="status" className="text-sm font-medium">
          A new recovery phrase for {units.find((u) => u.id === id)?.name ?? "another family"} is
          ready — switch back to it to write it down.
        </p>
      ))}
      {phrase && activeUnit ? (
        <RecoveryReveal
          code={phrase}
          continueLabel="Done"
          onContinue={() => {
            setPhrases((prev) => {
              const next = new Map(prev);
              next.delete(activeUnit.id);
              return next;
            });
            // Home stops asking for a phrase.
            void auth?.refreshUser();
          }}
        />
      ) : (
        <form
          className="max-w-sm space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (password && activeUnit && !reissue.isPending && (!owner.busy && (owner.ready || retry.canRetry(action)))) reissue.mutate(activeUnit.id);
          }}
        >
          <Field
            label="Confirm your password"
            htmlFor="reissue-pw"
            hint="Required to reissue — proves it's you."
          >
            <Input
              id="reissue-pw"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </Field>
          <OwnerCodeFields owner={owner} disabled={reissue.isPending} factorInput />
          {passkeyReauth.needed && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
          <FormError message={retry.message(action)} />
          <Button type="submit" variant="outline" disabled={reissue.isPending || (owner.busy || !owner.ready && !retry.canRetry(action)) || !password}>
            {reissue.isPending && <Spinner className="size-4" />}
            {retry.label(action, "Reissue recovery phrase")}
          </Button>
          {activeUnit && unconfirmed.has(activeUnit.id) && (
            <p role="alert" className="text-sm text-destructive">
              We couldn't confirm the reissue. Your previous phrase may no longer work —{" "}
              {/* The check field lives in the Encryption keys card on the same page. */}
              <button
                type="button"
                className="text-primary underline"
                onClick={() => document.getElementById("recovery-check")?.focus()}
              >
                verify it below
              </button>
              . If it doesn't, reissue again to get a new one.
            </p>
          )}
        </form>
      )}
    </SectionCard>
  );
}

/**
 * Encryption keys — a plain-language explainer of how the account is protected and where
 * the encryption-key recovery phrase lives. The phrase itself is shown once at sign-up and
 * is never stored in reversible form, so it can't be re-displayed here; instead we point to
 * the recovery help and to the portable data export (a readable copy you own).
 */
export function EncryptionKeysCard() {
  const { activeUnit } = useUnit();
  const retry = useAuthRetry();
  const action = `check:${activeUnit?.id ?? ""}`;
  const [phrase, setPhrase] = useState("");
  const check = useMutation({
    onMutate: () => ({ record: retry.record, clear: retry.clear }),
    mutationFn: (familyId: string) => checkRecoveryPhrase(familyId, phrase),
    onSuccess: (_result, familyId, flow) => flow?.clear(`check:${familyId}`),
    onError: (err, familyId, flow) => {
      if (!flow?.record(`check:${familyId}`, err)) toast.error("Couldn't check the phrase — try again.");
    },
  });
  const valid = check.data;

  return (
    <SectionCard label="Encryption keys">
      <CardNote>
        Your medical data is encrypted with a key unique to your family. DossierMD's service can decrypt data to run features you use. Access goes through an audited boundary. Keep-private items are excluded from sharing and the assistant. Your recovery phrase is a last-resort way to restore access.
      </CardNote>
      <div className="space-y-3 text-sm">
        <div className="flex items-start gap-3 rounded-xl border border-border bg-muted/40 p-3">
          <span className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-[9px] bg-accent text-primary [&_svg]:size-[18px]">
            <KeyRound />
          </span>
          <p className="text-muted-foreground">
            Your <span className="font-medium text-foreground">recovery phrase</span> was shown
            once when you created your account. For your security it isn't stored anywhere we can
            read, so it can't be shown again — keep the copy you saved somewhere safe.
          </p>
        </div>
        {/* Redemption path: confirm the saved phrase actually unwraps the key. Read-only —
            checking changes nothing, so it's the safe way to catch a mis-copied phrase before
            a real emergency. */}
        <div className="rounded-xl border border-border p-3">
          <Field label="Check your recovery phrase" htmlFor="recovery-check">
            <div className="flex gap-2">
              <Input
                id="recovery-check"
                placeholder="24-word phrase"
                value={phrase}
                onChange={(e) => {
                  setPhrase(e.target.value);
                  check.reset();
                }}
                autoComplete="off"
              />
              <Button
                variant="outline"
                onClick={() => { if (activeUnit && !check.isPending && retry.canRetry(action)) check.mutate(activeUnit.id); }}
                disabled={!phrase.trim() || check.isPending || !activeUnit || !retry.canRetry(action)}
              >
                {check.isPending ? <Spinner className="size-4" /> : retry.label(action, "Check")}
              </Button>
            </div>
          </Field>
          <FormError message={retry.message(action)} />
          {valid !== undefined && (
            <p
              className={`mt-2 text-sm ${valid ? "text-success" : "text-destructive"}`}
              role="status"
            >
              {valid
                ? "✓ That's the correct phrase — it unlocks this family's key."
                : "✗ That phrase doesn't match this family. Check for a mistyped or missing word."}
            </p>
          )}
        </div>
        <ul className="space-y-1.5">
          <li>
            <Link to="/help/how-encryption-works" className="text-primary underline">
              How your encryption works
            </Link>
          </li>
          <li>
            <Link to="/help/save-your-recovery-phrase" className="text-primary underline">
              About your recovery phrase
            </Link>
          </li>
          <li>
            <Link to="/your-data" className="text-primary underline">
              Download a portable copy of your data
            </Link>{" "}
            <span className="text-muted-foreground">— a complete, readable archive you own.</span>
          </li>
        </ul>
      </div>
    </SectionCard>
  );
}

/** Re-enabling 72-hour recovery stores a copy of the family key sealed here, so it needs the keys
 *  unlocked. TWIN, byte-identical: Android `ui/StrictModeToggle.kt` ↔ iOS `Screens/SecurityScreen.swift`
 *  `STRICT_RECOVERY_LOCKED`. */
export const STRICT_RECOVERY_LOCKED =
  "Your encryption keys aren't unlocked on this device. Sign in again, then turn on 72-hour recovery.";
/** The server offers no recovery key to seal that copy to. TWIN, byte-identical: Android
 *  `ui/StrictModeToggle.kt` ↔ iOS `Screens/SecurityScreen.swift` `STRICT_RECOVERY_UNAVAILABLE`. */
export const STRICT_RECOVERY_UNAVAILABLE = "72-hour recovery is not available on this server.";

// What the card says. Where the server offers no 72-hour recovery and the family has no copy, there
// is nothing to switch, so the card shows no button. "Strict mode" is the server's name for recovery turned off
// (`strict_tno`) and never appears here. TWIN, byte-identical: Android `ui/StrictModeToggle.kt` ↔
// iOS `Screens/SecurityScreen.swift`; pinned by Android `StrictModeToggleTest`.
const CUSTODY_STANDARD_NOTE =
  "If you forget your password, use another signed-in device or your 24-word recovery phrase. The people who run this server can't recover your records for you.";
const CUSTODY_RECOVERY_ACTIVE = "72-hour recovery is on";
const CUSTODY_RECOVERY_ACTIVE_NOTE =
  "If the family owner forgets their password and doesn't have the recovery phrase, they can ask for recovery by email. A warning email goes out first. If nobody cancels within 72 hours, they get the standard records back, but not private records or a personal diary.";
const CUSTODY_RECOVERY_OFF = "72-hour recovery is off";
const CUSTODY_RECOVERY_OFF_NOTE =
  "If you forget your password, use another signed-in device or your 24-word recovery phrase. AI assistants that connect by signing in are blocked while this is off.";
const CUSTODY_TURN_OFF_RECOVERY = "Turn off 72-hour recovery";
const CUSTODY_TURN_ON_RECOVERY = "Turn on 72-hour recovery";
const CUSTODY_ALLOW_ASSISTANTS = "Allow AI assistants again";
const STRICT_PROMPT_DESCRIPTION_ON =
  "This changes your whole family. It also stops scheduled email reports, turns off emergency access and disconnects AI assistants that connect by signing in. You can set up reports and emergency access again afterwards. AI assistants stay blocked until you turn 72-hour recovery back on.";
const STRICT_PROMPT_DESCRIPTION_OFF =
  "This device seals a recovery copy of the key to your standard records. It can never restore private records or a personal diary. If AI assistants were blocked, they can connect again.";
const STRICT_PROMPT_DESCRIPTION_ALLOW =
  "This server doesn't offer 72-hour recovery, so only the block on AI assistants changes.";
const STRICT_PROMPT_PROOF =
  "Enter your current password to confirm. It is checked on this device and is never sent to the server.";
const SECRET_KEY_TITLE = "Ask for an extra key at sign-in";
const SECRET_KEY_ON = "Your Secret Key is on";
const SECRET_KEY_NOTE =
  "A Secret Key is a 31-character code you enter with your password when you sign in, so a guessed password isn't enough. If you lose it, you need your 24-word recovery phrase to get back in. While it's on, the phone apps can't change your password or email, or confirm actions with your password. Use the web app for those.";
const SECRET_KEY_ADD = "Add a Secret Key";
const SECRET_KEY_REPLACE = "Replace your Secret Key";

/**
 * How to get back in after a forgotten password. The family owner can turn 72-hour recovery off
 * (strict mode, which removes the Tier-1 recovery escrow) and back on, and under Advanced mint a
 * 31-character Client Secret Key (`DM3-...`). Every change is confirmed with the current password, proven
 * to the server by an OPAQUE exchange in this browser; the password itself is never sent.
 */
export function ZeroKnowledgeCustodyCard() {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const { canManage } = useUnitRole();
  const qc = useQueryClient();
  const owner = sessionIdentity();
  const [mintedSecretKey, setMintedSecretKey] = useState<string | null>(null);
  const [keyUnconfirmed, setKeyUnconfirmed] = useState(false);
  const [confirmPassword, setConfirmPassword] = useState("");
  const [currentSecretKey, setCurrentSecretKey] = useState("");
  // The strict-mode value being confirmed in the password prompt; null = prompt closed.
  const [strictPrompt, setStrictPrompt] = useState<boolean | null>(null);
  const [strictPassword, setStrictPassword] = useState("");
  const [strictSecretKey, setStrictSecretKey] = useState("");
  // The OPAQUE exchange proves the password only; the enrolled second factor rides the commit.
  const strictFactor = useSecondFactor(activeUnit?.id, strictPrompt !== null);
  const keyFactor = useSecondFactor(activeUnit?.id, !!mintedSecretKey);
  // A mailed sign-in code goes with the start of the exchange, the step that waits.
  const admission = useReauthOwner();

  const vaultKeys = useQuery({
    queryKey: ["vault-keys", owner],
    queryFn: api.vaultKeys,
    enabled: !!activeUnit,
    retry: false,
  });
  const epochInfo = useQuery({
    queryKey: ["vault-epoch", owner],
    queryFn: api.vaultEpoch,
    enabled: !!activeUnit,
    retry: false,
  });

  const fk = (vaultKeys.data?.family_keys ?? []).find((k) => k.family_id === activeUnit?.id);
  // The server answered and has no recovery key: leaving strict mode only unblocks AI assistants.
  const noServerRecovery = Boolean(epochInfo.data) && !epochInfo.data?.pub_recovery;
  const closeStrictPrompt = () => {
    setStrictPrompt(null);
    setStrictPassword("");
    setStrictSecretKey("");
    strictFactor.reset();
    admission.clear();
  };
  const toggleStrict = useMutation({
    mutationFn: async (nextStrict: boolean) => {
      if (!activeUnit) throw new Error("No active family");
      if (!user?.id || !user?.email) {
        throw new Error("Account identity is required to change this setting.");
      }
      // The local work that can fail without the server's answer (the epoch read, the key pin,
      // the unlocked keys, the recovery-copy seal) runs BEFORE the challenge: the server charges a
      // login attempt when it answers KE1, so a local abort after it would leave that attempt
      // unsettled (Android `ui/StrictModeToggle.kt` `changeStrictMode` keeps the same order). The
      // Argon2id password stretch cannot move there: it runs in `opaqueClientFinishLogin`, which
      // needs the server's KE2, so it runs AFTER the challenge, and a stretch that fails there is
      // reported as a wrong password and still costs one of the account's attempts.
      let escrowWrapped: string | null = null;
      if (!nextStrict && !noServerRecovery) {
        const epochData =
          epochInfo.data?.pub_recovery && epochInfo.data?.epoch
            ? epochInfo.data
            : await api.vaultEpoch();
        const pubRecoveryB64 = epochData.pub_recovery ?? null;
        if (!pubRecoveryB64) {
          throw new Error(STRICT_RECOVERY_UNAVAILABLE);
        }
        const parsedEpoch = parseSignedEpoch(epochData.epoch);
        const pubRecoveryBytes = b64uDecode(pubRecoveryB64);
        if (parsedEpoch) {
          await ensureServerKeysPinned({
            epoch: parsedEpoch,
            pubRecovery: pubRecoveryBytes,
            requireConfirmation: true,
          });
        }
        await verifyPinnedRecoveryKey(pubRecoveryBytes);
        const tier1 = await getUnlockedTier1ForEscrow(activeUnit.id);
        if (!tier1) {
          window.dispatchEvent(
            new CustomEvent(VAULT_LOCKED_EVENT, {
              detail: { code: "vault_locked", family_id: activeUnit.id, asked: true },
            }),
          );
          throw new Error(STRICT_RECOVERY_LOCKED);
        }
        try {
          const sealed = await sealTier1ToRecovery({
            pubRecovery: pubRecoveryBytes,
            familyId: activeUnit.id,
            ownerUserId: user.id,
            email: user.email,
            dkStandard: tier1.dkStandard,
            privVaultSeed: tier1.privVaultSeed,
          });
          try {
            escrowWrapped = b64uEncode(sealed);
          } finally {
            sealed.fill(0);
          }
        } finally {
          tier1.dkStandard.fill(0);
          tier1.privVaultSeed.fill(0);
        }
      }
      // Asked for before the start: a cancelled passkey prompt spends no attempt and no mailed code.
      const factor = await strictFactor.fields();
      // Proof of the current credential, the same exchange the Secret Key rebind below performs:
      // the server answers KE1 with KE2, and only the right password (and Secret Key) yields KE3.
      const hasSecretKey = Boolean(vaultKeys.data?.has_secret_key);
      const cState = await opaqueClientStartLogin({
        password: strictPassword,
        userIdentity: user.email.trim().toLowerCase(),
        secretKey: hasSecretKey ? strictSecretKey.trim() || null : null,
      });
      const challenge = await api.setStrictTno({
        family_id: activeUnit.id,
        rebind_ke1: b64uEncode(cState.ke1),
        ...admission.take(),
      });
      let proof: { rebind_ceremony_id: string; rebind_ke3: string } | null = null;
      // An account with no OPAQUE record gets no challenge; the server then applies its own
      // recent-sign-in rule to the change.
      if (challenge.rebind_ceremony_id && challenge.rebind_ke2) {
        try {
          const { ke3, muk, sessionKey } = await opaqueClientFinishLogin(
            cState,
            b64uDecode(challenge.rebind_ke2),
          );
          muk.fill(0);
          sessionKey.fill(0);
          proof = { rebind_ceremony_id: challenge.rebind_ceremony_id, rebind_ke3: b64uEncode(ke3) };
        } catch {
          throw new Error(
            hasSecretKey ? "Incorrect current password or Secret Key." : "Incorrect current password.",
          );
        }
      }
      const out = await api.setStrictTno({
        family_id: activeUnit.id,
        strict_tno: nextStrict,
        recovery_hsm_wrapped: escrowWrapped,
        ...proof,
        ...(proof ? factor : {}),
      });
      return out;
    },
    onSuccess: (out) => {
      closeStrictPrompt();
      toast.success(
        out.strict_tno
          ? "72-hour recovery is off."
          : out.recovery_escrow_active
            ? "72-hour recovery is on."
            : "AI assistants can connect again.",
      );
      void qc.invalidateQueries({ queryKey: ["vault-keys"] });
    },
    // Learns `passkey_required` for the next try; the dialog shows the message.
    onError: (err) => { strictFactor.message(err); },
  });

  const enrollSecretKey = useMutation({
    mutationFn: async () => {
      if (!activeUnit || !fk || !mintedSecretKey || !user?.email || !vaultKeys.data) {
        throw new Error("Missing enrollment state.");
      }
      const isRotating = Boolean(vaultKeys.data.has_secret_key);
      // Before the start, as in `toggleStrict`.
      const factor = await keyFactor.fields();
      const cState = await opaqueClientStartLogin({
        password: confirmPassword,
        userIdentity: user.email.trim().toLowerCase(),
        secretKey: isRotating ? currentSecretKey.trim() || null : null,
      });
      const { blindScalar, blindedElement } = await oprfBlind(confirmPassword, {
        secretKey: mintedSecretKey.trim(),
      });
      const step1 = await api.setStrictTno({
        family_id: activeUnit.id,
        rebind_blinded_element: b64uEncode(blindedElement),
        rebind_ke1: b64uEncode(cState.ke1),
        ...admission.take(),
      });

      const rebindCeremonyId = step1.rebind_ceremony_id ?? null;
      const rebindKe2 = step1.rebind_ke2 ?? null;
      const rebindCredVersion = step1.rebind_cred_version ?? null;
      const rebindEvaluatedElement = step1.rebind_evaluated_element ?? null;
      const rebindServerPublicKey = step1.rebind_server_public_key ?? null;

      if (
        !rebindCeremonyId ||
        !rebindKe2 ||
        !rebindCredVersion ||
        !rebindEvaluatedElement ||
        !rebindServerPublicKey
      ) {
        throw new Error("Server did not return OPAQUE rebind challenge.");
      }

      let ke3: Uint8Array;
      let oldMuk: Uint8Array;
      let sessionKey: Uint8Array;
      try {
        ({ ke3, muk: oldMuk, sessionKey } = await opaqueClientFinishLogin(
          cState,
          b64uDecode(rebindKe2),
        ));
        sessionKey.fill(0);
      } catch {
        throw new Error(
          isRotating ? "Incorrect current password or Secret Key." : "Incorrect current password.",
        );
      }

      const { newMuk, ...rebind } = await buildSecretKeyRebind({
        oldMuk,
        password: confirmPassword,
        email: user.email,
        newSecretKey: mintedSecretKey,
        blindScalar,
        evaluatedElementB64: rebindEvaluatedElement,
        serverPublicKeyB64: rebindServerPublicKey,
        credVersion: rebindCredVersion,
        vaultKeys: vaultKeys.data,
      });
      try {
        await api.activateSecretKey({
          family_id: activeUnit.id,
          strict_tno: fk.strict_tno,
          rebind_ceremony_id: rebindCeremonyId,
          rebind_ke3: b64uEncode(ke3),
          ...rebind,
          wrapped_vk_journal: rebind.wrapped_vk_journal,
          ...factor,
        }).catch((err: unknown) => {
          if (!outcomeUnknown(err)) throw err;
          setKeyUnconfirmed(true);
          throw new Error(SECRET_KEY_UNCONFIRMED);
        });
        await unlockFromVaultKeys(
          {
            ...vaultKeys.data,
            has_secret_key: true,
            wrapped_user_keys: rebind.wrapped_user_keys,
            wrapped_vk_journal: rebind.wrapped_vk_journal,
          },
          newMuk,
        );
      } finally {
        newMuk.fill(0);
        ke3.fill(0);
      }
    },
    onSuccess: () => {
      toast.success("Your Secret Key is on. Keep your saved copy safe.");
      setConfirmPassword("");
      setCurrentSecretKey("");
      setMintedSecretKey(null);
      setKeyUnconfirmed(false);
      keyFactor.reset();
      admission.clear();
      void qc.invalidateQueries({ queryKey: ["vault-keys"] });
    },
    onError: (err) => {
      toast.error(keyFactor.message(err) ?? (err instanceof Error ? err.message : "Could not turn on the Secret Key."));
      void qc.invalidateQueries({ queryKey: ["vault-keys"] });
    },
  });

  if (!fk) return null;

  const strictLabel = (nextStrict: boolean) =>
    nextStrict ? CUSTODY_TURN_OFF_RECOVERY : noServerRecovery ? CUSTODY_ALLOW_ASSISTANTS : CUSTODY_TURN_ON_RECOVERY;
  return (
    <SectionCard label="Getting back into your account">
      <div className="space-y-3 text-sm">
        <div className="rounded-xl border border-border bg-muted/40 p-3">
          {(fk.strict_tno || fk.recovery_escrow_active) && (
            <p className="font-medium">{fk.strict_tno ? CUSTODY_RECOVERY_OFF : CUSTODY_RECOVERY_ACTIVE}</p>
          )}
          <p className="text-muted-foreground">
            {fk.strict_tno
              ? CUSTODY_RECOVERY_OFF_NOTE
              : fk.recovery_escrow_active
                ? CUSTODY_RECOVERY_ACTIVE_NOTE
                : CUSTODY_STANDARD_NOTE}
          </p>
          {fk.recovery_escrow_stale && (
            <p className="mt-1 text-xs font-medium text-foreground" role="status">
              {RECOVERY_ESCROW_COPY.escrow_stale}
            </p>
          )}
        </div>
        {canManage && (fk.strict_tno || fk.recovery_escrow_active || epochInfo.data?.pub_recovery) && (
          <Button
            variant="outline"
            size="sm"
            disabled={toggleStrict.isPending || enrollSecretKey.isPending}
            onClick={() => {
              toggleStrict.reset();
              setStrictPrompt(fk.recovery_escrow_active);
            }}
          >
            {strictLabel(fk.recovery_escrow_active)}
          </Button>
        )}
        {canManage && (
          <Disclosure label="Advanced">
            <div>
              <p className="font-medium">{vaultKeys.data?.has_secret_key ? SECRET_KEY_ON : SECRET_KEY_TITLE}</p>
              <p className="text-muted-foreground">{SECRET_KEY_NOTE}</p>
            </div>
            {!mintedSecretKey && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => setMintedSecretKey(generateClientSecretKey())}
              >
                {vaultKeys.data?.has_secret_key ? SECRET_KEY_REPLACE : SECRET_KEY_ADD}
              </Button>
            )}
          </Disclosure>
        )}
        {mintedSecretKey && (
          <div className="rounded-xl border border-border bg-muted/40 p-3 space-y-2">
            <p className="text-xs font-medium">
              Save this Secret Key somewhere safe before activating it. You will need it with your
              password when you sign in:
            </p>
            <p className="font-mono text-xs select-all break-all rounded bg-background px-2 py-1.5 border border-border">
              {mintedSecretKey}
            </p>
            {keyUnconfirmed && <p role="alert" className="text-sm">{SECRET_KEY_UNCONFIRMED}</p>}
            {vaultKeys.data?.has_secret_key && (
              <Field label="Current Secret Key" htmlFor="strict-sk-current">
                <Input
                  id="strict-sk-current"
                  type="text"
                  autoComplete="off"
                  spellCheck={false}
                  placeholder="DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX"
                  className="font-mono text-xs uppercase"
                  value={currentSecretKey}
                  onChange={(e) => setCurrentSecretKey(e.target.value)}
                />
              </Field>
            )}
            <div className="flex flex-wrap items-end gap-2 pt-1">
              <div className="flex-1 min-w-[200px]">
                <Field label="Confirm current password" htmlFor="strict-sk-password">
                  <Input
                    id="strict-sk-password"
                    type="password"
                    autoComplete="current-password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                  />
                </Field>
                <SecondFactorFields id="strict-sk" factor={keyFactor} disabled={enrollSecretKey.isPending} />
                <OwnerCodeFields owner={admission} disabled={enrollSecretKey.isPending} />
              </div>
              <Button
                size="sm"
                disabled={
                  !confirmPassword ||
                  !keyFactor.complete ||
                  (Boolean(vaultKeys.data?.has_secret_key) && !currentSecretKey.trim()) ||
                  enrollSecretKey.isPending || admission.busy
                }
                onClick={() => enrollSecretKey.mutate()}
              >
                {enrollSecretKey.isPending && <Spinner className="size-4" />}
                Activate Secret Key
              </Button>
              <Button
                variant="ghost"
                size="sm"
                disabled={enrollSecretKey.isPending}
                onClick={() => {
                  setMintedSecretKey(null);
                  setKeyUnconfirmed(false);
                  setConfirmPassword("");
                  setCurrentSecretKey("");
                  keyFactor.reset();
                  admission.clear();
                }}
              >
                {keyUnconfirmed ? SECRET_KEY_SAVED : "Cancel"}
              </Button>
            </div>
          </div>
        )}
      </div>
      <Dialog open={strictPrompt !== null} onOpenChange={(open) => {
        if (!open && !toggleStrict.isPending) closeStrictPrompt();
      }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{strictLabel(Boolean(strictPrompt))}?</DialogTitle>
            <DialogDescription>
              {strictPrompt
                ? STRICT_PROMPT_DESCRIPTION_ON
                : noServerRecovery ? STRICT_PROMPT_DESCRIPTION_ALLOW : STRICT_PROMPT_DESCRIPTION_OFF}{" "}
              {STRICT_PROMPT_PROOF}
            </DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={(e) => {
            e.preventDefault();
            if (strictPrompt === null || toggleStrict.isPending || admission.busy || !strictPassword || !strictFactor.complete) return;
            if (vaultKeys.data?.has_secret_key && !strictSecretKey.trim()) return;
            toggleStrict.mutate(strictPrompt);
          }}>
            <Field label="Current password" htmlFor="strict-toggle-password">
              <Input
                id="strict-toggle-password"
                type="password"
                autoComplete="current-password"
                value={strictPassword}
                onChange={(e) => setStrictPassword(e.target.value)}
              />
            </Field>
            {vaultKeys.data?.has_secret_key && (
              <Field label="Current Secret Key" htmlFor="strict-toggle-secret-key">
                <Input
                  id="strict-toggle-secret-key"
                  type="text"
                  autoComplete="off"
                  spellCheck={false}
                  placeholder="DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX"
                  className="font-mono text-xs uppercase"
                  value={strictSecretKey}
                  onChange={(e) => setStrictSecretKey(e.target.value)}
                />
              </Field>
            )}
            <SecondFactorFields id="strict-toggle" factor={strictFactor} disabled={toggleStrict.isPending} />
            <OwnerCodeFields owner={admission} disabled={toggleStrict.isPending} />
            <FormError message={toggleStrict.isError
              ? reauthErrorMessage(toggleStrict.error) ?? (toggleStrict.error instanceof Error ? toggleStrict.error.message : "Could not save this change. Try again.")
              : null} />
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" disabled={toggleStrict.isPending} onClick={closeStrictPrompt}>
                Cancel
              </Button>
              <Button
                type="submit"
                disabled={
                  toggleStrict.isPending ||
                  admission.busy ||
                  !strictPassword ||
                  !strictFactor.complete ||
                  (Boolean(vaultKeys.data?.has_secret_key) && !strictSecretKey.trim())
                }
              >
                {toggleStrict.isPending && <Spinner decorative className="size-4 text-primary-foreground" />}
                {strictLabel(Boolean(strictPrompt))}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </SectionCard>
  );
}

/**
 * Signed-in devices (sessions): every install that has signed in to this account, with
 * per-device sign-out. New-device sign-ins email an alert + drop a bell notification;
 * revoking a device ends its session immediately.
 */
const ACTIVITY_PAGE = 50;

/** The caller's own account activity, newest first. */
export function SecurityActivityCard() {
  useFormatPreferences();
  const { user } = useAuth();
  const activity = useInfiniteQuery({
    queryKey: ["security-activity", user?.id, sessionIdentity()],
    queryFn: ({ pageParam }) => api.securityActivity({ limit: ACTIVITY_PAGE, before: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.length < ACTIVITY_PAGE ? undefined : last[last.length - 1].id,
    retry: false,
  });
  const read = readState(activity, (data) => data.pages.flat());
  return (
    <SectionCard label="Recent activity">
      <CardNote>Sign-ins and changes to your account. If you don't recognise one, change your password and review your devices.</CardNote>
      {read.state === "pending" ? <Spinner className="size-4" />
        : read.state === "unavailable" ? <LoadError variant="inline" title="Couldn't load your account activity." retrying={activity.isFetching} onRetry={() => void activity.refetch()} />
        : read.value.length === 0 ? <p className="text-sm text-muted-foreground">No activity recorded yet.</p>
        : <>
          <ul className="divide-y divide-border">
            {read.value.map((row) => (
              <li key={row.id} className="py-2.5">
                <p className="break-words text-sm font-medium">{securityActivityLabel(row.action)}</p>
                <div className="break-words text-xs text-muted-foreground">
                  <p>{formatDateTime(row.at)}</p>
                  {row.client && <p>{row.client}</p>}
                  {row.ip && <p>{deviceIpLine(row.ip, "direct")}</p>}
                </div>
              </li>
            ))}
          </ul>
          {activity.isFetchNextPageError && <LoadError variant="inline" title="Couldn't load more activity." onRetry={() => void activity.fetchNextPage()} />}
          {activity.hasNextPage && !activity.isFetchNextPageError && (
            <Button variant="outline" size="sm" className="mt-3" disabled={activity.isFetchingNextPage} onClick={() => void activity.fetchNextPage()}>
              {activity.isFetchingNextPage && <Spinner decorative className="size-4" />}
              Show more
            </Button>
          )}
        </>}
    </SectionCard>
  );
}

export function DevicesCard() {
  useFormatPreferences();
  const { user, logout } = useAuth();
  const { activeUnit } = useUnit();
  const { role } = useUnitRole();
  const session = sessionIdentity();
  const owner = JSON.stringify([session, user?.id, activeUnit?.id, role]);
  return user ? <DevicesCardContent key={owner} owner={owner} session={session} logout={logout} /> : null;
}

function DevicesCardContent({ owner, session, logout }: { owner: string; session: number; logout: () => void }) {
  const live = useRef(true);
  useLayoutEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  const currentOwner = () => live.current && sessionIdentity() === session;
  const [rejected, setRejected] = useState(false);
  const [readGeneration, setReadGeneration] = useState(0);
  const queryClient = useQueryClient();
  const [confirmAll, setConfirmAll] = useState(false);
  const unsavedPhrase = useSyncExternalStore(subscribeKeyChange, pendingKeyChange);
  const devicesKey = ["devices", owner, readGeneration];
  const devices = useQuery({ queryKey: devicesKey, queryFn: api.listDevices, retry: false, enabled: !rejected });
  const reject = (error: Error) => {
    // A new-device hold (403 security_hold) is a refusal of this action only: toast it instead.
    const held = error instanceof ApiError && (error.detail as { code?: unknown } | undefined)?.code === "security_hold";
    if (error instanceof ApiError && !held && (error.status === 401 || error.status === 403)) {
      setRejected(true);
      setConfirmAll(false);
      return true;
    }
    return false;
  };
  const flag = useFeatureFlags();
  const apiKeysAvailable = flag("public_api");
  const assistantsAvailable = useOperatorFlag()("mcp_connector");
  const apiTokens = useQuery({
    queryKey: ["api-tokens", owner],
    queryFn: api.listApiTokens,
    enabled: confirmAll && apiKeysAvailable,
    retry: false,
  });
  // Twins: Android DevicesScreen.kt and iOS SecurityScreen.swift; only a successful live-key read.
  const hasLiveApiKey = apiKeysAvailable && apiTokens.isSuccess && !apiTokens.isFetching &&
    apiTokens.data.some((token) => token.revoked_at == null && !isApiTokenExpired(token));

  const revoke = useMutation({
    mutationFn: (id: string) => api.revokeDevice(id),
    onSuccess: () => {
      if (!currentOwner()) return;
      toast.success("Device signed out");
      queryClient.invalidateQueries({ queryKey: devicesKey });
    },
    onError: (err) => {
      if (!currentOwner() || reject(err)) return;
      toast.error(err instanceof ApiError ? err.message : "Could not sign out the device.");
    },
  });

  const revokeAll = useMutation({
    mutationFn: () => api.revokeAllDevices(),
    onSuccess: () => {
      if (!currentOwner()) return;
      // Every session is dead now, including this one — sign out locally too (logout(), so it
      // isn't announced as an involuntary sign-out).
      logout();
      window.location.assign("/login");
    },
    onError: (err) => {
      if (!currentOwner() || reject(err)) return;
      toast.error(err instanceof ApiError ? err.message : "Could not sign out everywhere.");
    },
  });

  const platformName = (p: string | null | undefined) =>
    p === "android" ? "Android" : p === "ios" ? "iPhone / iPad" : p === "web" ? "Web" : null;

  return (
    <SectionCard label="Devices">
      <CardNote>
        Where you're signed in. We email you when a device we haven't seen before signs in —
        if one of these isn't yours, sign it out and change your password.
      </CardNote>
      {rejected || devices.isError ? (
        <div role="alert" className="space-y-2 text-sm">
          <p>Could not load devices</p>
          <p>The device list is unavailable right now. Nothing has been signed out.</p>
          <Button variant="outline" size="sm" onClick={() => {
            setRejected(false);
            setReadGeneration((value) => value + 1);
          }}>Try again</Button>
        </div>
      ) : devices.isPending ? (
        <Spinner className="size-4" />
      ) : (devices.data ?? []).length === 0 ? (
        <p className="text-sm text-muted-foreground">No signed-in devices recorded yet.</p>
      ) : (
        <ul className="divide-y divide-border">
          {(devices.data ?? []).map((d) => {
            const reference = deviceRowReference(d, devices.data ?? []);
            return <li key={d.id} className="flex items-center gap-3 py-2.5">
              <div className="min-w-0 flex-1">
                <p className="break-words text-sm font-medium">
                  {d.label}
                  {d.current && (
                    <span className="ml-2 rounded-full bg-primary/10 px-2 py-0.5 text-xs font-medium text-primary">
                      This device
                    </span>
                  )}
                </p>
                <div className="break-words text-xs text-muted-foreground">
                  {platformName(d.platform) && <p>{platformName(d.platform)}</p>}
                  {reference && <p>Device reference {reference}</p>}
                  <p>{deviceSoftwareLine(d.os_name, d.browser_name)}</p>
                  <p>First seen {formatDateTime(d.created_at)}</p>
                  <p>Last active {formatDateTime(d.last_seen_at)}</p>
                  <p>{deviceIpLine(d.last_ip, d.ip_source)}</p>
                </div>
              </div>
              {!d.current && (
                <Button
                  variant="outline"
                  size="sm"
                  aria-label={`Sign out ${d.label}${reference ? `, Device reference ${reference}` : ""}`}
                  onClick={() => revoke.mutate(d.id)}
                  disabled={revoke.isPending}
                >
                  Sign out
                </Button>
              )}
            </li>;
          })}
        </ul>
      )}
      <div className="mt-3">
        <WriteGate anyRole>
          <Button variant="outline" size="sm" onClick={() => setConfirmAll(true)}>
            Sign out everywhere
          </Button>
        </WriteGate>
      </div>
      <ConfirmDialog
        open={confirmAll}
        onOpenChange={setConfirmAll}
        title="Sign out everywhere?"
        description={"Every device — including this one — is signed out immediately. You'll need to sign in again." +
          (hasLiveApiKey ? " This doesn't revoke your API keys — you can revoke them in Settings." : "") +
          (assistantsAvailable ? ` ${SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE}` : "") +
          (unsavedPhrase ? ` ${KEY_CHANGE_COPY.sign_out}` : "")}
        confirmLabel="Sign out everywhere"
        destructive
        loading={revokeAll.isPending}
        onConfirm={() => revokeAll.mutate()}
      />
    </SectionCard>
  );
}
