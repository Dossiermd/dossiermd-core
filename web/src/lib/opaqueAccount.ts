/**
 * Account flows for logins whose password never reaches the server (web/CLAUDE.md →
 * "Password-never-sent sign-in and key custody"): the proof of the current password that rides a
 * sensitive request, password and email change, invitation acceptance for a new login, password reset and
 * sharing a family key with a member who is waiting for it.
 *
 * Rules every function here keeps:
 * - The password is an input to an exchange run in this browser. No request built here carries
 *   it, in a body, a header or a URL (`tests`: `src/lib/opaqueAccount.test.ts`).
 * - Which kind of account this is is learnt BEFORE any credential is sent: from the public
 *   `GET /auth/vault-epoch` (`serverRequiresOpaque`) for a signed-out flow, from the login's own
 *   `GET /auth/vault-keys` (`accountCredentialKind`) for a signed-in one. Never by posting a
 *   password and reading the refusal. An answer that cannot be read sends nothing.
 *
 * Twins: Android `security/VaultCustody.kt` ↔ iOS `Security/VaultCustody.swift` (their account
 * ceremonies); the wire contract is `app/api/opaque_auth.py`.
 */
import { api, ApiError, currentPasswordKey, sessionIdentity, verifyServerKeys } from "./api";
import { PASSWORD_LENGTH_MESSAGE } from "./authMessages";
import type { CapabilityHandle } from "@/bootstrap/capability";
import type { Schemas } from "./schema";
import {
  b64uDecode,
  b64uEncode,
  claimPossessionProof,
  constantTimeEqual,
  ed25519PublicKeyFromSeed,
  opaqueClientFinishLogin,
  opaqueClientStartLogin,
  oprfBlind,
  RECOVERY_WRAP_V4_BLOB_LEN,
  RECOVERY_WRAP_V4_VERSION,
  resetPossessionProof,
  unwrapVaultFromRecoveryKey,
  xwingKeygenDerand,
  zeroizeBytes,
} from "./tnoCrypto";
import {
  buildOpaqueCredential,
  holdsPasswordNeverSentEvidence,
  holdForVaultOpening,
  markOpaqueSession,
  notePendingFamilyKeys,
  openFamilyKeyWrap,
  openUserKeys,
  sealFamilyKeyToMember,
  unlockFromVaultKeys,
  type BuiltOpaqueCredential,
} from "./vaultCustody";

/** The server's own words for a wrong current password; forms already map them. */
const WRONG_PASSWORD = "current password is incorrect";
export const ACCOUNT_KIND_UNREADABLE =
  "We couldn't check how this account signs in, so nothing was sent. Try again.";
export const SECRET_KEY_REQUIRED = "This account also needs its Secret Key to confirm your password.";
export const PASSWORD_CHANGE_NOT_PREPARED =
  "We couldn't prepare the change on this device, so your password hasn't changed. Try again.";

/** A refusal raised before the protected request was sent: a definite outcome, never "we can't
 *  tell" (`outcomeUnknown` reads `nothingSent`). Its message is the copy to show. */
export class PasswordProofRefusal extends Error {
  readonly nothingSent = true;
  constructor(message: string) {
    super(message);
    this.name = "PasswordProofRefusal";
  }
}

function errorCode(err: unknown): string | undefined {
  const code = err instanceof ApiError ? (err.detail as { code?: unknown } | null | undefined)?.code : undefined;
  return typeof code === "string" ? code : undefined;
}

/** The length rule the server applies to a password it can see; an account whose password is
 *  never sent has it checked here instead. Null when the password passes. */
export function newPasswordLengthError(password: string): string | null {
  return password.length < 12 || password.length > 256 ? PASSWORD_LENGTH_MESSAGE : null;
}

// --- which kind of account -----------------------------------------------------------------

export interface AccountCredentialKind {
  /** The login holds password-wrapped keys: its password is proven, never sent. */
  opaque: boolean;
  /** Its password is combined with a Secret Key. */
  hasSecretKey: boolean;
}

// Memory only, per session owner: a new session reads it again.
const kinds = new Map<number, Promise<AccountCredentialKind>>();
if (typeof window !== "undefined") {
  const forget = () => kinds.clear();
  // The session-boundary events (`api.ts` LOCAL_PHI_CLEARED_EVENT / SESSION_ENDED_EVENT,
  // `browserSession.ts` BROWSER_BOUNDARY_EVENT), by name as `vaultCustody.ts` listens for them.
  for (const name of ["dm-local-phi-cleared", "dm-session-ended", "dm-browser-boundary"]) {
    window.addEventListener(name, forget);
  }
}

