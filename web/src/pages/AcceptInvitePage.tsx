import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { EmailCodeStep } from "@/components/EmailCodeStep";
import { NewPasswordField } from "@/components/NewPasswordField";
import { passwordPolicyError } from "@/lib/authMessages";
import { PasskeyFactorStep, passkeyFactorMessage, passkeyFactorRestartMessage } from "@/components/PasskeyFactorStep";
import { TwoFactorCodeStep, twoFactorRestartMessage } from "@/components/TwoFactorCodeStep";
import { AuthLayout } from "@/components/AuthLayout";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { ConnectionScopeNotice } from "@/components/ConnectionScopeNotice";
import { AccountAcceptanceFields, useAccountAcceptance } from "@/components/AccountAcceptanceFields";
import { CountryField } from "@/components/CountryField";
import { RecoveryReveal } from "@/components/RecoveryReveal";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { LoadError, LoadingScreen, Spinner } from "@/components/ui/feedback";
import { api, ApiError, NetworkError, serverRequiresOpaque, sessionEpoch } from "@/lib/api";
import { newPasswordLengthError, startOpaqueInvitation, type OpaqueInviteCeremony } from "@/lib/opaqueAccount";
import { useServerPasswordMode } from "@/lib/useServerPasswordMode";
import { clearPendingTwofaMuk } from "@/lib/vaultCustody";
import { authRetryFromError, INVALID_SIGNIN } from "@/lib/authMessages";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { guessCountryCode } from "@/lib/countryGuess";
import { friendlyClaimError, inviteProofSentCopy } from "@/lib/invites";
import { pendingMembershipRole, PENDING_EMAIL_SELF_COPY, roleLabel } from "@/lib/roles";
import type { Schemas } from "@/lib/schema";
import { codeErrorMessage } from "@/lib/emailVerification";
import type { Me, Role } from "@/lib/types";
import { isCapabilityUnavailable } from "@/lib/capabilityTransport";
import { capabilityKey, useCapability } from "@/lib/useCapability";
import { useAuth } from "@/providers/AuthProvider";

const INVITATION_UNAVAILABLE = "This invitation is no longer available. Ask the person who invited you for a new link.";
const UNKNOWN_OUTCOME = "We couldn't confirm that. Try again — it's safe to repeat.";
const MAY_HAVE_JOINED = "You may already have joined. Sign in to check.";
const HANDOVER_ACCOUNT = "This email address already has an account, so it can't receive a handover. Ask the person who invited you to send the handover to a different email address.";
const REOPEN_INVITATION = "To start again, open the invitation email again.";
// A new login's keys are built in the tab that started the invitation and kept in its memory
// only, so a mailed link opened elsewhere has nothing to finish with.
const FINISH_WHERE_STARTED = "Finish this in the browser tab where you started: enter the code from the email there. If that tab is closed, open the invitation email again and start over.";
const LOST_GRADUATION = "Your account may have been created. Sign in to check, then create a new recovery phrase in Settings → Open security settings → Recovery phrase → Reissue recovery phrase.";

function invitationGone(err: unknown): boolean {
  return isCapabilityUnavailable(err) || err instanceof ApiError && err.isApiResponse && (err.status === 404 || err.status === 410
    || (err.detail as { code?: string } | undefined)?.code === "invitation_unavailable");
}

function invitationError(err: unknown): string {
  if (err instanceof ApiError) {
    const detail = err.detail as { code?: string; message?: string } | undefined;
    if (detail?.code === "invitation_unavailable" || isCapabilityUnavailable(err)) return INVITATION_UNAVAILABLE;
    if (detail?.code === "invitation_record_too_large") return "This record is too large to hand over in one step. Ask the person who invited you for help.";
    return friendlyClaimError(codeErrorMessage(err) ?? detail?.message ?? err.message);
  }
  return err instanceof NetworkError ? err.message : "Could not complete this invitation. Please try again.";
}

type RegistrationInput = Omit<Schemas["RegisterAndAcceptRequest"], "token">;

/** All invite mutations require an explicit click and independent recipient inbox proof.
 *  The bootstrap opened the mailed link: an offer (`#token=<offer>`) or an inbox
 *  proof (`#token=<proof>&challenge_id=…&mode=…`, or a former compound fragment). Every
 *  request carries the in-memory handle; none carries the raw invitation or proof token.
 *  The proof's challenge id and mode only choose what to show; the server checks them. */
