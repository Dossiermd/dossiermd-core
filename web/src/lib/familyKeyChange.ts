/**
 * An owner changes the family's keys, usually after somebody who held them has left.
 *
 * This browser makes the new keys, the new recovery phrase and one sealed copy for every member
 * who holds the current keys; the server re-encrypts in a background job
 * (`app/services/key_change.py`). All or nothing: until the attempt is `done`, the old keys and
 * the old phrase are the family's. So the new phrase is held in memory and shown only then.
 *
 * Copy and vectors: `tests/fixtures/family_key_change_v1.json`.
 */
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT } from "./api";
import { accountNeedsSecretKey, PasswordProofRefusal, SECRET_KEY_REQUIRED } from "./opaqueAccount";
import type { Schemas } from "./schema";
import {
  b64uDecode,
  b64uEncode,
  concatBytes,
  constantTimeEqual,
  ed25519PublicKeyFromSeed,
  ed25519Sign,
  opaqueClientFinishLogin,
  opaqueClientStartLogin,
  sealTier1ToRecovery,
  sha256,
  unwrapVaultFromRecoveryKey,
  utf8Bytes,
  type VaultKeyBundle,
  vaultPublicKeyFromSeed,
  wrapVaultToRecoveryKey,
  xwingKeygenDerand,
  zeroizeBytes,
} from "./tnoCrypto";
import {
  adoptChangedFamilyKeys,
  ensureServerKeysPinned,
  generateRecoveryPhrase24,
  openFamilyKeyWrap,
  openUserKeys,
  parseSignedEpoch,
  sealFamilyKeyToMember,
  verifyPinnedRecoveryKey,
} from "./vaultCustody";
import { outcomeUnknown } from "./writeOutcome";

export const KEY_CHANGE_FLAG = "family_key_change";

export const KEY_CHANGE_COPY = {
  title: "Change your family's keys",
  intro:
    "Everything your family has saved is encrypted again with new keys. Do this if somebody who has left could have kept a copy of the old ones.",
  recommended:
    "Somebody who could open your family's records has left. We suggest changing the keys.",
  effects_heading: "What happens",
  effects: [
    "It can take several minutes. Your family can't open its records until it has finished.",
    "You get a new recovery phrase, and the old one stops working.",
    "Everyone else has to enter their password once on each device.",
    "AI assistants and API tokens are disconnected, and scheduled reports with a sealed link stop until you set them up again.",
    "Emergency access has to be confirmed again.",
    "Files keep the key they were saved with. Only the way to that key is locked again.",
  ],
  start: "Change the keys",
  confirm_title: "Change your family's keys?",
  confirm_body: "Keep DossierMD open until the new recovery phrase appears.",
  preparing: "Making the new keys. This takes a few seconds.",
  running:
    "Your family's keys are being changed. Keep DossierMD open until the new recovery phrase appears.",
  running_elsewhere:
    "Your family's keys are being changed. This was started somewhere else.",
  done: "Your family's keys have changed.",
  done_elsewhere:
    "If you didn't save the new recovery phrase, make a new one with Reissue recovery phrase.",
  unreadable_day:
    "1 journal or cycle day was damaged and couldn't be opened, so what it said can no longer be recovered. It stays listed as damaged until somebody replaces or deletes it.",
  unreadable_days:
    "{count} journal or cycle days were damaged and couldn't be opened, so what they said can no longer be recovered. They stay listed as damaged until somebody replaces or deletes them.",
  not_received: "We couldn't reach the server, so nothing has changed. Please try again.",
  not_prepared:
    "We couldn't make the new keys on this device, so nothing has changed. Please try again.",
  phrase_ready: "Your family's new recovery phrase is ready. Save it on the Security page.",
  offer_action: "Go to Security",
  sign_out:
    "You haven't saved your family's new recovery phrase yet. Signing out deletes it, and the old one stops working once the keys have changed.",
} as const;

/** Why an attempt ended without changing anything, by the server's `attempt.error`. */
export const KEY_CHANGE_FAILED: Readonly<Record<string, string>> = {
  busy: "The server was busy, so nothing has changed. Please try again.",
  expired: "The change took too long to start, so nothing has changed. Please try again.",
  owner_changed:
    "Your sign-in or your role changed while the change was waiting, so nothing has changed. Please try again.",
  members_changed: "The people in your family changed, so the keys have not. Please try again.",
  keys_changed: "Your family's keys had already been changed. Please try again.",
  entries_unreadable:
    "Some entries could not be opened with the current keys, so nothing has changed. Please ask the person who runs this server for help.",
  failed: "Something went wrong, so nothing has changed. Please try again.",
};

