/**
 * The signed-in operator's own password, passkeys and phones. Every change is confirmed with a
 * fresh passkey step-up. A new password and a removed passkey or phone sign out every session,
 * this one included; the server decides all of it, and the operator CLI stays the way back in.
 */
import { KeyRound, Smartphone, Trash2 } from "lucide-react";
import QRCode from "qrcode";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { PageHeader } from "@/components/AdminShell";
import { CopyField } from "@/components/CopyField";
import { OperatorFactorPrompt } from "@/components/OperatorFactorPrompt";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import { Button, Card, Field, Input, Modal, Spinner } from "@/components/ui";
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
import { phonePairingValue } from "@/lib/phonePairing";
import type { Schemas } from "@/lib/schema";
import { useLoad } from "@/lib/useLoad";
import { useAuth } from "@/providers/AuthProvider";

export const PASSWORD_CHANGED = "Password changed. Sign in with your new password.";
export const PASSWORD_UNCONFIRMED =
  "We couldn't confirm the change. If you are signed out, try your new password first.";
export const PASSKEY_REMOVED = "Passkey removed. Sign in again.";
export const PHONE_REMOVED = "Phone removed. Sign in again.";
export const PASSKEY_NAME_INVALID = "Use a name without line breaks or control characters.";
export const PASSKEY_START_AGAIN = "The new passkey wasn't added. Start again.";
export const PASSKEY_UNCONFIRMED = "We couldn't confirm the change. Check the list of passkeys.";
export const PHONE_UNCONFIRMED = "We couldn't confirm the change. Check the list of phones.";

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

type Credential = Schemas["AdminPasskeyOut"];
type Credentials = ReturnType<typeof useLoad<Credential[]>>;
const KINDS = {
  passkey: { icon: KeyRound, plural: "passkeys", removed: PASSKEY_REMOVED, lost: PASSKEY_UNCONFIRMED },
  phone: { icon: Smartphone, plural: "phones", removed: PHONE_REMOVED, lost: PHONE_UNCONFIRMED },
};