export function AcceptInvitePage() {
  const cap = useCapability("invite");
  const hints = cap.invite;
  const navigate = useNavigate();
  const { login, completeTwofa, completePasskeyFactor, refreshUser, user, sessionUnverified } = useAuth();

  const [choice, setChoice] = useState<"create" | "login">(() => hints?.mode === "existing" ? "login" : "create");
  // A proof handle already carries its inbox proof; `viaHandle` replaces sending a code.
  const [proof, setProof] = useState<{ id: string; mode: "create" | "existing"; viaHandle?: boolean; explicitMode?: boolean } | null>(() =>
    hints ? { id: hints.challengeId, viaHandle: true, mode: hints.mode === "existing" ? "existing" : "create", explicitMode: hints.mode !== null } : null);
  const [registration, setRegistration] = useState<RegistrationInput | null>(null);
  const [lostOutcome, setLostOutcome] = useState<"join" | "graduation" | null>(null);
  const [handoverAccount, setHandoverAccount] = useState(false);
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string>();
  const [restartInvitation, setRestartInvitation] = useState(false);
  // Recorded like any account. An invitee or a graduate is NEVER refused by country —
  // cross-border families are legitimate, and refusing a graduate would strand them from
  // records that are already theirs.
  const [country, setCountry] = useState(guessCountryCode() ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [challenge, setChallenge] = useState<string | null>(null);
  const [passkeyChallenge, setPasskeyChallenge] = useState<string | null>(null);
  // Offer a direct retry only after acceptance failed with a held session.
  const [signedIn, setSignedIn] = useState(false);
  const [acceptOutcomeUnknown, setAcceptOutcomeUnknown] = useState(false);
  const [joinRecovery, setJoinRecovery] = useState<{ previousUser: Me | null } | null>(null);
  const [createdEmail, setCreatedEmail] = useState<string | null>(null);
  const [pendingRole, setPendingRole] = useState<Role | null>(null);
  const [recoveryCode, setRecoveryCode] = useState<string | null>(null);
  const retry = useAuthRetry();
  const retryRef = useRef(retry);
  retryRef.current = retry;
  // The new login's ceremony on a server whose logins never send their password: memory only.
  const ceremony = useRef<OpaqueInviteCeremony | null>(null);
  const dropCeremony = () => { ceremony.current?.discard(); ceremony.current = null; };
  useEffect(() => () => { ceremony.current?.discard(); }, []);

  const lookup = useQuery({
    queryKey: capabilityKey(cap, "invite-preview"),
    queryFn: () => cap.withHandle((handle) => api.lookupInvitation(handle)),
    enabled: cap.status === "ready",
    retry: false,
    // Keep fetched metadata when accept spends the token, but retry a failed initial lookup.
    staleTime: (query) => query.state.data === undefined ? 0 : "static",
  });
  const data = lookup.data;
  const graduation = data?.kind === "graduation";
  const matchingSession = !!user && user.email.toLowerCase() === data?.email?.toLowerCase();
  const existing = signedIn || (matchingSession && !graduation);
  const existingProof = proof?.explicitMode ? proof.mode === "existing" : proof?.mode === "existing" || existing;
  const creating = !!data?.valid && choice === "create" && !existing && !proof;
  const accountAcceptance = useAccountAcceptance(creating);
  // A mailed proof link for a NEW login: on a server whose logins never send their password it
  // cannot be finished here, so the password field is not offered at all.
  const linkMode = useServerPasswordMode(cap.status === "ready" && !!proof?.viaHandle && !existingProof);

  useEffect(() => {
    if (signedIn && !user && !sessionUnverified) {
      setSignedIn(false);
      setProof(null);
      setChoice("login");
      setAcceptOutcomeUnknown(false);
      setJoinRecovery(null);
      setError("Sign in again to continue.");
    }
  }, [signedIn, user, sessionUnverified]);

  useEffect(() => {
    if (!joinRecovery || !user || user === joinRecovery.previousUser || user.email.toLowerCase() !== data?.email?.toLowerCase()) return;
    const unit = user.units.find((unit) => unit.id === data?.family_id);
    if (!unit) return;
    setJoinRecovery(null);
    setAcceptOutcomeUnknown(false);
    setError(null);
    const pending = pendingMembershipRole(unit.pending_role);
    if (pending) setPendingRole(pending);
    else navigate("/", { replace: true });
  }, [data?.email, data?.family_id, joinRecovery, navigate, user]);

  useEffect(() => {
    if (!createdEmail) return;
    // AuthProvider owns the single /me read. Keep the offered role if it could not be read.
    const pending = user && user.email === createdEmail
      ? pendingMembershipRole(user.units[0]?.pending_role)
      : pendingRole;
    setPendingRole(pending);
    if (!pending) navigate("/", { replace: true });
  }, [createdEmail, navigate, pendingRole, user]);

  // Await the user refresh BEFORE navigating: "/" is a protected route, so going
  // there with a not-yet-loaded user would flash through /login.
  const finish = async () => {
    await refreshUser();
    navigate("/", { replace: true });
  };

  const start = async (snapshot?: RegistrationInput) => {
    if (snapshot) {
      // The mode is read before any credential is sent. In the new mode the password stays
      // here: the server gets a blinded element, and later the keys built in this tab.
      if (await serverRequiresOpaque()) {
        dropCeremony();
        const key = (cap as { clientKey?: () => string | null | undefined }).clientKey?.() ?? null;
        const next = await startOpaqueInvitation({
          withHandle: cap.withHandle,
          kind: graduation ? "graduation" : "join",
          email: data!.email!,
          password: snapshot.password,
          displayName: snapshot.display_name ?? undefined,
          country: snapshot.country,
          acceptance: snapshot.acceptance,
          graduationKey: key,
        });
        ceremony.current = next;
        setProof({ id: next.challengeId, mode: "create" });
        return;
      }
      const res = await cap.withHandle((handle) =>
        graduation ? api.registerAndGraduate(handle, snapshot) : api.registerAndAccept(handle, snapshot));
      setProof({ id: res.challenge_id, mode: "create" });
    } else {
      setSignedIn(true);
      const res = await cap.withHandle((handle) => api.startInvitationAccept(handle));
      setProof({ id: res.challenge_id, mode: "existing" });
    }
  };

  const startAfterLogin = async () => {
    setSignedIn(true);
    if (hints) {
      // A mailed proof link already proves the inbox: after normal sign-in it is accepted
      // as is. No new ceremony starts, and none could: the link carries no offer.
      setProof({ id: hints.challengeId, viaHandle: true, mode: "existing", explicitMode: true });
      return;
    }
    setProof(null);
    setRegistration(null);
    setPassword("");
    await start();
  };

  const restartAfterPasswordRefusal = (err: unknown) => {
    const issue = err instanceof ApiError ? passwordPolicyError(err.status, err.detail) : null;
    // A proof link holds no offer to restart from; its refusal is shown where it happened.
    if (issue?.field !== "password" || hints) return false;
    // The proof binds this password. A replacement needs a fresh ceremony.
    setPassword(registration?.password ?? password);
    setProof(null); setRegistration(null);
    setPasswordError(issue.message);
    setRestartInvitation(true);
    return true;
  };

  const onContinue = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry(existing ? "accept" : "primary")) return;
    setBusy(true);
    setError(null);
    setPasswordError(undefined);
    let authenticated = existing;
    let expectedEpoch = sessionEpoch();
    try {
      if (existing) {
        await start();
      } else if (choice === "login") {
        const ch = await login(data!.email!, password);
        retry.clear("primary");
        expectedEpoch = sessionEpoch();
        if (typeof ch === "string") setChallenge(ch);
        else if (ch) {
          setPasskeyChallenge(ch.passkey);
          await runPasskeyFactor(ch.passkey);
        } else {
          authenticated = true;
          await startAfterLogin();
        }
      } else {
        if (!accountAcceptance.acceptance) return;
        const short = newPasswordLengthError(password);
        if (short && await serverRequiresOpaque()) { setPasswordError(short); return; }
        const snapshot = {
          password, country, acceptance: accountAcceptance.acceptance,
          display_name: data?.invited_name || graduation ? undefined : displayName,
        };
        setRegistration(snapshot);
        await start(snapshot);
      }
      retryRef.current.clear(authenticated ? "accept" : "primary");
    } catch (err) {
      if (sessionEpoch() !== expectedEpoch && !(err instanceof ApiError && err.authAttemptEpoch === sessionEpoch())) return;
      if (retryRef.current.record(authenticated ? "accept" : "primary", err)) return;
      accountAcceptance.refreshChangedPolicy(err);
      const issue = err instanceof ApiError ? passwordPolicyError(err.status, err.detail) : null;
      if (issue?.field === "password") setPasswordError(issue.message);
      else setError(err instanceof ApiError && err.status === 401
        ? authenticated ? "Sign in again to continue." : INVALID_SIGNIN
        : invitationError(err));
    } finally {
      setBusy(false);
    }
  };

  // Never throws: every outcome lands on the step, or moves on to the invitation.
  const runPasskeyFactor = async (ch: string) => {
    setError(null);
    let verified = false;
    let expectedEpoch = sessionEpoch();
    try {
      await completePasskeyFactor!(ch);
      retry.clear("factor");
      expectedEpoch = sessionEpoch();
      verified = true;
      await startAfterLogin();
      retryRef.current.clear("accept");
    } catch (err) {
      if (sessionEpoch() !== expectedEpoch && !(err instanceof ApiError && err.authAttemptEpoch === sessionEpoch())) return;
      if (retryRef.current.record(verified ? "accept" : "factor", err)) {
        if (verified) setSignedIn(true);
        return;
      }
      const restart = verified ? null : passkeyFactorRestartMessage(err);
      if (restart) setPasskeyChallenge(null);
      setError(restart ?? (!verified ? passkeyFactorMessage(err)
        : err instanceof ApiError ? friendlyClaimError(err.message) : invitationError(err)));
    } finally {
      if (verified) setPasskeyChallenge(null);
    }
  };

  const onRetryPasskey = async () => {
    if (!passkeyChallenge || busy || !retry.canRetry("factor")) return;
    setBusy(true);
    try {
      await runPasskeyFactor(passkeyChallenge);
    } finally {
      setBusy(false);
    }
  };

  const onVerify = async (code: string) => {
    if (!challenge || busy || !retry.canRetry("factor")) return;
    setBusy(true);
    setError(null);
    let verified = false;
    let expectedEpoch = sessionEpoch();
    try {
      await completeTwofa(challenge, code);
      retry.clear("factor");
      expectedEpoch = sessionEpoch();
      verified = true;
      await startAfterLogin();
      retryRef.current.clear("accept");
    } catch (err) {
      if (sessionEpoch() !== expectedEpoch && !(err instanceof ApiError && err.authAttemptEpoch === sessionEpoch())) return;
      if (retryRef.current.record(verified ? "accept" : "factor", err)) {
        if (verified) setSignedIn(true);
        return;
      }
      const restart = verified ? null : twoFactorRestartMessage(err);
      if (restart) setChallenge(null);
      setError(restart ?? (err instanceof ApiError ? friendlyClaimError(err.message) : invitationError(err)));
    } finally {
      if (verified) setChallenge(null);
      setBusy(false);
    }
  };

  const confirmProof = async (code?: string) => {
    if (!proof) return;
    setError(null);
    setPasswordError(undefined);
    // A proof handle supplies its own bound proof; an offer handle sends the mailed code.
    const credentials = proof.viaHandle ? {} : { code: code! };
    try {
      if (existingProof) {
        let unit;
        try {
          unit = await cap.withHandle((handle) => api.acceptInvitation(handle, { challenge_id: proof.id, ...credentials }));
        } catch (err) {
          const detail = err instanceof ApiError ? err.detail as { code?: string } : null;
          if (acceptOutcomeUnknown && data?.family_id && err instanceof ApiError &&
              (err.status === 404 || detail?.code === "invitation_unavailable" || detail?.code === "code_invalid")) {
            await refreshUser();
            setJoinRecovery({ previousUser: user });
          }
          throw err;
        }
        setAcceptOutcomeUnknown(false);
        setProof(null);
        const pending = pendingMembershipRole(unit.pending_role);
        if (pending) { await refreshUser(); setPendingRole(pending); }
        else await finish();
      } else {
        const graduationKey =
          (cap as { clientKey?: () => string | null | undefined }).clientKey?.() ?? null;
        let res: Awaited<ReturnType<typeof api.verifyInvitation>>;
        if (ceremony.current && !proof.viaHandle) {
          // The code completes the ceremony this tab started; the password is not sent.
          res = await ceremony.current.finish(code!);
          ceremony.current = null;
        } else if (await serverRequiresOpaque()) {
          // No ceremony in this tab (a mailed link opened elsewhere, or a reload): nothing here
          // can finish it, and the password is never posted to find that out.
          throw new ApiError(400, FINISH_WHERE_STARTED, { code: "invitation_error", message: FINISH_WHERE_STARTED }, true);
        } else {
          const verifyBody = {
            challenge_id: proof.id,
            password: registration?.password ?? password,
            ...credentials,
          };
          res = await cap.withHandle((handle) =>
            graduationKey
              ? api.verifyInvitation(handle, verifyBody, graduationKey)
              : api.verifyInvitation(handle, verifyBody),
          );
        }
        setProof(null);
        setPassword("");
        setRegistration(null);
        if (res.kind === "graduated") setRecoveryCode(res.recovery_code);
        else {
          try { await refreshUser(); } catch { /* A completed account survives a failed profile read. */ }
          setPendingRole(pendingMembershipRole(data?.role));
          setCreatedEmail(data!.email!);
        }
      }
    } catch (err) {
      if (!existingProof && restartAfterPasswordRefusal(err)) return;
      const detail = err instanceof ApiError ? err.detail as { code?: string } : null;
      if (detail?.code === "sign_in_required") {
        setProof(null); setRegistration(null); setPassword("");
        setAcceptOutcomeUnknown(false);
        if (graduation) setHandoverAccount(true);
        else {
          setChoice("login");
          setError("You already have an account. Sign in to accept this invitation.");
        }
        return;
      }
      if (err instanceof NetworkError || (err instanceof ApiError && err.status >= 500 && !err.isApiResponse)) {
        setAcceptOutcomeUnknown(true);
        throw new ApiError(400, UNKNOWN_OUTCOME, { code: "invitation_error", message: UNKNOWN_OUTCOME });
      }
      if (acceptOutcomeUnknown && (detail?.code === "invitation_unavailable" || isCapabilityUnavailable(err))) {
        setLostOutcome(graduation ? "graduation" : "join");
        setProof(null); setPassword(""); setRegistration(null);
        return;
      }
      if (err instanceof ApiError && err.status === 401) {
        setSignedIn(false); setProof(null); setChoice("login");
        setAcceptOutcomeUnknown(false); setJoinRecovery(null);
        setError("Sign in again to continue.");
        return;
      }
      accountAcceptance.refreshChangedPolicy(err);
      // Preserve the authoritative retry metadata for EmailCodeStep/link confirmation.
      if (authRetryFromError(err)) throw err;
      // EmailCodeStep preserves structured 400 details, and needs the same bounded mapping for 409/413.
      throw new ApiError(400, invitationError(err), { code: "invitation_error", message: invitationError(err) });
    }
  };

  // Acceptance spends the invite; keep its confirmation screen ahead of lookup validity.
  if (pendingRole) {
    return (
      <AuthLayout title="Role waiting for confirmation" subtitle={`Invited as ${roleLabel(pendingRole)}`}>
        <Card>
          <CardContent className="space-y-4 pt-5">
            <p className="text-sm text-muted-foreground">
              An owner must confirm your role. Until then, you can view this family's records but cannot change anything.
            </p>
            {user?.email_status === "unverified" && (
              <p className="text-sm text-muted-foreground"><Link to="/security" className="text-primary underline">{PENDING_EMAIL_SELF_COPY}</Link></p>
            )}
            <Button className="w-full" onClick={finish}>Continue</Button>
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  // The graduate is signed in and their invite is spent: a refetched lookup must not
  // replace the one-and-only showing of the recovery phrase with an invalid-link screen.
  if (recoveryCode) {
    return (
      <AuthLayout title="One last thing" subtitle="Keep this somewhere safe before you continue.">
        <Card>
          <CardContent className="pt-5">
            <RecoveryReveal code={recoveryCode} onContinue={finish} />
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  if (lostOutcome) {
    return <AuthLayout title="Check your account" subtitle="Sign in to check whether setup finished."><Card><CardContent className="space-y-4 pt-5">
      <p role="alert">{lostOutcome === "graduation" ? LOST_GRADUATION : MAY_HAVE_JOINED}</p>
      <Link to="/login" className="text-primary underline">Sign in</Link>
      {lostOutcome === "graduation" && <Link to="/help/recovery-and-access" className="text-primary underline">Recovery help</Link>}
    </CardContent></Card></AuthLayout>;
  }

  if (handoverAccount) {
    return <AuthLayout title="Handover unavailable" subtitle="Ask the person who invited you for help.">
      <Card><CardContent className="pt-5"><p role="alert">{HANDOVER_ACCOUNT}</p></CardContent></Card>
    </AuthLayout>;
  }

  if (cap.status !== "ready") {
    return (
      <AuthLayout title="Accept your invite" subtitle="Open the invite link from your email.">
        <Card>
          <CardContent className="pt-5 text-sm text-muted-foreground">
            <CapabilityStatus cap={cap} unavailable={<p>{INVITATION_UNAVAILABLE}</p>} />
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }
  if (lookup.isLoading) return <LoadingScreen />;
  // Only DossierMD's own "gone" ends the invitation; a limit or a failed read can be tried again.
  if (lookup.error && !data && !invitationGone(lookup.error)) {
    const limited = lookup.error instanceof ApiError && lookup.error.status === 429;
    return (
      <AuthLayout title="Accept your invite" subtitle="Your invitation has not been used.">
        <LoadError
          title={limited ? "Too many attempts" : "Couldn't check your invitation"}
          description={limited ? "Wait a few minutes, then try again." : "Check your connection and try again."}
          onRetry={() => void lookup.refetch()}
          retrying={lookup.isFetching}
        />
      </AuthLayout>
    );
  }
  if (!data || !data.valid) {
    return (
      <AuthLayout title="Invite unavailable" subtitle={INVITATION_UNAVAILABLE}>
        <Card>
          <CardContent className="pt-5 text-sm text-muted-foreground">
            Ask for a fresh invite link, or{" "}
            <a href="/login" className="font-medium text-primary hover:underline">
              sign in
            </a>
            .
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  const heading = graduation
    ? "Take ownership of your health record"
    : data.family_name
      ? `Join ${data.family_name}`
      : "Accept your invite";

  const subtitle = graduation
    ? data.invited_name && data.family_name
      ? `${data.family_name} has been keeping ${data.invited_name}’s health record. Confirm your inbox to move it into an account of your own.`
      : "Confirm your inbox to move your health record into an account of your own."
    : existing || choice === "login" ? `Sign in as ${data.email} to join.`
      : data.invited_name ? `Set a password for ${data.invited_name} (${data.email}).`
      : `Create your private login for ${data.email}.`;

  const resetProof = () => {
    retry.clear();
    dropCeremony();
    setProof(null); setRegistration(null); setPassword(""); setError(null);
    setPasswordError(undefined); setRestartInvitation(false);
    setAcceptOutcomeUnknown(false); setJoinRecovery(null);
  };

  return (
    <AuthLayout title={heading} subtitle={subtitle}>
      <Card>
        <CardContent className="pt-5">
          {/* Graduation sends a pending connection request and person suggestion.
              Preview sharing after both separate confirmations. */}
          {graduation && data.keep_connected && (
            <div className="space-y-2">
              <p className="text-sm font-medium">
                {data.family_name} will send your new family a connection request.
              </p>
              <p className="text-sm text-muted-foreground">
                Accept the request and confirm the person on the Connections page before sharing starts.
              </p>
              <ConnectionScopeNotice stage="link" otherFamilyName={data.family_name} />
            </div>
          )}
          {passkeyChallenge ? (
            <PasskeyFactorStep busy={busy} error={retry.message("factor") ?? error} onRetry={onRetryPasskey}
              retryDisabled={!retry.canRetry("factor")} retryLabel={retry.label("factor", "Use a passkey")}
              onBack={() => { clearPendingTwofaMuk(); retry.clear("factor"); setPasskeyChallenge(null); setError(null); }} />
          ) : challenge ? (
            <TwoFactorCodeStep busy={busy} error={retry.message("factor") ?? error} onVerify={onVerify}
              onBack={() => { clearPendingTwofaMuk(); retry.clear("factor"); setChallenge(null); setError(null); }}
              verifyLabel={retry.label("factor", "Verify")}
              retryDisabled={!retry.canRetry("factor")} />
          ) : proof && (!existingProof || existing) && (choice !== "login" || existing) ? (
            <div className="space-y-4">
              <p className="text-sm text-muted-foreground">Codes expire after 30 minutes. Request a new code if yours has expired.</p>
              {existingProof && <p>Confirm your email to accept this invitation.</p>}
              {proof.viaHandle && !existingProof && linkMode.mode === true ? (
                <p role="status" className="text-sm">{FINISH_WHERE_STARTED}</p>
              ) : proof.viaHandle ? (
                <form className="space-y-4" onSubmit={async (e) => {
                  e.preventDefault();
                  if (busy || !retry.canRetry("confirm")) return;
                  setBusy(true);
                  try { await confirmProof(); } catch (err) { if (!retry.record("confirm", err)) setError(invitationError(err)); } finally { setBusy(false); }
                }}>
                  {!existingProof && <Field label="Password" htmlFor="ai-link-password" hint="Enter the password you chose when you started this invitation.">
                    <Input id="ai-link-password" type="password" autoComplete="current-password" required value={password} onChange={e => setPassword(e.target.value)} />
                  </Field>}
                  <FormError message={retry.message("confirm") ?? error} />
                  <Button type="submit" disabled={busy || !retry.canRetry("confirm") || (!existingProof && !password)}>{retry.label("confirm", "Confirm and continue")}</Button>
                  {!existing && !graduation && hints?.mode !== "create" && <Button type="button" variant="link" disabled={busy} onClick={() => setChoice("login")}>Sign in</Button>}
                  {/* A proof link carries no offer to start a new ceremony from. */}
                  {hints ? <p className="text-sm text-muted-foreground">{REOPEN_INVITATION}</p>
                    : <Button type="button" variant="link" disabled={busy} onClick={resetProof}>Start again</Button>}
                </form>
              ) : <EmailCodeStep email={data.email!} sentCopy={inviteProofSentCopy(data.email!)} submitLabel="Confirm and continue"
                resendSuccessCopy="Check your inbox and use the newest code you've received. Delivery may be delayed or limited."
                onSubmit={confirmProof} onResend={async () => {
                  try { await start(proof.mode === "create" ? registration! : undefined); }
                  catch (err) { if (proof.mode !== "create" || !restartAfterPasswordRefusal(err)) throw err; }
                }}
                onBack={resetProof} backLabel="Start again" />}
            </div>
          ) : (
          <form
            onSubmit={onContinue}
            className="space-y-4"
          >
            <Field label="Email" htmlFor="ai-email">
              <Input id="ai-email" value={data.email ?? ""} disabled />
            </Field>
            <p className="text-sm text-muted-foreground">This invitation is for {data.email}. If that address is wrong, ask the person who invited you for a new link.</p>
            {existing && <p>Confirm your email to accept this invitation.</p>}
            {proof?.mode === "existing" && !existing && <p>Sign in to the account that requested this code before you confirm.</p>}
            {/* The invite already names this person — show it (read-only), don't ask. */}
            {creating && data.invited_name && (
              <Field label="Name" htmlFor="ai-name-fixed">
                <Input id="ai-name-fixed" value={data.invited_name} disabled />
              </Field>
            )}
            {/* Graduation takes the name from the person record, so it never asks for one. */}
            {creating && !graduation && !data.invited_name && (
              <Field label="Your name" htmlFor="ai-name">
                <Input
                  id="ai-name"
                  required
                  autoFocus
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="e.g. Sam Carter"
                />
              </Field>
            )}
            {/* Only when this actually creates an account — logging an existing account in
                to accept an invite already has a country on file. */}
            {creating && (
              <CountryField
                id="ai-country"
                value={country}
                onChange={setCountry}
                className="w-full"
                hint="Where you live. Affects regional defaults and which features are available."
              />
            )}
            {!existing && (creating ? (
              <NewPasswordField id="ai-pass" label="Password" value={password}
                onChange={(e) => { setPassword(e.target.value); setPasswordError(undefined); }} error={passwordError} />
            ) : (
              <Field label="Password" htmlFor="ai-pass">
                <Input id="ai-pass" type="password" required autoComplete="current-password"
                  value={password} onChange={(e) => setPassword(e.target.value)} />
              </Field>
            ))}
            {creating && restartInvitation && <p className="text-sm text-muted-foreground">Choose a different password, then start again to get a new code.</p>}
            {creating && <AccountAcceptanceFields state={accountAcceptance} disabled={busy} />}
            <FormError message={retry.message(existing ? "accept" : "primary") ?? error} />
            <Button type="submit" className="w-full" disabled={busy || !retry.canRetry(existing ? "accept" : "primary") || (creating && (!country || !accountAcceptance.acceptance))}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              {retry.label(existing ? "accept" : "primary", "Continue")}
            </Button>
            {!existing && !graduation && proof?.mode !== "existing" && <Button type="button" variant="link" disabled={busy} onClick={() => { setChoice(choice === "create" ? "login" : "create"); setError(null); }}>
              {choice === "create" ? "Sign in" : "Create account"}
            </Button>}
          </form>
          )}
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