/**
 * How the signed-in login proves its password, from its own `GET /auth/vault-keys`. A server
 * without that endpoint (404/405) has only password-hash accounts. Any other failure throws a
 * `PasswordProofRefusal`: the caller sends nothing.
 *
 * The answer "this is a password-hash account" is believed only when this browser holds no
 * evidence to the contrary (`holdsPasswordNeverSentEvidence`: the session was opened by the
 * password-never-sent login, a server-key pin is stored, or the host has a bundled pin entry).
 * With any of those, that answer is a refusal too: a server cannot talk the browser into
 * posting the password by denying that the account has keys.
 */
export function accountCredentialKind(): Promise<AccountCredentialKind> {
  const owner = sessionIdentity();
  const known = kinds.get(owner);
  if (known) return known;
  const read = (async (): Promise<AccountCredentialKind> => {
    let passwordHash: boolean;
    try {
      const vk = await api.vaultKeys();
      notePendingFamilyKeys(vk);
      if (vk.wrapped_user_keys) return { opaque: true, hasSecretKey: !!vk.has_secret_key };
      passwordHash = true;
    } catch (err) {
      passwordHash = err instanceof ApiError && err.isApiResponse && (err.status === 404 || err.status === 405);
    }
    // Read AFTER the answer, so a mark or a pin that landed meanwhile still counts.
    if (!passwordHash || holdsPasswordNeverSentEvidence()) throw new PasswordProofRefusal(ACCOUNT_KIND_UNREADABLE);
    return { opaque: false, hasSecretKey: false };
  })();
  kinds.set(owner, read);
  // A failed read is not remembered: the next attempt asks again.
  read.catch(() => { if (kinds.get(owner) === read) kinds.delete(owner); });
  return read;
}

/** Test seam and credential-change hook: the next read asks the server again. */
export function forgetAccountCredentialKind(): void {
  kinds.clear();
}

// --- the Secret Key, when the account has one -----------------------------------------------

type SecretKeyPrompt = () => Promise<string | null>;
let secretKeyPrompt: SecretKeyPrompt | null = null;
/** The ONE place a Secret Key is asked for mid-form (`components/SecretKeyPrompt.tsx`). */
export function setSecretKeyPrompt(prompt: SecretKeyPrompt | null): void {
  secretKeyPrompt = prompt;
}

async function secretKeyFor(kind: AccountCredentialKind, supplied?: string | null): Promise<string | null> {
  if (!kind.hasSecretKey) return null;
  const typed = supplied?.trim() || (secretKeyPrompt ? (await secretKeyPrompt())?.trim() : null);
  if (!typed) throw new PasswordProofRefusal(SECRET_KEY_REQUIRED);
  return typed;
}

// --- re-authentication: one proof for one sensitive request ---------------------------------

export type OpaqueReauthProof = { opaque_ceremony_id: string; opaque_ke3: string };

/**
 * Prove the current password for ONE sensitive request without sending it:
 * `POST /auth/opaque/reauth/start {ke1}` → `{ceremony_id, ke2}`, and the request then carries
 * the returned pair with its password field omitted. A wrong password is detected here, from
 * the server's answer, and reads exactly as the server's own refusal.
 */
export async function opaqueReauthProof(params: {
  email: string;
  password: string;
  secretKey?: string | null;
}): Promise<OpaqueReauthProof> {
  const state = await opaqueClientStartLogin({
    password: params.password,
    userIdentity: params.email.trim().toLowerCase(),
    secretKey: params.secretKey,
  });
  const started = await api.opaqueReauthStart({ ke1: b64uEncode(state.ke1) });
  let ke3: Uint8Array;
  try {
    const out = await opaqueClientFinishLogin(state, b64uDecode(started.ke2));
    out.muk.fill(0);
    out.sessionKey.fill(0);
    out.exportKey.fill(0);
    ke3 = out.ke3;
  } catch {
    throw new ApiError(400, WRONG_PASSWORD, WRONG_PASSWORD, true);
  }
  return { opaque_ceremony_id: started.ceremony_id, opaque_ke3: b64uEncode(ke3) };
}

/**
 * The body fields that confirm the current password on a sensitive request: the password under
 * `field` for a password-hash account (as before), or the proof pair for an account whose
 * password is never sent. For that account the password field itself is sent EMPTY (the request
 * schemas that require the field accept `""` beside a proof), or left out with `omit` for the
 * two requests that refuse an empty one (step-up, cancelling a held reset). Call it last, right
 * before the request: each proof is one ceremony, good for one request and five minutes. Every
 * re-auth form goes through this.
 */
