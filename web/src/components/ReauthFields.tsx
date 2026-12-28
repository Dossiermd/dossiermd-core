import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { OwnerCodeFields } from "@/components/OwnerCodeFields";
import { passkeyFactorMessage } from "@/components/PasskeyFactorStep";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { reauthFactorMessage } from "@/lib/authMessages";
import { useReauthOwner } from "@/lib/useOwnerAdmission";
import { PasswordProofRefusal } from "@/lib/opaqueAccount";
import { ReauthPasskeyRefusal, useReauthPasskey } from "@/lib/useReauthPasskey";

/** Shown under the password when the passkey will be asked for too. */
export const REAUTH_PASSKEY_NOTE = "You'll also confirm with your passkey.";

const CEREMONY_ERRORS = new Set(["NotAllowedError", "AbortError", "NotSupportedError", "SecurityError", "InvalidStateError"]);

/** What a refused re-auth says inline, or null for a refusal the caller words itself. */
export function reauthErrorMessage(error: unknown): string | null {
  if (error instanceof ReauthPasskeyRefusal || error instanceof PasswordProofRefusal) return error.message;
  if (error instanceof ApiError) {
    // Coded refusals first: `passkey_too_new` and friends mention the password in their text.
    const factor = reauthFactorMessage(error);
    if (factor) return factor;
    // Only a plain-string detail is matched by its words (TWIN: native reauthRefusalMessage).
    const plain = error.detail === undefined || typeof error.detail === "string";
    if (plain && [400, 403].includes(error.status) && /password/i.test(error.message)) return "That password didn't match.";
    return null;
  }
  // A browser passkey ceremony that ended without an assertion.
  const name = (error as { name?: unknown } | null)?.name;
  return typeof name === "string" && CEREMONY_ERRORS.has(name) ? passkeyFactorMessage(error) : null;
}

/** The password re-auth leave uses (`password`, `totp_code`, owner admission), reused by every
 *  route with the same fields: new family, move-out, person delete. On a passkey-only account
 *  `body()` runs the passkey ceremony first and adds the assertion. */
export function useReauthForm(familyId: string | undefined, scope: string, open: boolean) {
  const owner = useReauthOwner(scope);
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const twofa = useQuery({ queryKey: ["twofa-status"], queryFn: () => api.twofaStatus(), enabled: open });
  const factorRequired = !!twofa.data?.enabled;
  const passkey = useReauthPasskey(twofa.data?.enabled, familyId);
  return {
    owner, password, setPassword, totpCode, setTotpCode, factorRequired, passkeyNeeded: passkey.needed,
    /** Everything the fields hold; nothing missing that the server would refuse outright. */
    complete: !!password && (!factorRequired || !!totpCode) && !owner.busy,
    /** The re-auth body fields. The owner admission is spent on the password proof, once the passkey (if any) is in. */
    body: async () => {
      // The password itself, or (an account whose password is never sent) its proof.
      const confirmed = await passkey.reauth("password", password, owner.take);
      return { totp_code: totpCode || undefined, ...confirmed };
    },
    /** Inline copy for a refusal (and learns `passkey_required` for the next try). */
    message: (error: unknown) => { passkey.learn(error); return reauthErrorMessage(error); },
    reset: () => { owner.clear(); setPassword(""); setTotpCode(""); },
  };
}

/** The fields for {@link useReauthForm}: owner admission, "Your password", "Authentication code"
 *  when an authenticator app is on, and a line when the passkey will be asked for. */
export function ReauthFields({ id, form, disabled, hint }: {
  id: string;
  form: ReturnType<typeof useReauthForm>;
  disabled: boolean;
  hint?: string;
}) {
  return <>
    {hint && <p className="text-sm text-muted-foreground">{hint}</p>}
    <OwnerCodeFields owner={form.owner} disabled={disabled} />
    <Field label="Your password" htmlFor={`${id}-password`}>
      <Input id={`${id}-password`} type="password" autoComplete="current-password" required value={form.password} onChange={(e) => form.setPassword(e.target.value)} disabled={disabled} />
    </Field>
    {form.factorRequired && <Field label="Authentication code" htmlFor={`${id}-totp`}>
      <Input id={`${id}-totp`} inputMode="numeric" autoComplete="one-time-code" required value={form.totpCode} onChange={(e) => form.setTotpCode(e.target.value)} disabled={disabled} />
    </Field>}
    {form.passkeyNeeded && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
  </>;
}

/** The enrolled second factor alone, for a change whose password is proved by an OPAQUE exchange
 *  in this browser (strict mode, the Secret Key): that exchange proves the password, never the
 *  factor. An authenticator account sends its code, a passkey-only account a passkey assertion.
 *  TWIN: Android `ui/ReauthPasskey.kt` `SecondFactor` ↔ iOS `UI/ReauthPasskey.swift` `SecondFactor`. */
export function useSecondFactor(familyId: string | undefined, open: boolean) {
  const [totpCode, setTotpCode] = useState("");
  const twofa = useQuery({ queryKey: ["twofa-status"], queryFn: () => api.twofaStatus(), enabled: open });
  const factorRequired = !!twofa.data?.enabled;
  const passkey = useReauthPasskey(twofa.data?.enabled, familyId);
  return {
    totpCode, setTotpCode, factorRequired, passkeyNeeded: passkey.needed,
    complete: !factorRequired || !!totpCode.trim(),
    /** The factor fields for the request that carries the OPAQUE proof; runs the passkey
     *  ceremony when one is needed. One call per request: a passkey proof is single-use. */
    fields: async (): Promise<{ totp_code?: string; passkey_handle?: string; passkey_assertion?: Record<string, unknown> }> =>
      ({ ...(totpCode.trim() ? { totp_code: totpCode.trim() } : {}), ...await passkey.proof() }),
    /** Inline copy for a refusal (and learns `passkey_required` for the next try). */
    message: (error: unknown) => { passkey.learn(error); return reauthErrorMessage(error); },
    reset: () => setTotpCode(""),
  };
}

/** The fields for {@link useSecondFactor}: "Authentication code" when an authenticator app is on,
 *  and a line when the passkey will be asked for. */
export function SecondFactorFields({ id, factor, disabled }: {
  id: string;
  factor: ReturnType<typeof useSecondFactor>;
  disabled: boolean;
}) {
  return <>
    {factor.factorRequired && <Field label="Authentication code" htmlFor={`${id}-totp`}>
      <Input id={`${id}-totp`} inputMode="numeric" autoComplete="one-time-code" required value={factor.totpCode} onChange={(e) => factor.setTotpCode(e.target.value)} disabled={disabled} />
    </Field>}
    {factor.passkeyNeeded && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
  </>;
}
