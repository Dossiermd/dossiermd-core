/**
 * The signed-in operator's own password and passkeys. Every change is confirmed with a fresh
 * passkey step-up. A new password and a removed passkey sign out every session, this one
 * included; the server decides all of it, and the operator CLI stays the way back in.
 */
import { KeyRound, Trash2 } from "lucide-react";
import { type FormEvent, useRef, useState } from "react";
import { PageHeader } from "@/components/AdminShell";
import { OperatorFactorPrompt } from "@/components/OperatorFactorPrompt";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import { Button, Card, Field, Input, Spinner } from "@/components/ui";
import {
  ApiError,
  api,
  clearTokens,
  createOperatorPasskey,
  NetworkError,
  type OperatorChallenge,
} from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { OperatorFactorError } from "@/lib/operatorFactors";
import type { Schemas } from "@/lib/schema";
import { useLoad } from "@/lib/useLoad";
import { useAuth } from "@/providers/AuthProvider";

export const PASSWORD_CHANGED = "Password changed. Sign in with your new password.";
export const PASSWORD_UNCONFIRMED =
  "We couldn't confirm the change. If you are signed out, try your new password first.";
export const PASSKEY_REMOVED = "Passkey removed. Sign in again.";
export const PASSKEY_NAME_INVALID = "Use a name without line breaks or control characters.";
export const PASSKEY_START_AGAIN = "The new passkey wasn't added. Start again.";
export const PASSKEY_UNCONFIRMED = "We couldn't confirm the change. Check the list of passkeys.";

function message(err: unknown, unconfirmed: string): string {
  if (err instanceof NetworkError) return unconfirmed;
  if (err instanceof ApiError) return err.detailMessage ?? err.message;
  return err instanceof OperatorFactorError ? err.message : "Something went wrong. Try again.";
}

function PasswordCard({ adminId }: { adminId: string }) {
  const stepUp = useStepUp();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (next !== again) {
      setError("The new passwords don't match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const done = await stepUp("own_password", adminId, "change your password", (receipt) =>
        api
          .changePassword({ current_password: current, new_password: next }, receipt)
          .then(() => true),
      );
      if (done === undefined) return; // cancelled: nothing was sent
      toast(PASSWORD_CHANGED);
      clearTokens(); // the server ended this session too
    } catch (err) {
      setError(message(err, PASSWORD_UNCONFIRMED));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <h2 className="font-semibold">Password</h2>
      <p className="mt-1 text-sm text-muted-foreground">
        Changing your password signs you out on every device, this one included.
      </p>
      <form onSubmit={submit} className="mt-4 max-w-sm space-y-4">
        <Field label="Current password" htmlFor="current-password">
          <Input
            id="current-password"
            type="password"
            autoComplete="current-password"
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
            required
          />
        </Field>
        <Field
          label="New password"
          htmlFor="new-password"
          hint="Use 12 to 256 characters. Avoid common passwords and your name or email."
        >
          <Input
            id="new-password"
            type="password"
            autoComplete="new-password"
            minLength={12}
            maxLength={256}
            value={next}
            onChange={(e) => setNext(e.target.value)}
            required
          />
        </Field>
        <Field label="New password again" htmlFor="new-password-again">
          <Input
            id="new-password-again"
            type="password"
            autoComplete="new-password"
            maxLength={256}
            value={again}
            onChange={(e) => setAgain(e.target.value)}
            required
          />
        </Field>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        <Button type="submit" disabled={busy}>
          {busy ? "Changing…" : "Change password"}
        </Button>
      </form>
    </Card>
  );
}