export async function passwordProofFields<K extends "password" | "current_password">(
  field: K,
  password: string,
  account: { email?: string | null } | null | undefined,
  opts: { omit: true; secretKey?: string | null },
): Promise<Partial<Record<K, string>> & Partial<OpaqueReauthProof>>;
export async function passwordProofFields<K extends "password" | "current_password">(
  field: K,
  password: string,
  account: { email?: string | null } | null | undefined,
  opts?: { omit?: false; secretKey?: string | null },
): Promise<Record<K, string> & Partial<OpaqueReauthProof>>;
export async function passwordProofFields<K extends "password" | "current_password">(
  field: K,
  password: string,
  account: { email?: string | null } | null | undefined,
  opts: { omit?: boolean; secretKey?: string | null } = {},
): Promise<Partial<Record<K, string>> & Partial<OpaqueReauthProof>> {
  const kind = await accountCredentialKind();
  if (!kind.opaque) return { [field]: password } as Record<K, string>;
  if (!account?.email) throw new PasswordProofRefusal(ACCOUNT_KIND_UNREADABLE);
  const sk = await secretKeyFor(kind, opts.secretKey);
  const proof = await opaqueReauthProof({ email: account.email, password, secretKey: sk });
  return (opts.omit ? proof : { [field]: "", ...proof }) as Partial<Record<K, string>> & OpaqueReauthProof;
}

// --- password change -------------------------------------------------------------------------

/**
 * Change the password of a login whose password is never sent. The key pair stays; the private
 * keys and the journal key are wrapped again under the new password-derived key. Every other
 * session ends; this one keeps the session the answer carries, and the vault stays unlocked.
 * A credential that changed underneath (`409 stale_credential_version`) restarts once.
 */
export async function changeOpaquePassword(params: {
  email: string;
  currentPassword: string;
  newPassword: string;
  secretKey?: string | null;
  /** The enrolled second factor's fields (`totp_code`, or a passkey proof), built right before
   *  the finish: the exchange proves the password only. Called once per attempt. */
  secondFactor?: () => Promise<Partial<Pick<Schemas["OpaqueChangePasswordFinishIn"], "totp_code" | "passkey_handle" | "passkey_assertion">>>;
}): Promise<void> {
  const kind = await accountCredentialKind();
  const secretKey = await secretKeyFor(kind, params.secretKey);
  const identity = params.email.trim().toLowerCase();
  const attempt = async (): Promise<void> => {
    const vaultKeys = await api.vaultKeys();
    const state = await opaqueClientStartLogin({ password: params.currentPassword, userIdentity: identity, secretKey });
    const { blindScalar, blindedElement } = await oprfBlind(params.newPassword, { secretKey });
    const started = await api.opaqueChangePasswordStart({
      ke1: b64uEncode(state.ke1),
      blinded_element: b64uEncode(blindedElement),
    });
    let ke3: Uint8Array;
    let oldMuk: Uint8Array;
    try {
      const out = await opaqueClientFinishLogin(state, b64uDecode(started.ke2));
      out.sessionKey.fill(0);
      out.exportKey.fill(0);
      ke3 = out.ke3;
      oldMuk = out.muk;
    } catch {
      throw new ApiError(400, WRONG_PASSWORD, WRONG_PASSWORD, true);
    }
    let credential: BuiltOpaqueCredential | null = null;
    let sent = false;
    try {
      const keep = await openUserKeys(vaultKeys, oldMuk);
      try {
        credential = await buildOpaqueCredential({
          password: params.newPassword,
          secretKey,
          email: identity,
          userId: vaultKeys.user_id,
          blindScalar,
          evaluatedElementB64: started.evaluated_element,
          serverPublicKeyB64: started.server_public_key,
          keep,
        });
      } finally {
        keep.xwingSeed.fill(0);
        keep.ed25519Seed.fill(0);
        keep.vkJournal.fill(0);
      }
      const factor = params.secondFactor ? await params.secondFactor() : {};
      sent = true;
      await api.opaqueChangePasswordFinish({
        ceremony_id: started.ceremony_id,
        ke3: b64uEncode(ke3),
        cred_version: started.cred_version,
        opaque_record: credential.body.opaque_record,
        wrapped_user_keys: credential.body.wrapped_user_keys,
        wrapped_vk_journal: credential.body.wrapped_vk_journal,
        ...factor,
      });
      forgetAccountCredentialKind();
      // The password changed; the keys did not. Open them again with the new wraps so this
      // session's vault is unlocked whatever the session publication cleared. A failure here
      // leaves a changed password and a vault the unlock prompt can open: never an error.
      try {
        await unlockFromVaultKeys(
          {
            ...vaultKeys,
            wrapped_user_keys: credential.body.wrapped_user_keys,
            wrapped_vk_journal: credential.body.wrapped_vk_journal ?? vaultKeys.wrapped_vk_journal,
          },
          new Uint8Array(credential.muk),
        );
        markOpaqueSession(vaultKeys.user_id);
      } catch {
        /* the unlock prompt covers it */
      }
    } catch (err) {
      // Nothing was sent yet: a definite "not changed", never "we can't tell".
      if (!sent) throw new PasswordProofRefusal(PASSWORD_CHANGE_NOT_PREPARED);
      throw err;
    } finally {
      oldMuk.fill(0);
      ke3.fill(0);
      credential?.wipe();
    }
  };
  try {
    await attempt();
  } catch (err) {
    if (!(err instanceof ApiError && err.status === 409 && errorCode(err) === "stale_credential_version")) throw err;
    await attempt();
  }
}

