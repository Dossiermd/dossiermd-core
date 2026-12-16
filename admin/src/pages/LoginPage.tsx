import { type FormEvent, useState } from "react";
import { OperatorFactorPrompt } from "@/components/OperatorFactorPrompt";
import { Button, Card, Field, Input } from "@/components/ui";
import {
  api,
  ApiError,
  assertOperatorPasskey,
  createOperatorPasskey,
  type OperatorChallenge,
} from "@/lib/api";
import { OperatorFactorError } from "@/lib/operatorFactors";
import { useAuth } from "@/providers/AuthProvider";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";

// Password, then the operator passkey (user verification). A password alone never
// signs in. An operator without a passkey enrolls one with the one-use code the command line
// wrote (`create-admin`, `issue-admin-enrollment` or `reset-admin-factor`).
type Step = "password" | "factor" | "enroll" | "enroll-factor";
const CAPABILITY_LENGTH = 43;
export const RECOVERY_COPY =
  "Lost your passkey? Ask another super admin to reset your operator passkey, or use the offline operator recovery command. Email reset cannot restore operator access.";

function message(err: unknown, fallback: string): string {
  return err instanceof ApiError || err instanceof OperatorFactorError ? err.message : fallback;
}

export function LoginPage() {
  const { login, completeFactor, sessionMessage } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [capability, setCapability] = useState("");
  const [step, setStep] = useState<Step>("password");
  const [challenge, setChallenge] = useState<OperatorChallenge | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [promptError, setPromptError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // The one-use enrollment code never outlives its step: Back, Cancel and success clear it,
  // and unmounting discards the component state that holds it.
  function restart(note: string | null = null) {
    setCapability("");
    setStep("password");
    setChallenge(null);
    setPromptError(null);
    setNotice(note);
  }

  async function submitPassword(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const next = await login(email, password);
      if ("kind" in next) {
        setStep("enroll");
      } else {
        setChallenge(next);
        setStep("factor");
      }
    } catch (err) {
      setError(message(err, "Sign-in failed"));
    } finally {
      setBusy(false);
    }
  }

  async function submitCapability(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      setChallenge(await api.operatorEnrollmentOptions(email, password, capability.trim()));
      setStep("enroll-factor");
    } catch (err) {
      setError(message(err, "The enrollment code could not be used"));
    } finally {
      setBusy(false);
    }
  }

  // Both run from the prompt's accept click: the authenticator starts inside the gesture.
  function confirmPasskey() {
    if (!challenge || busy) return;
    setPromptError(null);
    setBusy(true);
    assertOperatorPasskey(challenge)
      .then((credential) => completeFactor(challenge, credential))
      .catch((err) => setPromptError(message(err, "Sign-in failed")))
      .finally(() => setBusy(false));
  }

  function addPasskey() {
    if (!challenge || busy) return;
    setPromptError(null);
    setBusy(true);
    createOperatorPasskey(challenge)
      .then((credential) => api.operatorEnrollmentComplete(challenge, credential))
      .then(() => {
        restart("Passkey added. Sign in to continue.");
      })
      .catch((err) => setPromptError(message(err, "The passkey could not be added")))
      .finally(() => setBusy(false));
  }

  return (
    <div className="flex min-h-screen items-center justify-center px-4">
      <Card className="w-full max-w-sm">
        <div className="mb-6 flex flex-col items-center gap-2 text-center">
          <BrandMark boxed size={40} />
          <h1 className="text-xl font-bold">Operator console</h1>
          <p className="text-sm text-muted-foreground">
            Sign in with your admin account and its passkey. This is separate from patient logins.
          </p>
        </div>
        {sessionMessage && <p role="status">{sessionMessage}</p>}
        {notice && (
          <p role="status" className="mb-4 text-sm">
            {notice}
          </p>
        )}
        {step === "enroll" ? (
          <form onSubmit={submitCapability} className="space-y-4">
            <h2 className="text-base font-semibold">Add your operator passkey</h2>
            <p className="text-sm text-muted-foreground">
              This account has no passkey yet. Enter the one-use enrollment code from the file the
              command line created. The code is valid for 10 minutes.
            </p>
            <Field label="Enrollment code" htmlFor="enrollment-code">
              <Input
                id="enrollment-code"
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={capability}
                onChange={(e) => setCapability(e.target.value)}
                minLength={CAPABILITY_LENGTH}
                maxLength={CAPABILITY_LENGTH}
                required
              />
            </Field>
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
            <div className="flex gap-2">
              <Button type="button" variant="outline" onClick={() => restart()}>
                Back
              </Button>
              <Button type="submit" className="flex-1" disabled={busy}>
                {busy ? "Checking…" : "Continue"}
              </Button>
            </div>
          </form>
        ) : (
          <form onSubmit={submitPassword} className="space-y-4">
            <Field label="Email" htmlFor="email">
              <Input
                id="email"
                type="email"
                autoComplete="username"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
            </Field>
            <Field label="Password" htmlFor="password">
              <Input
                id="password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </Field>
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
            <Button type="submit" className="w-full" disabled={busy}>
              {busy ? "Signing in…" : "Sign in"}
            </Button>
            <p className="text-xs text-muted-foreground">{RECOVERY_COPY}</p>
          </form>
        )}
      </Card>
      {step === "factor" && (
        <OperatorFactorPrompt
          title="Confirm it's you"
          description="Use your operator passkey. Your device will ask you to verify with a PIN, fingerprint or face."
          actionLabel="Use passkey"
          busy={busy}
          error={promptError}
          onAccept={confirmPasskey}
          onCancel={() => restart()}
        />
      )}
      {step === "enroll-factor" && (
        <OperatorFactorPrompt
          title="Add your operator passkey"
          description="Your device will create a passkey for this console. It must verify you with a PIN, fingerprint or face."
          actionLabel="Create passkey"
          busy={busy}
          error={promptError}
          onAccept={addPasskey}
          onCancel={() => restart()}
        />
      )}
    </div>
  );
}