export const KEY_CHANGE_NOTICES = {
  key_change: {
    title: "Your family's keys have changed",
    body: "Enter your password once on each device to open your family's records again.",
  },
  emergency_key_change: {
    title: "Confirm a new safety code",
    body: "A family with emergency access to yours has new keys. The access works again once you confirm their new safety code in Connections.",
  },
} as const;

/** What a finished change says about the damaged days it could not open; null when there were none. */
export function keyChangeUnreadable(attempt: { status: string; unreadable_days?: number } | null | undefined): string | null {
  const count = attempt?.status === "done" ? (attempt.unreadable_days ?? 0) : 0;
  if (!count) return null;
  return count === 1 ? KEY_CHANGE_COPY.unreadable_day : KEY_CHANGE_COPY.unreadable_days.replace("{count}", String(count));
}

export function keyChangeFailure(error: string | null | undefined): string {
  return KEY_CHANGE_FAILED[error ?? ""] ?? KEY_CHANGE_FAILED.failed;
}

// --- the attempt this page started -----------------------------------------------------------

/** What only this page knows until the attempt has ended. */
export interface PendingKeyChange {
  familyId: string;
  attemptId: string;
  recoveryPhrase: string;
  /** Set once the family holds the new keys: from then on the phrase is the family's. */
  done: boolean;
}
type Held = PendingKeyChange & { userId: string; bundle: VaultKeyBundle };
/** This page's last attempt ended without a change, and why. */
export interface EndedKeyChange {
  familyId: string;
  message: string;
}

export const KEY_CHANGE_POLL_MS = 3000;
/** A request whose answer was lost may still arrive at the server. */
const LOST_ANSWER_GRACE_MS = 60_000;
/**
 * The server refuses the status read (the role or the feature is gone), but the change may still
 * be running.
 */
const REFUSED_READS_MS = 60 * 60_000;

let held: Held | null = null;
let ended: EndedKeyChange | null = null;
const listeners = new Set<() => void>();

// The new phrase exists on this page only, whichever route is showing.
const warnBeforeUnload = (e: BeforeUnloadEvent) => e.preventDefault();

function publish(next: Held | null, why: EndedKeyChange | null = null): void {
  if (held && held.bundle !== next?.bundle) wipe(held.bundle);
  held = next;
  ended = why;
  if (typeof window !== "undefined") {
    if (held) window.addEventListener("beforeunload", warnBeforeUnload);
    else window.removeEventListener("beforeunload", warnBeforeUnload);
  }
  for (const listener of listeners) listener();
}

export function subscribeKeyChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
export function pendingKeyChange(): PendingKeyChange | null {
  return held;
}
export function endedKeyChange(): EndedKeyChange | null {
  return ended;
}
/** The phrase was saved, or the session is over. */
export function forgetKeyChange(): void {
  publish(null);
}
if (typeof window !== "undefined") window.addEventListener(LOCAL_PHI_CLEARED_EVENT, forgetKeyChange);

/** Whether the family's keys are the ones this page made. */
async function usesNewKeys(mine: Held): Promise<boolean> {
  const family = ((await api.vaultKeys()).family_keys ?? []).find((k) => k.family_id === mine.familyId);
  return family?.pub_vault === b64uEncode(vaultPublicKeyFromSeed(mine.bundle.privVaultSeed!));
}

/**
 * Follow the attempt to its end, whichever page is showing. The phrase is dropped only on the
 * server's word: the attempt failed, or the server no longer tells about it and the family's keys
 * are not the ones made here. `knownBy` is set when the request's answer was lost.
 */
async function follow(mine: Held, knownBy: number | null): Promise<void> {
  let refusedSince: number | null = null;
  while (held === mine) {
    await new Promise((resolve) => setTimeout(resolve, KEY_CHANGE_POLL_MS));
    if (held !== mine) return;
    const readAt = Date.now();
    let attempt: Schemas["FamilyKeyChangeAttempt"] | null | undefined;
    try {
      attempt = (await api.familyKeyChange(mine.familyId)).attempt;
      refusedSince = null;
    } catch (err) {
      if (!(err instanceof ApiError && (err.status === 403 || err.status === 404))) continue;
      refusedSince ??= readAt;
    }
    if (held !== mine) return;
    const end = (message: string) => publish(null, { familyId: mine.familyId, message });
    const own = attempt?.attempt_id === mine.attemptId ? attempt : null;
    if (own?.status === "failed") return end(keyChangeFailure(own.error));
    if (!own) {
      // Another attempt may have replaced a finished one: the keys themselves tell.
      let used: boolean;
      try {
        used = await usesNewKeys(mine);
      } catch {
        continue;
      }
      if (held !== mine) return;
      if (!used) {
        if (refusedSince !== null) {
          if (readAt - refusedSince >= REFUSED_READS_MS) end(keyChangeFailure("owner_changed"));
        } else if (knownBy === null) end(keyChangeFailure(null));
        else if (readAt >= knownBy) end(KEY_CHANGE_COPY.not_received);
        continue;
      }
    } else if (own.status !== "done") continue;
    try {
      // This page then doesn't ask for the password again.
      await adoptChangedFamilyKeys(mine.userId, mine.bundle);
    } catch {
      /* the unlock prompt opens them */
    }
    if (held === mine) publish({ ...mine, done: true });
  }
}