// --- email change ----------------------------------------------------------------------------

export const EMAIL_CHANGE_NOT_PREPARED =
  "We couldn't prepare the change on this device, so your email hasn't changed. Try again.";

export type OpaqueEmailChangeFields = OpaqueReauthProof & {
  current_password: "";
  opaque_rebind: NonNullable<Schemas["ChangeEmailRequest"]["opaque_rebind"]>;
};

/**
 * The change-email fields of a login whose password is never sent. The login record proves the
 * address with the password, so it is rebuilt here under the NEW address: one
 * `POST /auth/opaque/reauth/start` proves the current password and returns the next-version
 * OPRF evaluation; the key pair stays, its private keys wrapped again under the new record's key.
 * Call it last, right before the request (the proof is good for one request).
 */
export async function opaqueEmailChangeFields(params: {
  email: string;
  newEmail: string;
  password: string;
  secretKey?: string | null;
}): Promise<OpaqueEmailChangeFields> {
  const kind = await accountCredentialKind();
  const secretKey = await secretKeyFor(kind, params.secretKey);
  const vaultKeys = await api.vaultKeys();
  const state = await opaqueClientStartLogin({
    password: params.password,
    userIdentity: params.email.trim().toLowerCase(),
    secretKey,
  });
  const { blindScalar, blindedElement } = await oprfBlind(params.password, { secretKey });
  const started = await api.opaqueReauthStart({ ke1: b64uEncode(state.ke1), blinded_element: b64uEncode(blindedElement) });
  let ke3: Uint8Array;
  let muk: Uint8Array;
  try {
    const out = await opaqueClientFinishLogin(state, b64uDecode(started.ke2));
    out.sessionKey.fill(0);
    out.exportKey.fill(0);
    ke3 = out.ke3;
    muk = out.muk;
  } catch {
    throw new ApiError(400, WRONG_PASSWORD, WRONG_PASSWORD, true);
  }
  let credential: BuiltOpaqueCredential | null = null;
  try {
    if (started.cred_version == null || !started.evaluated_element || !started.server_public_key) {
      throw new Error("no evaluation");
    }
    const keep = await openUserKeys(vaultKeys, muk);
    try {
      credential = await buildOpaqueCredential({
        password: params.password,
        secretKey,
        email: params.newEmail,
        userId: vaultKeys.user_id,
        blindScalar,
        evaluatedElementB64: started.evaluated_element,
        serverPublicKeyB64: started.server_public_key,
        keep,
      });
    } finally {
      keep.xwingSeed.fill(0);
      keep.ed25519Seed.fill(0);
      keep.vkJournal.fill(0);
    }
    return {
      current_password: "",
      opaque_ceremony_id: started.ceremony_id,
      opaque_ke3: b64uEncode(ke3),
      opaque_rebind: {
        cred_version: started.cred_version,
        opaque_record: credential.body.opaque_record,
        wrapped_user_keys: credential.body.wrapped_user_keys,
        wrapped_vk_journal: credential.body.wrapped_vk_journal,
      },
    };
  } catch {
    throw new PasswordProofRefusal(EMAIL_CHANGE_NOT_PREPARED);
  } finally {
    muk.fill(0);
    ke3.fill(0);
    credential?.wipe();
  }
}

// --- invitation acceptance for a new login ----------------------------------------------------

type InviteVerified = Schemas["BrowserInvitationVerifiedOut"];

export interface OpaqueInviteCeremony {
  challengeId: string;
  /** Complete with the mailed code. A wrong code may be tried again with the same ceremony. */
  finish(code: string): Promise<InviteVerified>;
  /** Wipe the ceremony's keys: the code step was left, or another ceremony replaced it. */
  discard(): void;
}

function ceremonySecret(): string {
  return b64uEncode(crypto.getRandomValues(new Uint8Array(32)));
}

/**
 * Start accepting an invitation as a NEW login: `POST /auth/opaque/invitations/start` with the
 * blinded password and a ceremony secret this page keeps, then build the login's keys here. The
 * returned ceremony holds the finished credential in memory only (no password), so the mailed
 * code must be entered in the tab that started it. The reply is the same for an unavailable
 * invitation; nothing tells them apart until the finish.
 */
