import { useCallback, useContext, useState } from "react";
import { startAuthentication } from "@simplewebauthn/browser";
import { AuthContext } from "@/providers/AuthProvider";
import { api, ApiError } from "./api";
import { passwordProofFields } from "./opaqueAccount";
import type { TakeOwnerProof } from "./ownerAdmission";
import { RECENT_AUTH_FAILED } from "./recentAuth";

/** The inline passkey proof a passkey-only account sends with its password (security audit
 *  2026-11-07): passkey add/remove, developer keys, new family, move-out, leave, recovery-phrase
 *  reissue, person delete and the reset-hold cancel. Spread it into the request body. */
export type ReauthPasskeyProof = { passkey_handle: string; passkey_assertion: Record<string, unknown> };

/** 400 `passkey_required`: this account's password needs its passkey too. */
export function isPasskeyRequired(err: unknown): boolean {
  return err instanceof ApiError && err.status === 400
    && (err.detail as { code?: unknown } | null | undefined)?.code === "passkey_required";
}

/** A refusal raised before the protected request was sent (the ceremony could not begin), so
 *  nothing happened: a definite outcome, never "we can't tell" (`outcomeUnknown` reads
 *  `nothingSent`). Its message is the copy to show. TWIN: Android/iOS `ReauthPasskeyRefusal`. */
export class ReauthPasskeyRefusal extends Error {
  readonly nothingSent = true;
  constructor(message: string) {
    super(message);
    this.name = "ReauthPasskeyRefusal";
  }
}

/** One `reauth` ceremony. The handle is single-use and lasts 5 minutes, so begin a new one per
 *  attempt. `familyId` is any family the caller belongs to; the proof itself is account-wide. */
export async function reauthPasskeyProof(familyId: string): Promise<ReauthPasskeyProof> {
  let begin: Awaited<ReturnType<typeof api.stepUpPasskeyBegin>>;
  try {
    begin = await api.stepUpPasskeyBegin({ purpose: "reauth", family_id: familyId });
  } catch {
    throw new ReauthPasskeyRefusal(RECENT_AUTH_FAILED);
  }
  const credential = await startAuthentication({ optionsJSON: begin.options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"] });
  return { passkey_handle: begin.handle, passkey_assertion: credential as unknown as Record<string, unknown> };
}

/** Whether a re-auth form must run the passkey ceremony before it sends. Known up front for an
 *  account with a passkey and no authenticator app (`/me.mfa_enrolled` with TOTP off), and
 *  learnt from the server's `passkey_required` otherwise (an older `/me`, a passkey added on
 *  another device). Twins: Android/iOS reauth passkey helpers. */
export function useReauthPasskey(twoFactorEnabled: boolean | undefined, familyId?: string) {
  const auth = useContext(AuthContext);
  const [learnt, setLearnt] = useState(false);
  const user = auth?.user;
  const needed = learnt || (!!user?.mfa_enrolled && !user.is_demo && twoFactorEnabled === false);
  const family = familyId ?? user?.units?.[0]?.id;
  const prove = usePasswordProof();
  const proof = async (): Promise<ReauthPasskeyProof | Record<string, never>> => {
    if (!needed) return {};
    if (!family) throw new ReauthPasskeyRefusal(RECENT_AUTH_FAILED);
    return reauthPasskeyProof(family);
  };
  return {
    needed,
    /** The passkey fields for the request body, or nothing when the password alone will do. */
    proof,
    /** Everything that confirms the person on a sensitive request: the passkey fields (when
     *  needed) and the password confirmation from {@link usePasswordProof}. Spread it LAST into
     *  the body: for an account whose password is never sent it replaces the body's password
     *  field with an empty one and adds the proof. The passkey ceremony runs first; the password
     *  proof is built last, since it is good for one request, and takes the mailed code's grant
     *  (`admission`) then, so a cancelled passkey prompt leaves it unspent. */
    reauth: async <K extends "password" | "current_password">(field: K, password: string, admission?: TakeOwnerProof) => {
      const passkey = await proof();
      return { ...await prove(field, password, admission), ...passkey };
    },
    /** Notes a `passkey_required` refusal so the next try runs the ceremony; true when it was one. */
    learn: (err: unknown) => {
      if (!isPasskeyRequired(err)) return false;
      setLearnt(true);
      return true;
    },
  };
}

/**
 * The ONE way a form confirms the current password. `prove("password", typed)` returns the body
 * fields to spread into the sensitive request: `opaque_ceremony_id` + `opaque_ke3`, and that
 * field EMPTY, because the password is never sent (`lib/opaqueAccount.ts`). Call it last, right
 * before the request: one proof is good for one request. A form that offers the mailed sign-in code
 * passes `owner.take` as `admission`; the grant never goes in the form's own body.
 */
export function usePasswordProof() {
  const email = useContext(AuthContext)?.user?.email;
  return useCallback(
    <K extends "password" | "current_password">(field: K, password: string, admission?: TakeOwnerProof) =>
      passwordProofFields(field, password, { email }, { admission }),
    [email],
  );
}

/** {@link usePasswordProof} for the two requests that refuse an empty password field beside a
 *  proof (step-up, cancelling a held reset): there the field is left out altogether. */
export function usePasswordProofOmitting() {
  const email = useContext(AuthContext)?.user?.email;
  return useCallback(
    (password: string, admission?: TakeOwnerProof) =>
      passwordProofFields("current_password", password, { email }, { omit: true, admission }),
    [email],
  );
}