function CredentialList({
  kind,
  credentials: { data, loading, error: loadError, reload },
  removable,
}: {
  kind: Credential["kind"];
  credentials: Credentials;
  removable: boolean;
}) {
  const stepUp = useStepUp();
  const [error, setError] = useState<string | null>(null);
  const { icon: Icon, plural, removed, lost } = KINDS[kind];

  async function remove(row: Credential) {
    const confirmWith = kind === "phone" ? "a passkey" : "a different passkey";
    const question = `Remove the ${kind} "${row.label}"? You confirm with ${confirmWith}, and you are signed out on every device.`;
    if (!window.confirm(question)) return;
    setError(null);
    try {
      const done = await stepUp(
        "own_passkey_remove",
        row.id,
        `remove the ${kind} "${row.label}"`,
        (receipt) => api.removePasskey(row.id, receipt).then(() => true),
      );
      if (done === undefined) return;
      toast(removed);
      clearTokens(); // the server ended this session too
    } catch (err) {
      setError(message(err, lost));
      reload();
    }
  }

  return (
    <>
      {loading && !data && <Spinner />}
      {loadError && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          Couldn't load your {plural}.
        </p>
      )}
      {data && (
        <ul className="mt-3 divide-y divide-border">
          {data
            .filter((row) => row.kind === kind)
            .map((row) => (
              <li key={row.id} className="flex flex-wrap items-center gap-3 py-3">
                <Icon className="size-4 text-muted-foreground" aria-hidden />
                <div className="min-w-0 flex-1">
                  <div className="break-words font-medium">{row.label}</div>
                  <div className="text-sm text-muted-foreground">
                    Added {formatDateTime(row.created_at)} ·{" "}
                    {row.last_used_at
                      ? `last used ${formatDateTime(row.last_used_at)}`
                      : "not used yet"}
                  </div>
                </div>
                {removable && (
                  <Button
                    variant="ghost"
                    className="px-2 text-destructive"
                    aria-label={`Remove ${row.label}`}
                    onClick={() => remove(row)}
                  >
                    <Trash2 className="size-4" aria-hidden />
                  </Button>
                )}
              </li>
            ))}
        </ul>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </>
  );
}

function PasskeysCard({ adminId, credentials }: { adminId: string; credentials: Credentials }) {
  const stepUp = useStepUp();
  const { reload } = credentials;
  const passkeys = credentials.data?.filter((row) => row.kind === "passkey");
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

  return (
    <Card>
      <h2 className="font-semibold">Passkeys</h2>
      <p className="mt-1 text-sm text-muted-foreground">
        You can sign in with any of these. Keep a second one on another device or security key, so
        losing one doesn't lock you out.
      </p>
      <CredentialList kind="passkey" credentials={credentials} removable={(passkeys?.length ?? 0) > 1} />
      {passkeys?.length === 1 && (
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

function PairPhoneDialog({
  email,
  pairing,
  onClose,
}: {
  email: string;
  pairing: Schemas["AdminPhoneCodeOut"];
  onClose: () => void;
}) {
  const [src, setSrc] = useState("");
  // The passkeys and the phone belong to this console's own address.
  const origin = window.location.origin;
  const value = phonePairingValue({ origin, email, code: pairing.code });
  useEffect(() => {
    let current = true;
    QRCode.toDataURL(value, { margin: 1, width: 240 })
      .then((next) => current && setSrc(next))
      .catch(() => undefined); // the code below can be typed instead
    return () => {
      current = false;
    };
  }, [value]);
  return (
    <Modal title="Pair a phone" onClose={onClose}>
      <p className="text-sm text-muted-foreground">
        Open the DossierMD Operator app on your phone and scan this code. The phone then asks for your
        password and your fingerprint. The code works once, until{" "}
        {formatDateTime(pairing.expires_at)}.
      </p>
      {src && (
        <img
          src={src}
          alt="Pairing code for the operator app"
          className="mx-auto my-4 size-60 rounded-lg bg-white p-2"
        />
      )}
      <p className="mb-2 text-sm">Can't scan it? Type these into the app:</p>
      <div className="space-y-2">
        <CopyField label="Console address" value={origin} />
        <CopyField label="Pairing code" value={pairing.code} />
      </div>
      <div className="mt-5 flex justify-end">
        <Button onClick={onClose}>Done</Button>
      </div>
    </Modal>
  );
}

function PhonesCard({
  adminId,
  email,
  credentials,
}: {
  adminId: string;
  email: string;
  credentials: Credentials;
}) {
  const stepUp = useStepUp();
  const [pairing, setPairing] = useState<Schemas["AdminPhoneCodeOut"] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function pair() {
    setBusy(true);
    setError(null);
    try {
      const code = await stepUp("own_phone_add", adminId, "pair a phone", (receipt) =>
        api.phoneCode(receipt),
      );
      if (code) setPairing(code);
    } catch (err) {
      setError(message(err, "Can't reach DossierMD. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <h2 className="font-semibold">Your phones</h2>
      <p className="mt-1 text-sm text-muted-foreground">
        A paired phone opens the DossierMD Operator app with your fingerprint. It asks for your
        password every 30 days and for risky actions. Remove a phone here if you lose it.
      </p>
      <CredentialList kind="phone" credentials={credentials} removable />
      {error && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {error}
        </p>
      )}
      <Button className="mt-4" onClick={pair} disabled={busy}>
        Pair a phone
      </Button>
      {pairing && (
        <PairPhoneDialog
          email={email}
          pairing={pairing}
          onClose={() => {
            setPairing(null);
            credentials.reload();
          }}
        />
      )}
    </Card>
  );
}

export function AccountPage() {
  const { admin } = useAuth();
  const credentials = useLoad(() => api.passkeys());
  if (!admin) return null;
  return (
    <>
      <PageHeader title="Your account" subtitle={admin.email} />
      <div className="space-y-4">
        <PasswordCard adminId={admin.id} />
        <PasskeysCard adminId={admin.id} credentials={credentials} />
        <PhonesCard adminId={admin.id} email={admin.email} credentials={credentials} />
      </div>
    </>
  );
}