export async function startOpaqueInvitation(params: {
  withHandle: <T>(work: (handle: CapabilityHandle) => Promise<T>) => Promise<T>;
  kind: "join" | "graduation";
  email: string;
  password: string;
  displayName?: string;
  country: Schemas["OpaqueInviteStartIn"]["country"];
  acceptance: Schemas["OpaqueInviteStartIn"]["acceptance"];
  /** The handover key from a graduation link's fragment, when the link carried one. */
  graduationKey?: string | null;
}): Promise<OpaqueInviteCeremony> {
  // An unauthenticated server gets no ceremony and, later, no sealed grant.
  await verifyServerKeys();
  const secret = ceremonySecret();
  const { blindScalar, blindedElement } = await oprfBlind(params.password);
  const started = await params.withHandle((handle) => api.opaqueInvitationStart(handle, {
    kind: params.kind,
    blinded_element: b64uEncode(blindedElement),
    ceremony_secret: secret,
    ...(params.displayName ? { display_name: params.displayName } : {}),
    country: params.country,
    acceptance: params.acceptance,
  }));
  const credential = await buildOpaqueCredential({
    password: params.password,
    email: params.email,
    userId: started.user_id,
    blindScalar,
    evaluatedElementB64: started.evaluated_element,
    serverPublicKeyB64: started.server_public_key,
  });
  let spent = false;
  const discard = () => { if (!spent) { spent = true; credential.wipe(); } };
  return {
    challengeId: started.challenge_id,
    discard,
    finish: async (code: string) => {
      if (spent) throw new ApiError(400, "Start again to get a new code.", { code: "ceremony_mismatch" }, true);
      const release = holdForVaultOpening();
      try {
        const res = await params.withHandle((handle) => api.opaqueInvitationFinish(handle, {
          challenge_id: started.challenge_id,
          code,
          ceremony_secret: secret,
          ...credential.body,
        }, params.graduationKey));
        // The login exists and this browser holds its session. Open what its keys can open; a
        // joined family stays in "waiting for a family owner to share access" until one does.
        try {
          markOpaqueSession(started.user_id);
          await unlockFromVaultKeys(await api.vaultKeys(), new Uint8Array(credential.muk));
        } catch {
          /* the account is created either way; the unlock prompt covers a vault left locked */
        } finally {
          discard();
        }
        return res;
      } finally {
        release();
      }
    },
  };
}

// --- password reset ---------------------------------------------------------------------------

/** The mailed link's token, a released 72-hour recovery's grant, or the recovery phrase of a
 *  family this login owns (no inbox needed: the server checks the phrase once and applies the
 *  reset at once; it is never stored). */
export type ResetAuthority = { reset_token: string } | { recovery_grant: string } | { recovery_phrase: string };
export type ResetFamily = Schemas["ResetFamilyOut"];

export const RECOVERY_PHRASE_MISMATCH = "That recovery phrase doesn't match this family.";
export const RECOVERY_PHRASE_UNSUPPORTED =
  "This family's recovery phrase can't be used in this browser. Use the 72-hour recovery, or ask another owner to share access after you reset.";

export interface OpaqueResetCeremony {
  families: ResetFamily[];
  /** Finish with the family key bundles recovered so far (family id → raw bundle, 64 or 128
   *  bytes). A family left out stays "waiting for a family owner to share access", unless this
   *  login is its only key holder, which the server refuses (`recovery_key_required`). */
  finish(bundles: Map<string, Uint8Array>): Promise<Schemas["OpaqueResetOut"]>;
  discard(): void;
}

/**
 * Recover one family's key bundle from the 24-word recovery phrase: unwrap `recovery_wrapped`
 * here and check the result against the family's published vault public key before anything is
 * sent. Returns the raw 128-byte bundle; the caller zeroizes it.
 */
export async function recoverFamilyBundleFromPhrase(family: ResetFamily, phrase: string): Promise<Uint8Array> {
  if (!family.recovery_wrapped) throw new Error(RECOVERY_PHRASE_UNSUPPORTED);
  let wrapped: Uint8Array;
  try {
    wrapped = b64uDecode(family.recovery_wrapped);
  } catch {
    throw new Error(RECOVERY_PHRASE_UNSUPPORTED);
  }
  if (wrapped.length !== RECOVERY_WRAP_V4_BLOB_LEN || wrapped[0] !== RECOVERY_WRAP_V4_VERSION) {
    throw new Error(RECOVERY_PHRASE_UNSUPPORTED);
  }
  let bundle: Uint8Array;
  try {
    bundle = await unwrapVaultFromRecoveryKey({ recoveryKey: phrase, familyId: family.family_id, wrapped });
  } catch {
    throw new Error(RECOVERY_PHRASE_MISMATCH);
  }
  if (!bundleMatchesVault(bundle, family)) {
    bundle.fill(0);
    throw new Error(RECOVERY_PHRASE_MISMATCH);
  }
  return bundle;
}

/**
 * "Check your recovery phrase". A zero-standing-key family's phrase is checked HERE, against the
 * family's recovery wrap, and never sent; only a legacy family (no wrap served) asks the server,
 * which already holds that family's key. Twins: Android `security/RecoveryCheck.kt` ↔ iOS
 * `Security/RecoveryCheck.swift`.
 */