// --- making the new keys ---------------------------------------------------------------------

function wipe(bundle: VaultKeyBundle): void {
  for (const key of [bundle.dkStandard, bundle.dkPrivate, bundle.privVaultSeed, bundle.privVaultPrivateSeed]) {
    zeroizeBytes(key);
  }
}

const random32 = () => crypto.getRandomValues(new Uint8Array(32));

/**
 * Everything the request carries besides the password proof, made from the signed-in owner's own
 * keys. Checked before it is returned: the owner's copy and the recovery phrase both open the new
 * keys, because after the change nothing else does.
 */
export async function buildKeyChange(params: {
  familyId: string;
  userId: string;
  email: string;
  keyEpoch: number;
  roster: Schemas["MemberPublicKeyOut"][];
  userKeys: { xwingSeed: Uint8Array; ed25519Seed: Uint8Array };
  /** Where the 72-hour copy is sealed to; null for a family without one. */
  pubRecovery: Uint8Array | null;
}): Promise<{
  body: Omit<Schemas["FamilyKeyChangeIn"], "attempt_id" | "new_keys" | "password">;
  bundle: VaultKeyBundle;
  recoveryPhrase: string;
}> {
  const { familyId, userId, keyEpoch } = params;
  const bundle: VaultKeyBundle = {
    familyId,
    keyEpoch,
    dkStandard: random32(),
    dkPrivate: random32(),
    privVaultSeed: random32(),
    privVaultPrivateSeed: random32(),
  };
  const raw = concatBytes(bundle.dkStandard, bundle.privVaultSeed!, bundle.dkPrivate!, bundle.privVaultPrivateSeed!);
  const own = xwingKeygenDerand(params.userKeys.xwingSeed);
  try {
    const signVault = (seed: Uint8Array, slot: 1 | 2) =>
      ed25519Sign(
        params.userKeys.ed25519Seed,
        concatBytes(utf8Bytes(`dm-pv-sig-v3|${familyId}|${keyEpoch}|${slot}|`), vaultPublicKeyFromSeed(seed)),
      );
    const holders = params.roster.filter((m) => m.has_family_key && m.pub_user_kem);
    const copies: Schemas["KeyChangeMemberCopy"][] = [];
    for (const member of holders) {
      const mine = member.user_id === userId;
      const recipient = b64uDecode(member.pub_user_kem!);
      if (mine && !constantTimeEqual(recipient, own.publicKey)) throw new Error("own public key mismatch");
      const { wrappedVk, signature } = await sealFamilyKeyToMember({
        recipientPubKem: recipient,
        bundle: raw,
        familyId,
        userId: member.user_id,
        keyEpoch,
        signerEd25519Seed: params.userKeys.ed25519Seed,
      });
      copies.push({
        user_id: member.user_id,
        sealed_to: b64uEncode(await sha256(recipient)),
        wrapped_vk: b64uEncode(wrappedVk),
        signature: b64uEncode(signature),
      });
    }

    const recoveryPhrase = generateRecoveryPhrase24();
    const recoveryWrapped = await wrapVaultToRecoveryKey({ recoveryKey: recoveryPhrase, familyId, bundle128: raw });

    const ownCopy = copies.find((copy) => copy.user_id === userId);
    if (!ownCopy) throw new Error("the owner does not hold the family's keys");
    const opened = [
      await openFamilyKeyWrap(
        { ...ownCopy, family_id: familyId, key_epoch: keyEpoch, recovery_escrow_active: false, recovery_escrow_stale: false, strict_tno: false },
        userId,
        own,
        await ed25519PublicKeyFromSeed(params.userKeys.ed25519Seed),
      ),
      await unwrapVaultFromRecoveryKey({ recoveryKey: recoveryPhrase, familyId, wrapped: recoveryWrapped }),
    ];
    const good = opened.every((bytes) => constantTimeEqual(bytes, raw));
    for (const bytes of opened) bytes.fill(0);
    if (!good) throw new Error("the new keys did not open again");

    return {
      body: {
        new_pub_vault_sig: b64uEncode(await signVault(bundle.privVaultSeed!, 1)),
        new_pub_vault_private_sig: b64uEncode(await signVault(bundle.privVaultPrivateSeed!, 2)),
        member_copies: copies,
        recovery_wrapped: b64uEncode(recoveryWrapped),
        recovery_hsm_wrapped: params.pubRecovery
          ? b64uEncode(
              await sealTier1ToRecovery({
                pubRecovery: params.pubRecovery,
                familyId,
                ownerUserId: userId,
                email: params.email,
                dkStandard: bundle.dkStandard,
                privVaultSeed: bundle.privVaultSeed!,
              }),
            )
          : null,
      },
      bundle,
      recoveryPhrase,
    };
  } catch (err) {
    wipe(bundle);
    throw err;
  } finally {
    raw.fill(0);
    zeroizeBytes(own.seed);
    zeroizeBytes(own.dkM);
    zeroizeBytes(own.skX);
  }
}

