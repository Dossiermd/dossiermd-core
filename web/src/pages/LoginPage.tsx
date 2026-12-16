import { OwnerCodeFields } from "@/components/OwnerCodeFields";
import { useOwnerAdmission } from "@/lib/useOwnerAdmission";
import { Eye, EyeOff, KeyRound } from "lucide-react";
import { useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { PasskeyFactorStep, passkeyFactorMessage, passkeyFactorRestartMessage } from "@/components/PasskeyFactorStep";
import { TwoFactorCodeStep, twoFactorRestartMessage } from "@/components/TwoFactorCodeStep";
import { AuthLayout } from "@/components/AuthLayout";
import { useSignupOpen } from "@/components/AccountAcceptanceFields";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { LoadingScreen, Spinner } from "@/components/ui/feedback";
import { RegionSelector } from "@/components/RegionSelector";
import { RecoveryWaitingNotice } from "@/components/RecoveryWaitingNotice";
import { ApiError, NetworkError } from "@/lib/api";
import { clearPendingTwofaMuk } from "@/lib/vaultCustody";
import { ERASURE_COPY } from "@/lib/erasure";
import { INVALID_SIGNIN, PASSKEY_CANCELLED } from "@/lib/authMessages";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { useAuth } from "@/providers/AuthProvider";
import { eeWeb } from "#extension/web";

/** What a failed sign-in step says: DossierMD's own answer, or "Can't reach DossierMD" when it never
 *  answered. Only a real refusal gets [refused] — a sign-in that never arrived is not a wrong
 *  password, and a 2FA code dropped on the wire is not an invalid one. Twin of Android
 *  `MainViewModel.signInFailed`. */
function signInError(err: unknown, refused: string): string {
  return err instanceof ApiError || err instanceof NetworkError ? err.message : refused;
}

export function LoginPage({ onDemoIntent }: { onDemoIntent?: () => void }) {
  const { login, completeTwofa, completePasskeyFactor, loginWithPasskey, sessionMessage, user, loading } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string })?.from ?? "/";

  const [email, setEmail] = useState((location.state as { email?: string })?.email ?? "");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // When the account has 2FA, login returns a challenge and we show a code step.
  const [challenge, setChallenge] = useState<string | null>(null);
  // An account whose only factor is a passkey gets this challenge from the password step instead.
  const [passkeyChallenge, setPasskeyChallenge] = useState<string | null>(null);
  const [showPassword, setShowPassword] = useState(false);
  const [showSecretKey, setShowSecretKey] = useState(false);
  const [secretKey, setSecretKey] = useState("");
  const retry = useAuthRetry();
  const owner = useOwnerAdmission(email, "primary");
  const signupOpen = useSignupOpen();

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || owner.busy || (!owner.ready && !retry.canRetry("password"))) return;
    setBusy(true);
    setError(null);
    try {
      const proof = owner.take();
      const skArg = showSecretKey && secretKey.trim() ? secretKey.trim() : undefined;
      const ch = skArg
        ? await login(email, password, proof, skArg)
        : proof
          ? await login(email, password, proof)
          : await login(email, password);
      retry.clear("password");
      if (typeof ch === "string") {
        setChallenge(ch);
      } else if (ch) {
        setPasskeyChallenge(ch.passkey);
        await runPasskeyFactor(ch.passkey);
      } else {
        owner.clear();
      navigate(from, { replace: true });
      }
    } catch (err) {
      if (!retry.record("password", err)) setError(err instanceof ApiError && err.status === 401
        ? INVALID_SIGNIN : signInError(err, "Could not sign in. Please try again."));
    } finally {
      setBusy(false);
    }
  };

  // Reaches the same place /2fa/verify does. Never throws: every outcome lands on the step.
  const runPasskeyFactor = async (ch: string) => {
    setError(null);
    try {
      await completePasskeyFactor!(ch);
      retry.clear();
      owner.clear();
      navigate(from, { replace: true });
    } catch (err) {
      if (retry.record("factor", err)) return;
      const restart = passkeyFactorRestartMessage(err);
      if (restart) {
        clearPendingTwofaMuk();
        setPasskeyChallenge(null);
      }
      setError(restart ?? passkeyFactorMessage(err));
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
    try {
      await completeTwofa(challenge, code.trim());
      retry.clear();
      owner.clear();
      navigate(from, { replace: true });
    } catch (err) {
      if (retry.record("factor", err)) return;
      const restart = twoFactorRestartMessage(err);
      if (restart) {
        clearPendingTwofaMuk();
        setChallenge(null);
      }
      setError(restart ?? signInError(err, "Invalid code. Try again."));
    } finally {
      setBusy(false);
    }
  };

  if (loading) return <LoadingScreen />;
  // Signed in here only after a demo attempt (LoginRoute); the hosted edition says why.
  const recordNotice = eeWeb.LoginRecordNotice ? <eeWeb.LoginRecordNotice /> : (
    <p className="text-center text-sm"><Link to="/" className="text-primary underline">Return to my record</Link></p>
  );

  return (
    <AuthLayout
      brand
      title="Welcome back"
      subtitle={user ? "Your health space is already open in this browser." : "Sign in to your private health space."}
      footer={
        !user && <>
          {signupOpen && <>
            New here?{" "}
            <Link to="/register" className="font-medium text-primary hover:underline">
              Create an account
            </Link>
            {" · "}
          </>}
          <Link to="/docs" className="font-medium text-primary hover:underline">
            How it works
          </Link>
          {eeWeb.ContactLink && <>
            {" · "}
            <eeWeb.ContactLink className="font-medium text-primary hover:underline">
              Contact support
            </eeWeb.ContactLink>
          </>}
          <div className="mt-3">
            <RegionSelector />
          </div>
        </>
      }
    >
      <Card>
        <CardContent className="pt-5">
          {new URLSearchParams(location.search).has("closed") && (
            <p role="status" aria-live="polite" className="mb-4 text-sm">
              {ERASURE_COPY.closed}
            </p>
          )}
          {user ? recordNotice : passkeyChallenge ? (
            <PasskeyFactorStep busy={busy} error={retry.message("factor") ?? error} onRetry={onRetryPasskey}
              retryDisabled={!retry.canRetry("factor")} retryLabel={retry.label("factor", "Use a passkey")}
              onBack={() => { clearPendingTwofaMuk(); owner.clear(); retry.clear("factor"); setPasskeyChallenge(null); setError(null); }} />
          ) : challenge ? (
            <TwoFactorCodeStep busy={busy} error={retry.message("factor") ?? error} onVerify={onVerify}
              retryDisabled={!retry.canRetry("factor")} verifyLabel={retry.label("factor", "Verify")}
              onBack={() => { clearPendingTwofaMuk(); owner.clear(); retry.clear("factor"); setChallenge(null); setError(null); }} />
          ) : (
          <form onSubmit={onSubmit} className="space-y-4">
            <Field label="Email" htmlFor="email">
              <Input
                id="email"
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </Field>
            <Field label="Password" htmlFor="password">
              <div className="relative">
                <Input
                  id="password"
                  type={showPassword ? "text" : "password"}
                  autoComplete="current-password"
                  required
                  className="pr-10"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((v) => !v)}
                  aria-label={showPassword ? "Hide password" : "Show password"}
                  className="absolute inset-y-0 right-0 grid w-10 place-items-center text-muted-foreground hover:text-foreground"
                >
                  {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </Field>
            {showSecretKey ? (
              <Field label="Secret Key (strict mode)" htmlFor="secret-key">
                <Input
                  id="secret-key"
                  type="text"
                  autoComplete="off"
                  spellCheck={false}
                  placeholder="DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX"
                  className="font-mono text-xs uppercase"
                  value={secretKey}
                  onChange={(e) => setSecretKey(e.target.value)}
                />
              </Field>
            ) : (
              <div className="text-right">
                <button
                  type="button"
                  onClick={() => setShowSecretKey(true)}
                  className="text-xs text-muted-foreground hover:text-foreground underline"
                >
                  Use a Secret Key
                </button>
              </div>
            )}
            {sessionMessage && <p role="status" className="text-sm text-muted-foreground">{sessionMessage}</p>}
            <FormError message={error} />
            <FormError message={retry.message("password")} />
            <FormError message={retry.message("passkey")} />
            {error === INVALID_SIGNIN || !retry.canRetry("password") ? <Link to="/forgot" className="text-sm text-primary underline">Reset password</Link> : null}
            <Button type="submit" className="w-full" disabled={busy || owner.busy || (!owner.ready && !retry.canRetry("password"))} aria-busy={busy}>
              {busy && <Spinner decorative className="size-4 text-primary-foreground" />}
              {retry.label("password", "Sign in")}
            </Button>
            <OwnerCodeFields owner={owner} disabled={busy} />
            <Button
              type="button"
              variant="outline"
              className="w-full"
              disabled={busy || owner.busy || !retry.canRetry("passkey")}
              onClick={async () => {
                if (busy || owner.busy || !retry.canRetry("passkey")) return;
                setError(null);
                setBusy(true);
                try {
                  const ch = await loginWithPasskey(email || undefined);
                  retry.clear("passkey");
                  if (ch) {
                    setChallenge(ch);
                    return;
                  }
                  // As the password sign-in does. When the /me behind it couldn't be read the
                  // session is held unverified with no user, so this route never redirects by
                  // itself — the form just sat there over a saved session.
                  owner.clear();
      navigate(from, { replace: true });
                } catch (e) {
                  if (!retry.record("passkey", e)) setError(signInError(e, PASSKEY_CANCELLED));
                } finally {
                  setBusy(false);
                }
              }}
            >
              <KeyRound className="size-4" /> {retry.label("passkey", "Sign in with a passkey")}
            </Button>
            {eeWeb.LoginDemoEntry && (
              <eeWeb.LoginDemoEntry busy={busy} setBusy={setBusy} setError={setError} onDemoIntent={onDemoIntent} />
            )}
            <p className="text-center text-sm">
              <Link to="/forgot" className="text-muted-foreground hover:text-foreground">
                Forgot password?
              </Link>
            </p>
            <RecoveryWaitingNotice />
          </form>
          )}
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