export async function checkRecoveryPhrase(
  familyId: string,
  phrase: string,
): Promise<{ valid: boolean; well_formed: boolean }> {
  const { recovery_wrapped, pub_vault } = await api.recoveryPhraseWrap(familyId);
  if (recovery_wrapped == null) return api.verifyRecoveryPhrase(familyId, phrase);
  const wrapped = b64uDecode(recovery_wrapped);
  if (wrapped.length !== RECOVERY_WRAP_V4_BLOB_LEN || wrapped[0] !== RECOVERY_WRAP_V4_VERSION) {
    throw new Error(RECOVERY_PHRASE_UNSUPPORTED);
  }
  let bundle: Uint8Array;
  try {
    bundle = await unwrapVaultFromRecoveryKey({ recoveryKey: phrase, familyId, wrapped });
  } catch {
    return { valid: false, well_formed: true };
  }
  // A phrase that opens a stale wrap would not restore this family's keys: not "correct".
  const valid = vaultSeedMatches(bundle, pub_vault ?? null);
  bundle.fill(0);
  return { valid, well_formed: true };
}

/** Whether a recovered bundle's vault seed is the one behind the family's published vault key. */
export function bundleMatchesVault(bundle: Uint8Array, family: ResetFamily): boolean {
  return vaultSeedMatches(bundle, family.pub_vault ?? null);
}

function vaultSeedMatches(bundle: Uint8Array, pubVault: string | null): boolean {
  if (!pubVault || (bundle.length !== 64 && bundle.length !== 128)) return false;
  const seed = bundle.slice(32, 64);
  try {
    const kp = xwingKeygenDerand(seed);
    const ok = constantTimeEqual(kp.publicKey, b64uDecode(pubVault));
    zeroizeBytes(kp.seed);
    zeroizeBytes(kp.dkM);
    zeroizeBytes(kp.skX);
    return ok;
  } catch {
    return false;
  } finally {
    seed.fill(0);
  }
}

/**
 * Start a password reset for a login whose password is never sent: blind the NEW password, ask
 * `POST /auth/opaque/reset/start`, and build a whole new credential here (the old
 * password-derived key is lost with the old password, so the key pair is new). The authority is
 * the mailed reset link's token, a released 72-hour recovery's grant or the recovery phrase; it is
 * checked, not spent, until `finish`. The ceremony lasts 15 minutes and lives in this page's memory only.
 */
export async function startOpaqueReset(params: {
  email: string;
  authority: ResetAuthority;
  newPassword: string;
}): Promise<OpaqueResetCeremony> {
  await verifyServerKeys();
  const email = params.email.trim().toLowerCase();
  const { blindScalar, blindedElement } = await oprfBlind(params.newPassword);
  const started = await api.opaqueResetStart({
    email,
    blinded_element: b64uEncode(blindedElement),
    ...params.authority,
  });
  const credential = await buildOpaqueCredential({
    password: params.newPassword,
    email,
    userId: started.user_id,
    blindScalar,
    evaluatedElementB64: started.evaluated_element,
    serverPublicKeyB64: started.server_public_key,
  });
  let spent = false;
  const discard = () => { if (!spent) { spent = true; credential.wipe(); } };
  return {
    families: started.families,
    discard,
    finish: async (bundles) => {
      if (spent) throw new ApiError(400, "This reset has ended. Start again.", { code: "reset_unavailable" }, true);
      const family_keys: Schemas["OpaqueResetFinishIn"]["family_keys"] = [];
      for (const family of started.families) {
        const bundle = bundles.get(family.family_id);
        if (!bundle) continue;
        if (!family.possession_challenge || !bundleMatchesVault(bundle, family)) {
          throw new Error(RECOVERY_PHRASE_MISMATCH);
        }
        const { wrappedVk, signature } = await sealFamilyKeyToMember({
          recipientPubKem: credential.pubUserKem,
          bundle,
          familyId: family.family_id,
          userId: started.user_id,
          keyEpoch: family.key_epoch,
          signerEd25519Seed: credential.ed25519Seed,
        });
        const seed = bundle.slice(32, 64);
        try {
          const proof = await resetPossessionProof({
            possessionChallenge: b64uDecode(family.possession_challenge),
            privVaultSeed: seed,
            familyId: family.family_id,
            userId: started.user_id,
            keyEpoch: family.key_epoch,
            pubUserKem: credential.pubUserKem,
            wrappedVk,
          });
          family_keys.push({
            family_id: family.family_id,
            key_epoch: family.key_epoch,
            wrapped_vk: b64uEncode(wrappedVk),
            signature: b64uEncode(signature),
            possession_proof: b64uEncode(proof),
          });
        } finally {
          seed.fill(0);
        }
      }
      const out = await api.opaqueResetFinish({
        ceremony_id: started.ceremony_id,
        email,
        cred_version: started.cred_version,
        ...credential.body,
        family_keys,
        // A phrase is sent once, at the start: the ceremony stands for it here.
        ...("recovery_phrase" in params.authority ? {} : params.authority),
      });
      discard();
      return out;
    },
  };
}

