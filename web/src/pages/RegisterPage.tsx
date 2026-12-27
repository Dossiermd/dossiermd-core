import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { RegionSelector } from "@/components/RegionSelector";
import { AuthLayout } from "@/components/AuthLayout";
import { AccountAcceptanceFields, useAccountAcceptance } from "@/components/AccountAcceptanceFields";
import { CountryField } from "@/components/CountryField";
import { NewPasswordField } from "@/components/NewPasswordField";
import { passwordPolicyError } from "@/lib/authMessages";
import { EmailCodeStep } from "@/components/EmailCodeStep";
import { guessCountryCode } from "@/lib/countryGuess";
import { isCountryCode } from "@/lib/countries";
import { europeSteer, regionRedirect, setStoredRegionId, usSteer } from "@/lib/regions";
import { RecoveryReveal, useRegistrationRecovery } from "@/components/RecoveryReveal";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError, type PendingOpaqueSignup } from "@/lib/api";
import { isVerificationSent } from "@/lib/emailVerification";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { eeWeb } from "#extension/web";

export function RegisterPage() {
  const accountAcceptance = useAccountAcceptance();
  const [searchParams] = useSearchParams();
  // A first-owner setup link (`python -m app.cli bootstrap-owner`) opens a closed sign-up once.
  // Its token rides in the fragment, kept in memory and taken off the address bar at once.
  const location = useLocation();
  const [setupToken] = useState(() => new URLSearchParams(location.hash.slice(1)).get("setup"));
  useEffect(() => {
    if (setupToken) window.history.replaceState(window.history.state, "", location.pathname + location.search);
    // Once, on arrival: the token is already in memory.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const signupClosed = setupToken ? null : (accountAcceptance.policy?.signup_closed_message ?? null);
  // Referral capture is hosted (`#extension/web`): a build without an extension sends no code and shows no notice.
  const { signupReferral, signupPlan } = eeWeb;
  const referralCode = signupReferral?.code(searchParams) ?? null;
  const planDestination = signupPlan?.destination(searchParams) ?? "/";
  const { recoveryCode, keysNotStored, completeRegistration, onContinue } = useRegistrationRecovery(planDestination);

  // email may be pre-filled from a ?email= param (the marketing site's email-capture CTA
  // hands it over so signup starts with one field already done).
  // Country carries across a region switch, else comes from the DEVICE (timezone, then
  // language) — never the IP address. The guess stays visible and editable.
  const queryCountry = searchParams.get("country");
  const [form, setForm] = useState({
    display_name: "",
    email: searchParams.get("email") ?? "",
    password: "",
    family_name: "",
    country: isCountryCode(queryCountry) ? queryCountry!.toUpperCase() : guessCountryCode() ?? "",
  });
  const [error, setError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string>();
  const [restartSignup, setRestartSignup] = useState(false);
  const [busy, setBusy] = useState(false);
  const retry = useAuthRetry();
  // The code step. `ceremony` is the sign-up waiting for its code: its keys were built in this
  // tab and live in memory only, so the code is entered here. Without one (a server that is not
  // in the new mode answered in the password-era shape) the password-era code step runs.
  const [pending, setPending] = useState<{ email: string; ceremony: PendingOpaqueSignup | null } | null>(null);
  const leaveCodeStep = () => { pending?.ceremony?.discard(); setPending(null); };
  // Leaving the page ends the ceremony: its keys are wiped, never kept to wait for the code.
  const ceremony = useRef<PendingOpaqueSignup | null>(null);
  ceremony.current = pending?.ceremony ?? null;
  useEffect(() => () => ceremony.current?.discard(), []);
  // Set when this server does not serve this country — shown against the field, so nobody
  // fills in a password and a family name before finding out.
  const [unavailable, setUnavailable] = useState<string | null>(null);
  const steer = europeSteer(window.location.host, form.country) ?? usSteer(window.location.host, form.country);

  const switchRegion = () => {
    if (!steer) return;
    setStoredRegionId(steer.id);
    const params = new URLSearchParams(searchParams);
    for (const key of ["email", "display_name", "family_name", "password"]) params.delete(key);
    params.set("country", form.country);
    const target = regionRedirect(window.location.host, steer.id, `/register?${params}`);
    if (target) window.location.assign(target);
  };

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value }));

  // Ask whether we serve this country as soon as one is chosen. A failed check NEVER
  // blocks signup — the server is the authority and refuses on its own if it must.
  useEffect(() => {
    const code = form.country;
    if (!code) {
      setUnavailable(null);
      return;
    }
    let cancelled = false;
    api
      .countryAvailability(code)
      .then((res) => {
        if (!cancelled) setUnavailable(res.available ? null : res.message);
      })
      .catch(() => {
        if (!cancelled) setUnavailable(null);
      });
    return () => {
      cancelled = true;
    };
  }, [form.country]);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry("register") || !accountAcceptance.acceptance) return;
    setBusy(true);
    setError(null);
    setPasswordError(undefined);
    if (referralCode) signupReferral?.remember(form.email, referralCode);
    try {
      const res = await api.opaqueRegister({
        ...form,
        acceptance: accountAcceptance.acceptance,
        setup_token: setupToken,
      });
      retry.clear("register");
      if (isVerificationSent(res)) {
        signupPlan?.remember(form.email, searchParams);
        setPending({ email: form.email, ceremony: res.legacy ? null : res });
      } else {
        completeRegistration(res);
      }
    } catch (err) {
      if (retry.record("register", err)) return;
      accountAcceptance.refreshChangedPolicy(err);
      // 451 = this server does not serve the declared country. It belongs against the field, not
      // in the generic error line — and it can land here even after a green pre-check if
      // an operator changed the policy in between.
      const issue = err instanceof ApiError ? passwordPolicyError(err.status, err.detail) : null;
      if (issue) {
        setPasswordError(issue.message);
      } else if (err instanceof ApiError && err.status === 451) {
        const detail = err.detail as { message?: string } | undefined;
        setUnavailable(detail?.message ?? err.message);
      } else {
        setError(err instanceof ApiError ? err.message : "Could not create your account.");
      }
    } finally {
      setBusy(false);
    }
  };

  if (recoveryCode) {
    return (
      <AuthLayout title="One last thing" subtitle="Keep this somewhere safe before you continue.">
        <Card>
          <CardContent className="space-y-4 pt-5">
            {keysNotStored && (
              <p role="status" className="text-sm text-muted-foreground">
                Your account is ready, but this browser couldn't keep your encryption keys. After you
                continue, you may be asked for your password to unlock them.
              </p>
            )}
            <RecoveryReveal code={recoveryCode} onContinue={onContinue} />
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  if (pending) {
    return (
      <AuthLayout title="Check your email" subtitle="Enter the code to continue.">
        <Card>
          <CardContent className="pt-5">
            <EmailCodeStep
              email={pending.email}
              onSubmit={async (code) => {
                try {
                  // The mailed code completes the ceremony this tab started: the request
                  // carries the code and the keys built here, never the password.
                  const res = pending.ceremony
                    ? await pending.ceremony.finish(code)
                    : await api.verifySignup(pending.email, code, form.password);
                  signupPlan?.recall(pending.email);
                  completeRegistration(res);
                } catch (err) {
                  const issue = err instanceof ApiError ? passwordPolicyError(err.status, err.detail) : null;
                  const detailCode = err instanceof ApiError && err.status === 400
                    ? (err.detail as { code?: string } | null)?.code : undefined;
                  if (issue) {
                    leaveCodeStep();
                    setPasswordError(issue.message);
                    setRestartSignup(true);
                  } else if (detailCode === "account_policy_changed") {
                    leaveCodeStep();
                    accountAcceptance.refreshChangedPolicy(err);
                    setError((err as ApiError).message);
                  } else if (detailCode === "password_mismatch") {
                    leaveCodeStep();
                    setError("A newer sign-up for this address replaced yours, so that code no longer works. Select Create account to get a new code.");
                  } else if (detailCode === "signup_unavailable" || detailCode === "email_code_required") {
                    // The ceremony is spent (or was never this tab's): only a new start continues.
                    leaveCodeStep();
                    setError((err as ApiError).message);
                  } else {
                    throw err;
                  }
                }
              }}
              onResend={async () => { await api.resendSignup(pending.email); }}
              onBack={leaveCodeStep}
            />
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout
      title="Create your space"
      subtitle="Your medical data is encrypted with a key unique to your family."
      footer={
        <>
          Already have an account?{" "}
          <Link
            to="/login"
            state={planDestination !== "/" ? { from: planDestination } : undefined}
            className="font-medium text-primary hover:underline"
          >
            Sign in
          </Link>
          <div className="mt-3">
            <RegionSelector />
          </div>
        </>
      }
    >
      <Card>
        <CardContent className="pt-5">
          {/* The server takes invitations only (DM_SIGNUP_MODE=invite): say so instead of asking
              for anything it would refuse. An invitation link opens its own page. */}
          {signupClosed ? (
            <p role="status" data-testid="signup-closed" className="text-sm text-muted-foreground">{signupClosed}</p>
          ) : (
          <form onSubmit={onSubmit} className="space-y-4">
            {signupPlan && <signupPlan.Notice params={searchParams} />}
            <Field label="Your name" htmlFor="display_name">
              <Input id="display_name" autoComplete="name" required value={form.display_name} onChange={set("display_name")} />
            </Field>
            <Field
              label="What should we call your space?"
              htmlFor="family_name"
              hint="e.g. your surname or “The Marshalls”. You can add more later."
            >
              <Input id="family_name" required maxLength={200} value={form.family_name} onChange={set("family_name")} />
            </Field>
            <CountryField
              id="country"
              value={form.country}
              onChange={(country) => setForm((f) => ({ ...f, country }))}
              className="w-full"
              hint={
                unavailable
                  ? undefined
                  : "Where you live. Affects regional defaults and which features are available."
              }
              error={unavailable ?? undefined}
            />
            {steer && !unavailable && (
              <div role="status" className="space-y-2 rounded-lg border bg-muted/50 p-3 text-sm text-muted-foreground">
                {steer.id === "eu" ? (
                  <p>
                    You're signing up on our United States service, so your records would be stored in the US.{" "}
                    People in the UK, the EEA, Switzerland, the Crown Dependencies and Gibraltar usually use our Europe service, which keeps records in Europe.
                  </p>
                ) : (
                  <p>
                    You're signing up on our Europe service, so your records would be stored in Europe.{" "}
                    People in the United States usually use our United States service, which keeps records in the US.
                  </p>
                )}
                <Button type="button" variant="secondary" onClick={switchRegion}>
                  {steer.id === "eu" ? "Switch to Europe" : "Switch to United States"}
                </Button>
              </div>
            )}
            <Field label="Email" htmlFor="email">
              <Input id="email" type="email" autoComplete="email" required value={form.email} onChange={set("email")} />
            </Field>
            <NewPasswordField id="password" label="Password" value={form.password}
              onChange={(e) => { set("password")(e); setPasswordError(undefined); }} error={passwordError} />
            {restartSignup && <p className="text-sm text-muted-foreground">Choose a different password, then restart signup to get a new code.</p>}
            <AccountAcceptanceFields state={accountAcceptance} disabled={busy} />
            <FormError message={retry.message("register") ?? error} />
            {referralCode && signupReferral && <signupReferral.Notice />}
            <Button type="submit" className="w-full" disabled={busy || !retry.canRetry("register") || !form.country || !!unavailable || !accountAcceptance.acceptance}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              {retry.label("register", restartSignup ? "Restart signup" : "Create account")}
            </Button>
          </form>
          )}
        </CardContent>
      </Card>
      <p className="text-center text-xs text-muted-foreground">
        DossierMD's service can decrypt data to run features you use. Access goes through an audited boundary. Keep-private items are excluded from sharing and the assistant.{" "}
        <Link to="/help/how-encryption-works" className="font-medium text-primary hover:underline">
          How encryption works
        </Link>
      </p>
    </AuthLayout>
  );
}