/**
 * Ask for the change. The password opens the owner's own keys here (they sign the new copies) and
 * its proof rides the request; the password itself is never sent. Afterwards the attempt is
 * {@link pendingKeyChange}, also when the answer was lost: the next status read tells which.
 */
export async function requestKeyChange(params: {
  familyId: string;
  email: string;
  password: string;
  secretKey?: string | null;
  secondFactor: () => Promise<Partial<Pick<Schemas["FamilyKeyChangeIn"], "totp_code" | "passkey_handle" | "passkey_assertion">>>;
}): Promise<void> {
  const { familyId } = params;
  const secretKey = params.secretKey?.trim() || null;
  if (!secretKey && await accountNeedsSecretKey()) throw new PasswordProofRefusal(SECRET_KEY_REQUIRED);

  // Everything that can fail without the password comes before it: a started proof is charged as
  // an attempt until the request that carries it is accepted.
  const [vaultKeys, roster, server] = await Promise.all([api.vaultKeys(), api.memberPublicKeys(familyId), api.vaultEpoch()]);
  const family = (vaultKeys.family_keys ?? []).find((k) => k.family_id === familyId);
  const epoch = parseSignedEpoch(server.epoch);
  if (!family || !epoch) throw new PasswordProofRefusal(KEY_CHANGE_COPY.not_prepared);
  // A family without a 72-hour copy does not gain one here.
  const pubRecovery = family.recovery_escrow_active && !family.strict_tno && server.pub_recovery ? b64uDecode(server.pub_recovery) : null;
  await ensureServerKeysPinned({ epoch, pubRecovery, requireConfirmation: true });
  if (pubRecovery) await verifyPinnedRecoveryKey(pubRecovery);

  const state = await opaqueClientStartLogin({
    password: params.password,
    userIdentity: params.email.trim().toLowerCase(),
    secretKey,
  });
  const reauth = await api.opaqueReauthStart({ ke1: b64uEncode(state.ke1) });
  let proof: Awaited<ReturnType<typeof opaqueClientFinishLogin>>;
  try {
    proof = await opaqueClientFinishLogin(state, b64uDecode(reauth.ke2));
  } catch {
    const wrong = "current password is incorrect";
    throw new ApiError(400, wrong, wrong, true);
  }
  proof.sessionKey.fill(0);
  proof.exportKey.fill(0);

  let made: Awaited<ReturnType<typeof buildKeyChange>>;
  try {
    const userKeys = await openUserKeys(vaultKeys, proof.muk);
    try {
      made = await buildKeyChange({
        familyId,
        userId: vaultKeys.user_id,
        email: params.email,
        keyEpoch: family.key_epoch + 1,
        roster,
        userKeys,
        pubRecovery,
      });
    } finally {
      userKeys.xwingSeed.fill(0);
      userKeys.ed25519Seed.fill(0);
      userKeys.vkJournal.fill(0);
    }
  } catch {
    throw new PasswordProofRefusal(KEY_CHANGE_COPY.not_prepared);
  } finally {
    proof.muk.fill(0);
  }

  const attemptId = crypto.randomUUID();
  let factor: Awaited<ReturnType<typeof params.secondFactor>>;
  try {
    factor = await params.secondFactor();
  } catch (err) {
    wipe(made.bundle);
    throw err;
  }
  const mine: Held = {
    familyId,
    attemptId,
    recoveryPhrase: made.recoveryPhrase,
    done: false,
    userId: vaultKeys.user_id,
    bundle: made.bundle,
  };
  publish(mine);
  let knownBy: number | null = null;
  try {
    await api.requestFamilyKeyChange(
      familyId,
      {
        ...made.body,
        attempt_id: attemptId,
        password: "",
        opaque_ceremony_id: reauth.ceremony_id,
        opaque_ke3: b64uEncode(proof.ke3),
        ...factor,
      },
      { bundle: made.bundle, epoch },
    );
  } catch (err) {
    if (!outcomeUnknown(err)) {
      if (held === mine) forgetKeyChange();
      throw err;
    }
    knownBy = Date.now() + LOST_ANSWER_GRACE_MS;
  }
  void follow(mine, knownBy);
}