// --- sharing a family key with a member who is waiting for it ---------------------------------

export const FAMILY_KEY_NOT_HELD = "Unlock this family's records on this device before you share access.";
export const MEMBER_KEY_UNAVAILABLE = "This person hasn't finished setting up their sign-in yet.";
export const MEMBER_ALREADY_HAS_KEY = "This person already has access to this family's records.";

/**
 * Share a family's key with one member: wrap the bundle this login holds to the member's public
 * key and sign the wrap with this login's signing key (`POST /units/{id}/member-keys`). The
 * member's public key comes from the server, so the caller shows whom it is for and asks for an
 * explicit click first; nothing here runs on its own. The sharer's password opens their own
 * keys in this browser through the re-auth exchange (`currentPasswordKey`: start, then a finish
 * that clears the attempt the start charged); it is not sent, and no sign-in is started.
 * `settled: false` means the key was shared but that finish could not be delivered.
 */
export async function shareFamilyKeyWithMember(params: {
  familyId: string;
  memberUserId: string;
  email: string;
  password: string;
  secretKey?: string | null;
}): Promise<{ settled: boolean }> {
  const kind = await accountCredentialKind();
  if (!kind.opaque) throw new PasswordProofRefusal(FAMILY_KEY_NOT_HELD);
  const secretKey = await secretKeyFor(kind, params.secretKey);
  const identity = params.email.trim().toLowerCase();
  const [vaultKeys, roster] = await Promise.all([api.vaultKeys(), api.memberPublicKeys(params.familyId)]);
  const own = (vaultKeys.family_keys ?? []).find((k) => k.family_id === params.familyId);
  if (!own) throw new PasswordProofRefusal(FAMILY_KEY_NOT_HELD);
  const member = roster.find((m) => m.user_id === params.memberUserId);
  if (!member?.pub_user_kem) throw new PasswordProofRefusal(MEMBER_KEY_UNAVAILABLE);
  if (member.has_family_key) throw new PasswordProofRefusal(MEMBER_ALREADY_HAS_KEY);

  const { muk, settled } = await currentPasswordKey(
    { email: identity, password: params.password, secretKey },
    () => new ApiError(400, WRONG_PASSWORD, WRONG_PASSWORD, true),
  );
  let keys: Awaited<ReturnType<typeof openUserKeys>> | null = null;
  let bundle: Uint8Array | null = null;
  try {
    keys = await openUserKeys(vaultKeys, muk);
    const userKp = xwingKeygenDerand(keys.xwingSeed);
    try {
      const ownEdPub = await ed25519PublicKeyFromSeed(keys.ed25519Seed);
      bundle = await openFamilyKeyWrap(own, vaultKeys.user_id, userKp, ownEdPub);
    } finally {
      zeroizeBytes(userKp.seed);
      zeroizeBytes(userKp.dkM);
      zeroizeBytes(userKp.skX);
    }
    const { wrappedVk, signature } = await sealFamilyKeyToMember({
      recipientPubKem: b64uDecode(member.pub_user_kem),
      bundle,
      familyId: params.familyId,
      userId: params.memberUserId,
      keyEpoch: own.key_epoch,
      signerEd25519Seed: keys.ed25519Seed,
    });
    try {
      await api.shareMemberKey(params.familyId, {
        user_id: params.memberUserId,
        key_epoch: own.key_epoch,
        wrapped_vk: b64uEncode(wrappedVk),
        signature: b64uEncode(signature),
      });
    } catch (err) {
      // Someone shared it first: the member holds the key, which is what was asked for.
      if (err instanceof ApiError && err.status === 409 && errorCode(err) === "member_key_exists") return { settled };
      throw err;
    }
    return { settled };
  } finally {
    muk.fill(0);
    bundle?.fill(0);
    keys?.xwingSeed.fill(0);
    keys?.ed25519Seed.fill(0);
    keys?.vkJournal.fill(0);
  }
}

// --- claiming a family restored from a backup -------------------------------------------------

export const CLAIM_NEEDS_KEYS =
  "This account can't hold a restored family's keys. Sign in with an account created on this server.";

/** The family id and token of an operator's claim link, read from the address's fragment
 *  (`#family=<id>&claim=<token>`), which never reaches a server or proxy log. Null when either
 *  is missing or the family id is not a UUID. */
export function parseClaimFragment(hash: string): { familyId: string; token: string } | null {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const familyId = params.get("family") ?? "";
  // `claim`, not `token`: the start-up capability capture clears any `token` fragment on a path
  // it does not own (lib/capabilityTransport.ts), as it leaves `/register#setup=` alone.
  const token = params.get("claim") ?? "";
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(familyId)) return null;
  if (token.length < 20 || token.length > 128) return null;
  return { familyId: familyId.toLowerCase(), token };
}