function PasskeysCard({ adminId }: { adminId: string }) {
  const stepUp = useStepUp();
  const { data, loading, error: loadError, reload } = useLoad(() => api.passkeys());
  const [label, setLabel] = useState("");
  const [challenge, setChallengeState] = useState<OperatorChallenge | null>(null);
  // The challenge on screen: an authenticator that answers after a cancel sends nothing.
  const live = useRef<OperatorChallenge | null>(null);
  const setChallenge = (next: OperatorChallenge | null) => {
    live.current = next;
    setChallengeState(next);
  };
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [promptError, setPromptError] = useState<string | null>(null);

  async function begin(e: FormEvent) {
    e.preventDefault();
    // Checked here as well as on the server, so a bad name never costs a created passkey.
    if (/[\p{Cc}\p{Zl}\p{Zp}]/u.test(label.trim())) {
      setError(PASSKEY_NAME_INVALID);
      return;
    }
    setBusy(true);
    setError(null);
    setPromptError(null);
    try {
      const next = await stepUp("own_passkey_add", adminId, "add another passkey", (receipt) =>
        api.passkeyAddOptions(receipt),
      );
      if (next) setChallenge(next);
    } catch (err) {
      setError(message(err, "Can't reach DossierMD. Try again."));
    } finally {
      setBusy(false);
    }
  }

  // Runs from the prompt's accept click: the authenticator starts inside the gesture.
  async function create() {
    if (!challenge || busy) return;
    setBusy(true);
    setPromptError(null);
    try {
      let credential: Record<string, unknown>;
      try {
        credential = await createOperatorPasskey(challenge);
      } catch (err) {
        if (live.current === challenge) setPromptError(message(err, PASSKEY_START_AGAIN));
        return; // nothing was sent, so the same challenge can be tried again
      }
      if (live.current !== challenge) return; // cancelled meanwhile
      setChallenge(null); // one answer per challenge, whatever the server says
      const added = await api.passkeyAddComplete(challenge, credential, label.trim());
      setLabel("");
      toast(`Added the passkey "${added.label}"`);
      reload();
    } catch (err) {
      // The server words a dead challenge as a refused sign-in. A lost answer may still have
      // stored the passkey: the list tells, not a second attempt.
      const dead =
        err instanceof ApiError &&
        ["operator_factor_invalid", "auth_context_superseded"].includes(err.code ?? "");
      setError(dead ? PASSKEY_START_AGAIN : message(err, PASSKEY_UNCONFIRMED));
      reload();
    } finally {
      setBusy(false);
    }
  }

  async function remove(passkey: Schemas["AdminPasskeyOut"]) {
    const question = `Remove the passkey "${passkey.label}"? You confirm with a different passkey, and you are signed out on every device.`;
    if (!window.confirm(question)) return;
    setError(null);
    try {
      const done = await stepUp(
        "own_passkey_remove",
        passkey.id,
        `remove the passkey "${passkey.label}"`,
        (receipt) => api.removePasskey(passkey.id, receipt).then(() => true),
      );
      if (done === undefined) return;
      toast(PASSKEY_REMOVED);
      clearTokens(); // the server ended this session too
    } catch (err) {
      setError(message(err, PASSKEY_UNCONFIRMED));
      reload();
    }
  }

  return (
    <Card>
      <h2 className="font-semibold">Passkeys</h2>
      <p className="mt-1 text-sm text-muted-foreground">
        You can sign in with any of these. Keep a second one on another device or security key, so
        losing one doesn't lock you out.
      </p>
      {loading && !data && <Spinner />}
      {loadError && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          Couldn't load your passkeys.
        </p>
      )}
      {data && (
        <ul className="mt-3 divide-y divide-border">
          {data.map((passkey) => (
            <li key={passkey.id} className="flex flex-wrap items-center gap-3 py-3">
              <KeyRound className="size-4 text-muted-foreground" aria-hidden />
              <div className="min-w-0 flex-1">
                <div className="break-words font-medium">{passkey.label}</div>
                <div className="text-sm text-muted-foreground">
                  Added {formatDateTime(passkey.created_at)} ·{" "}
                  {passkey.last_used_at
                    ? `last used ${formatDateTime(passkey.last_used_at)}`
                    : "not used yet"}
                </div>
              </div>
              {data.length > 1 && (
                <Button
                  variant="ghost"
                  className="px-2 text-destructive"
                  aria-label={`Remove ${passkey.label}`}
                  onClick={() => remove(passkey)}
                >
                  <Trash2 className="size-4" aria-hidden />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {data?.length === 1 && (
        <p className="text-sm text-muted-foreground">
          This is your only passkey, so it can't be removed. Add another one first.
        </p>
      )}
      <form onSubmit={begin} className="mt-4 max-w-sm space-y-4">
        <Field
          label="Name for the new passkey"
          htmlFor="passkey-label"
          hint="For example, the device or security key that holds it."
        >
          <Input
            id="passkey-label"
            maxLength={64}
            autoComplete="off"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            required
          />
        </Field>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        <Button type="submit" disabled={busy || !label.trim()}>
          Add a passkey
        </Button>
      </form>
      {challenge && (
        <OperatorFactorPrompt
          title="Create the new passkey"
          description="Use the device or security key you want to add. It must verify you with a PIN, fingerprint or face."
          actionLabel="Create passkey"
          busy={busy}
          error={promptError}
          onAccept={create}
          onCancel={() => setChallenge(null)}
        />
      )}
    </Card>
  );
}

export function AccountPage() {
  const { admin } = useAuth();
  if (!admin) return null;
  return (
    <>
      <PageHeader title="Your account" subtitle={admin.email} />
      <div className="space-y-4">
        <PasswordCard adminId={admin.id} />
        <PasskeysCard adminId={admin.id} />
      </div>
    </>
  );
}