/**
 * Become the owner of a family restored from a backup, with the operator's one-time link and the
 * family's recovery phrase. Everything secret stays here: the phrase unwraps the family's keys on
 * this device (checked against the family's published vault key before anything is sent), this
 * login's own keys are opened with the password, a key copy sealed to this login and signed by it
 * is built, and the server's possession challenge is answered. The finish also erases the family
 * this login holds now (`replaceFamilyId`), re-authenticated like a family erase: the OPAQUE proof
 * built here, plus `secondFactor()` (the authenticator code or passkey fields).
 */
export async function claimRestoredFamily(params: {
  familyId: string;
  token: string;
  replaceFamilyId: string;
  email: string;
  password: string;
  phrase: string;
  secretKey?: string | null;
  secondFactor: () => Promise<Partial<Pick<Schemas["FamilyClaimFinishIn"], "totp_code" | "passkey_handle" | "passkey_assertion">>>;
}): Promise<Schemas["FamilyClaimFinishOut"]> {
  const kind = await accountCredentialKind();
  if (!kind.opaque) throw new PasswordProofRefusal(CLAIM_NEEDS_KEYS);
  const secretKey = await secretKeyFor(kind, params.secretKey);
  const started = await api.familyClaimStart({ family_id: params.familyId, token: params.token });
  let bundle: Uint8Array | null = null;
  let muk: Uint8Array | null = null;
  let keys: Awaited<ReturnType<typeof openUserKeys>> | null = null;
  try {
    bundle = await recoverFamilyBundleFromPhrase(
      {
        family_id: started.family_id,
        key_epoch: started.key_epoch,
        pub_vault: started.pub_vault,
        recovery_wrapped: started.recovery_wrapped,
        role: "owner",
        sole_key_holder: true,
        recovery_escrow: false,
      },
      params.phrase,
    );
    const vaultKeys = await api.vaultKeys();
    const state = await opaqueClientStartLogin({
      password: params.password,
      userIdentity: params.email.trim().toLowerCase(),
      secretKey,
    });
    const reauth = await api.opaqueReauthStart({ ke1: b64uEncode(state.ke1) });
    let ke3: Uint8Array;
    try {
      const out = await opaqueClientFinishLogin(state, b64uDecode(reauth.ke2));
      out.sessionKey.fill(0);
      out.exportKey.fill(0);
      ke3 = out.ke3;
      muk = out.muk;
    } catch {
      throw new ApiError(400, WRONG_PASSWORD, WRONG_PASSWORD, true);
    }
    keys = await openUserKeys(vaultKeys, muk);
    const own = xwingKeygenDerand(keys.xwingSeed);
    const pubUserKem = new Uint8Array(own.publicKey);
    zeroizeBytes(own.seed);
    zeroizeBytes(own.dkM);
    zeroizeBytes(own.skX);
    const { wrappedVk, signature } = await sealFamilyKeyToMember({
      recipientPubKem: pubUserKem,
      bundle,
      familyId: started.family_id,
      userId: vaultKeys.user_id,
      keyEpoch: started.key_epoch,
      signerEd25519Seed: keys.ed25519Seed,
    });
    const vaultSeed = bundle.slice(32, 64);
    let proof: Uint8Array;
    try {
      proof = await claimPossessionProof({
        possessionChallenge: b64uDecode(started.possession_challenge),
        privVaultSeed: vaultSeed,
        familyId: started.family_id,
        userId: vaultKeys.user_id,
        keyEpoch: started.key_epoch,
        pubUserKem,
        wrappedVk,
      });
    } finally {
      vaultSeed.fill(0);
    }
    const done = await api.familyClaimFinish({
      family_id: started.family_id,
      token: params.token,
      key_epoch: started.key_epoch,
      wrapped_vk: b64uEncode(wrappedVk),
      signature: b64uEncode(signature),
      possession_proof: b64uEncode(proof),
      replace_family_id: params.replaceFamilyId,
      confirm: "DELETE",
      password: "",
      opaque_ceremony_id: reauth.ceremony_id,
      opaque_ke3: b64uEncode(ke3),
      ...(await params.secondFactor()),
    });
    // Open the claimed family's keys through this login's new copy now, so the first read after
    // the claim is not locked. A failure here leaves a claimed family the unlock prompt can open.
    try {
      await unlockFromVaultKeys(await api.vaultKeys(), new Uint8Array(muk), { onlyFamily: started.family_id });
    } catch {
      /* the unlock prompt opens it */
    }
    return done;
  } finally {
    bundle?.fill(0);
    muk?.fill(0);
    keys?.xwingSeed.fill(0);
    keys?.ed25519Seed.fill(0);
    keys?.vkJournal.fill(0);
  }
}
