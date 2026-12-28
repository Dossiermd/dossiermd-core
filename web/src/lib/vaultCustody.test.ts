import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { p256, p256_oprf } from "@noble/curves/nist.js";
import {
  OPAQUE_RECORD_LEN,
  OPAQUE_RECORD_VERSION,
  RECOVERY_WRAP_V4_BLOB_LEN,
  RECOVERY_WRAP_V4_VERSION,
  b64uDecode,
  b64uEncode,
  bytesToHex,
  concatBytes,
  ed25519PublicKeyFromSeed,
  ed25519Sign,
  sha256,
  unwrapVaultFromRecoveryKey,
  utf8Bytes,
  wrapKeyToXwing,
  wrapUserPrivateBundle,
  wrapVkJournal,
  xwingDecaps,
  xwingKeygenDerand,
  type SignedGrantEpochWire,
} from "./tnoCrypto";
import {
  SERVER_KEY_MISMATCH_MESSAGE,
  VAULT_LOCKED_EVENT,
  VAULT_RELOAD_SESSION_KEY,
  buildOpaqueRegistrationFinish,
  cacheVaultEpoch,
  clearVaultCustody,
  consumePendingTwofaMuk,
  decryptClientJournalText,
  encryptClientJournalText,
  ensureServerKeysPinned,
  familyIdFromApiPath,
  getUnlockedTier1ForEscrow,
  hasJournalKey,
  hasVaultBundle,
  isOpaqueSession,
  isTnoCustodyActive,
  markOpaqueSession,
  mustSealOwnJournal,
  prepareOpaqueRegistration,
  prepareVaultRequestHeaders,
  readStoredServerPin,
  requireClientJournalCiphertext,
  resealStaleRecoveryCopies,
  restoreVaultCustodyFromReloadShare,
  serverKeyPromptCopy,
  serverPinStorageKey,
  setServerKeyConfirmHandler,
  stashPendingTwofaMuk,
  storeVaultBundles,
  unlockFromVaultKeys,
  updateVaultClockSkew,
  vaultGrantHeaderForRequest,
  verifyPinnedRecoveryKey,
  withPendingTwofaMuk,
} from "./vaultCustody";
import outwardFixture from "../../../tests/fixtures/outward_sharing_v1.json";
import tnoPinsJson from "../../../shared/tno-pins.json" with { type: "json" };
import { commitPrivate, commitStandard } from "./keyCommitment";

function u64be(n: number): Uint8Array {
  const out = new Uint8Array(8);
  new DataView(out.buffer).setBigUint64(0, BigInt(n), false);
  return out;
}

async function makeSignedEpoch(
  issuerFill = 0x41,
  opts?: { issuedAt?: number; expiresAt?: number; kid?: string },
): Promise<SignedGrantEpochWire> {
  const issuerSeed = new Uint8Array(32).fill(issuerFill);
  const epochSeed = new Uint8Array(32).fill(0x42);
  const issuerPub = await ed25519PublicKeyFromSeed(issuerSeed);
  const epochKp = xwingKeygenDerand(epochSeed);
  const now = Math.floor(Date.now() / 1000);
  const kid = opts?.kid ?? "ep_test_00000001";
  const issuedAt = opts?.issuedAt ?? now - 60;
  const expiresAt = opts?.expiresAt ?? now + 3600;
  const msg = concatBytes(
    utf8Bytes("dm-grant-epoch-v1|"),
    utf8Bytes(kid),
    u64be(issuedAt),
    u64be(expiresAt),
    epochKp.publicKey,
  );
  const sig = await ed25519Sign(issuerSeed, msg);
  return {
    kid,
    issued_at: issuedAt,
    expires_at: expiresAt,
    public_key: b64uEncode(epochKp.publicKey),
    issuer_public_key: b64uEncode(issuerPub),
    signature: b64uEncode(sig),
  };
}

async function signFmkAad(
  edSeed: Uint8Array,
  aad: Uint8Array,
  wrappedVk: Uint8Array,
): Promise<string> {
  const sig = await ed25519Sign(
    edSeed,
    concatBytes(utf8Bytes("dm-fmk-sig-v3|"), aad, utf8Bytes("|"), wrappedVk),
  );
  return b64uEncode(sig);
}

describe("vaultCustody", () => {
  // A first-seen server key needs the person's confirmation (no handler refuses); these tests
  // stand in for a person who confirmed it. The refusal itself is pinned below.
  beforeEach(() => {
    setServerKeyConfirmHandler(() => true);
  });

  afterEach(async () => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
    setServerKeyConfirmHandler(null);
    await clearVaultCustody();
    localStorage.clear();
  });

  it("extracts family UUIDs from family-scoped and unit-scoped API paths only", () => {
    expect(familyIdFromApiPath("/families/11111111-2222-3333-4444-555555555555/members")).toBe(
      "11111111-2222-3333-4444-555555555555",
    );
    expect(familyIdFromApiPath("/families/AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE?limit=10")).toBe(
      "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    );
    expect(familyIdFromApiPath("/units/22222222-3333-4444-5555-666666666666/invitations")).toBe(
      "22222222-3333-4444-5555-666666666666",
    );
    expect(familyIdFromApiPath("/units/BBBBBBBB-CCCC-DDDD-EEEE-FFFFFFFFFFFF")).toBe(
      "bbbbbbbb-cccc-dddd-eeee-ffffffffffff",
    );
    expect(familyIdFromApiPath("/me")).toBeNull();
    expect(familyIdFromApiPath("/auth/vault-keys")).toBeNull();
  });

  it("unwraps OPAQUE VaultKeysOut, seals X-Vault-Grant, and enforces 2-of-2 F5 reload custody", async () => {
    const epoch = await makeSignedEpoch();
    const userId = "99999999-8888-7777-6666-555555555555";
    const familyId = "11111111-2222-3333-4444-555555555555";
    const muk = new Uint8Array(32).fill(0x77);

    const userXwingSeed = new Uint8Array(32).fill(0x11);
    const userEdSeed = new Uint8Array(32).fill(0x22);
    const userXwingKp = xwingKeygenDerand(userXwingSeed);
    const userEdPub = await ed25519PublicKeyFromSeed(userEdSeed);
    const wrappedUser = await wrapUserPrivateBundle({
      muk: new Uint8Array(muk),
      xwingSeed: userXwingSeed,
      ed25519Seed: userEdSeed,
      userId,
    });

    const dkStandard = new Uint8Array(32).fill(0xa1);
    const pvSeed = new Uint8Array(32).fill(0xa2);
    const dkPrivate = new Uint8Array(32).fill(0xa3);
    const pvpSeed = new Uint8Array(32).fill(0xa4);
    const pvKp = xwingKeygenDerand(pvSeed);
    const aad = utf8Bytes(`fmk:v3:${familyId}:${userId}:1`);
    const wrappedVk = await wrapKeyToXwing(
      userXwingKp.publicKey,
      concatBytes(dkStandard, pvSeed, dkPrivate, pvpSeed),
      aad,
    );
    const signature = await signFmkAad(userEdSeed, aad, wrappedVk);

    const count = await unlockFromVaultKeys(
      {
        user_id: userId,
        has_secret_key: false,
        pub_user_kem: b64uEncode(userXwingKp.publicKey),
        pub_user_sign: b64uEncode(userEdPub),
        wrapped_user_keys: b64uEncode(wrappedUser),
        family_keys: [
          {
            family_id: familyId,
            key_epoch: 1,
            strict_tno: false,
            recovery_escrow_active: true,
            wrapped_vk: b64uEncode(wrappedVk),
            signature,
            pub_vault: b64uEncode(pvKp.publicKey),
          } as unknown as NonNullable<Parameters<typeof unlockFromVaultKeys>[0]["family_keys"]>[number],
        ],
        demo_bundles: [],
        vault_epoch: epoch as unknown as Record<string, string | number>,
      },
      muk,
    );

    expect(count).toBe(1);
    // MUK must be zeroized in place by unlockFromVaultKeys:
    expect(Array.from(muk).every((b) => b === 0)).toBe(true);
    expect(await hasVaultBundle(familyId)).toBe(true);

    const grant = await vaultGrantHeaderForRequest(
      `/families/${familyId}/members`,
      "GET",
      "test-bearer-jwt",
    );
    expect(grant).toBeTruthy();
    expect(b64uDecode(grant!).length).toBeGreaterThan(1120);

    // Non-family paths emit no grant without override, and emit X-Vault-Grant when familyIdOverride is supplied:
    expect(await vaultGrantHeaderForRequest("/me", "GET", "test-bearer-jwt")).toBeNull();
    const overrideHeaders = await prepareVaultRequestHeaders({
      path: "/me/api-tokens",
      method: "POST",
      bearerToken: "test-bearer-jwt",
      familyIdOverride: familyId,
    });
    expect(overrideHeaders["X-Vault-Grant"]).toBeTruthy();
    expect(b64uDecode(overrideHeaders["X-Vault-Grant"]).length).toBeGreaterThan(1120);

    // Share A was written to sessionStorage; if sessionStorage Share A is dropped (tab close),
    // restoreVaultCustodyFromReloadShare MUST fail to reconstruct the bundle after RAM wipe:
    const savedShareA = sessionStorage.getItem(VAULT_RELOAD_SESSION_KEY);
    expect(savedShareA).toBeTruthy();

    // Wipe RAM via event, verify bundle is gone:
    window.dispatchEvent(new Event("dm-session-ended"));
    expect(await hasVaultBundle(familyId)).toBe(false);
    expect(sessionStorage.getItem(VAULT_RELOAD_SESSION_KEY)).toBeNull();
    expect(await restoreVaultCustodyFromReloadShare()).toBe(false);
  });

  it("unwraps VK_Journal for 0x04 client-only diary prose and wipes it at a session boundary", async () => {
    const epoch = await makeSignedEpoch();
    const userId = "99999999-8888-7777-6666-555555555555";
    const familyId = "11111111-2222-3333-4444-555555555555";
    const muk = new Uint8Array(32).fill(0x55);

    const userXwingSeed = new Uint8Array(32).fill(0x13);
    const userEdSeed = new Uint8Array(32).fill(0x24);
    const vkJournal = new Uint8Array(32).fill(0x69);
    const userXwingKp = xwingKeygenDerand(userXwingSeed);
    const userEdPub = await ed25519PublicKeyFromSeed(userEdSeed);
    const wrappedUser = await wrapUserPrivateBundle({
      muk: new Uint8Array(muk),
      xwingSeed: userXwingSeed,
      ed25519Seed: userEdSeed,
      userId,
    });
    const wrappedJournal = await wrapVkJournal({
      muk: new Uint8Array(muk),
      vkJournal,
      userId,
    });
    const fmkAad = utf8Bytes(`fmk:v3:${familyId}:${userId}:1`);
    const wrappedVk = await wrapKeyToXwing(
      userXwingKp.publicKey,
      concatBytes(
        new Uint8Array(32).fill(0xb1),
        new Uint8Array(32).fill(0xb2),
        new Uint8Array(32).fill(0xb3),
        new Uint8Array(32).fill(0xb4),
      ),
      fmkAad,
    );
    const fmkSig = await signFmkAad(userEdSeed, fmkAad, wrappedVk);

    await unlockFromVaultKeys(
      {
        user_id: userId,
        has_secret_key: false,
        pub_user_kem: b64uEncode(userXwingKp.publicKey),
        pub_user_sign: b64uEncode(userEdPub),
        wrapped_user_keys: b64uEncode(wrappedUser),
        wrapped_vk_journal: b64uEncode(wrappedJournal),
        family_keys: [
          {
            family_id: familyId,
            key_epoch: 1,
            strict_tno: true,
            recovery_escrow_active: false,
            recovery_escrow_stale: false,
            wrapped_vk: b64uEncode(wrappedVk),
            signature: fmkSig,
          },
        ],
        demo_bundles: [],
        vault_epoch: epoch as unknown as Record<string, string | number>,
      },
      muk,
    );

    expect(await hasJournalKey(userId)).toBe(true);
    const sealed = await encryptClientJournalText(
      userId,
      "2026-11-30",
      "Strictly client-only diary prose.",
    );
    expect(sealed).toBeTruthy();
    expect(b64uDecode(sealed!)[0]).toBe(0x04);
    expect(await decryptClientJournalText(userId, "2026-11-30", sealed!)).toBe(
      "Strictly client-only diary prose.",
    );
    // Date-bound AAD rejects replay onto another day:
    expect(await decryptClientJournalText(userId, "2026-12-01", sealed!)).toBeNull();

    // `beginSignin()` (`dm-browser-boundary` + `dm-local-phi-cleared`) wipes RAM custody:
    window.dispatchEvent(new CustomEvent("dm-browser-boundary", { detail: false }));
    window.dispatchEvent(new Event("dm-local-phi-cleared"));
    expect(await hasVaultBundle(familyId)).toBe(false);
    expect(await hasJournalKey(userId)).toBe(false);
  });

  it("unwraps user keys & VK_Journal for 0-family users, verifies FMK signatures, pins server keys across logout, and stashes pending 2FA MUK", async () => {
    const epochA = await makeSignedEpoch(0x41);
    const epochB = await makeSignedEpoch(0x99);
    await cacheVaultEpoch(epochA);
    expect(readStoredServerPin()).toEqual({
      issuer_pk: epochA.issuer_public_key,
      recovery_sha256: null,
    });
    expect(localStorage.getItem(serverPinStorageKey())).toBeTruthy();
    expect(isTnoCustodyActive()).toBe(true);
    // Rejects MITM issuer key swap with exact C3 refusal message:
    await expect(cacheVaultEpoch(epochB)).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);

    // Pin MUST survive logout / clearVaultCustody() :
    await clearVaultCustody();
    expect(readStoredServerPin()?.issuer_pk).toBe(epochA.issuer_public_key);
    await expect(cacheVaultEpoch(epochB)).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);

    // Clearing site storage is the only way to clear the pin:
    localStorage.clear();
    expect(isTnoCustodyActive()).toBe(false);
    await cacheVaultEpoch(epochB);

    // Pending-2FA MUK stash binds strictly to challenge:
    const wrongMuk = new Uint8Array(32).fill(0x22);
    stashPendingTwofaMuk(wrongMuk, "ch-mismatch");
    expect(consumePendingTwofaMuk("ch-other")).toBeNull();
    expect(consumePendingTwofaMuk("ch-mismatch")).toBeNull();

    const localMuk = new Uint8Array(32).fill(0x3c);
    stashPendingTwofaMuk(localMuk, "ch-valid-1");
    localMuk.fill(0);
    const consumed = consumePendingTwofaMuk("ch-valid-1");
    expect(consumed).not.toBeNull();
    expect(Array.from(consumed!).every((b) => b === 0x3c)).toBe(true);
    expect(consumePendingTwofaMuk("ch-valid-1")).toBeNull();

    // 0-family user still unwraps wrapped_user_keys & wrapped_vk_journal:
    const userId = "88888888-7777-6666-5555-444444444444";
    const familyId = "12121212-3434-5656-7878-909090909090";
    const userXwingSeed = new Uint8Array(32).fill(0x19);
    const userEdSeed = new Uint8Array(32).fill(0x29);
    const vkJ = new Uint8Array(32).fill(0x49);
    const userXwingKp = xwingKeygenDerand(userXwingSeed);
    const userEdPub = await ed25519PublicKeyFromSeed(userEdSeed);
    const wrappedUser = await wrapUserPrivateBundle({
      muk: new Uint8Array(consumed!),
      xwingSeed: userXwingSeed,
      ed25519Seed: userEdSeed,
      userId,
    });
    const wrappedJournal = await wrapVkJournal({
      muk: new Uint8Array(consumed!),
      vkJournal: vkJ,
      userId,
    });
    const zeroFamCount = await unlockFromVaultKeys(
      {
        user_id: userId,
        has_secret_key: false,
        pub_user_kem: b64uEncode(userXwingKp.publicKey),
        pub_user_sign: b64uEncode(userEdPub),
        wrapped_user_keys: b64uEncode(wrappedUser),
        wrapped_vk_journal: b64uEncode(wrappedJournal),
        family_keys: [],
        demo_bundles: [],
        vault_epoch: epochB as unknown as Record<string, string | number>,
      },
      new Uint8Array(consumed!),
    );
    expect(zeroFamCount).toBe(0);
    expect(await hasJournalKey(userId)).toBe(true);

    // Owner Ed25519 signature verification on FamilyMemberKeyOut:
    const aad = utf8Bytes(`fmk:v3:${familyId}:${userId}:1`);
    const wrappedVk = await wrapKeyToXwing(
      userXwingKp.publicKey,
      concatBytes(
        new Uint8Array(32).fill(0xc1),
        new Uint8Array(32).fill(0xc2),
        new Uint8Array(32).fill(0xc3),
        new Uint8Array(32).fill(0xc4),
      ),
      aad,
    );
    const validSig = await ed25519Sign(
      userEdSeed,
      concatBytes(utf8Bytes("dm-fmk-sig-v3|"), aad, utf8Bytes("|"), wrappedVk),
    );
    const unlockedCount = await unlockFromVaultKeys(
      {
        user_id: userId,
        has_secret_key: false,
        pub_user_kem: b64uEncode(userXwingKp.publicKey),
        pub_user_sign: b64uEncode(userEdPub),
        wrapped_user_keys: b64uEncode(wrappedUser),
        family_keys: [
          {
            family_id: familyId,
            key_epoch: 1,
            strict_tno: false,
            recovery_escrow_active: true,
            wrapped_vk: b64uEncode(wrappedVk),
            signature: b64uEncode(validSig),
            signer_pub_user_sign: b64uEncode(userEdPub),
          } as unknown as NonNullable<Parameters<typeof unlockFromVaultKeys>[0]["family_keys"]>[number],
        ],
        demo_bundles: [],
        vault_epoch: epochB as unknown as Record<string, string | number>,
      },
      new Uint8Array(consumed!),
    );
    expect(unlockedCount).toBe(1);

    const badSig = new Uint8Array(validSig);
    badSig[0] ^= 0xff;
    await expect(
      unlockFromVaultKeys(
        {
          user_id: userId,
          has_secret_key: false,
          pub_user_kem: b64uEncode(userXwingKp.publicKey),
          pub_user_sign: b64uEncode(userEdPub),
          wrapped_user_keys: b64uEncode(wrappedUser),
          family_keys: [
            {
              family_id: familyId,
              key_epoch: 1,
              strict_tno: false,
              recovery_escrow_active: true,
              wrapped_vk: b64uEncode(wrappedVk),
              signature: b64uEncode(badSig),
              signer_user_id: userId,
            } as unknown as NonNullable<Parameters<typeof unlockFromVaultKeys>[0]["family_keys"]>[number],
          ],
          demo_bundles: [],
          vault_epoch: epochB as unknown as Record<string, string | number>,
        },
        new Uint8Array(consumed!),
      ),
    ).rejects.toThrow(/Invalid family member key signature/);

    // Fail-closed 0x04 personal diary prose when vault is locked (never downgrades to plaintext,
    // and attaches `{ status: 428, nothingSent: true }` for `useFormWrite`):
    await clearVaultCustody();
    const lockedEvents: Event[] = [];
    const onLocked = (ev: Event) => lockedEvents.push(ev);
    window.addEventListener(VAULT_LOCKED_EVENT, onLocked);
    try {
      let caught: unknown = null;
      try {
        await requireClientJournalCiphertext(userId, "2026-11-30", "Never send me in plaintext");
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(Error);
      expect((caught as Error).message).toBe("Unlock your vault before saving private diary notes.");
      expect((caught as { status?: number; nothingSent?: boolean }).status).toBe(428);
      expect((caught as { status?: number; nothingSent?: boolean }).nothingSent).toBe(true);
      expect(lockedEvents.length).toBe(1);
    } finally {
      window.removeEventListener(VAULT_LOCKED_EVENT, onLocked);
    }
  });

  it("pins ownEdPub root-of-trust, rejects empty/zero/rogue FMK signatures & pub_vault mismatch, and handles expired epochs + rollbacks", async () => {
    const now = Math.floor(Date.now() / 1000);
    const epoch = await makeSignedEpoch(0x41, { issuedAt: now - 60, expiresAt: now + 3600 });
    const userId = "77777777-6666-5555-4444-333333333333";
    const familyId = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
    const muk = new Uint8Array(32).fill(0x66);

    const userXwingSeed = new Uint8Array(32).fill(0x15);
    const userEdSeed = new Uint8Array(32).fill(0x25);
    const rogueEdSeed = new Uint8Array(32).fill(0x95);
    const userXwingKp = xwingKeygenDerand(userXwingSeed);
    const userEdPub = await ed25519PublicKeyFromSeed(userEdSeed);
    const rogueEdPub = await ed25519PublicKeyFromSeed(rogueEdSeed);
    const wrappedUser = await wrapUserPrivateBundle({
      muk: new Uint8Array(muk),
      xwingSeed: userXwingSeed,
      ed25519Seed: userEdSeed,
      userId,
    });

    const dkStandard = new Uint8Array(32).fill(0xd1);
    const pvSeed = new Uint8Array(32).fill(0xd2);
    const aad = utf8Bytes(`fmk:v3:${familyId}:${userId}:1`);
    const wrappedVk64 = await wrapKeyToXwing(
      userXwingKp.publicKey,
      concatBytes(dkStandard, pvSeed),
      aad,
    );

    // 1. Rejects empty signature:
    await expect(
      unlockFromVaultKeys(
        {
          user_id: userId,
          has_secret_key: false,
          pub_user_kem: b64uEncode(userXwingKp.publicKey),
          pub_user_sign: b64uEncode(userEdPub),
          wrapped_user_keys: b64uEncode(wrappedUser),
          family_keys: [
            {
              family_id: familyId,
              key_epoch: 1,
              strict_tno: false,
              recovery_escrow_active: false,
              recovery_escrow_stale: false,
              wrapped_vk: b64uEncode(wrappedVk64),
              signature: "",
            },
          ],
          demo_bundles: [],
          vault_epoch: epoch as unknown as Record<string, string | number>,
        },
        new Uint8Array(muk),
      ),
    ).rejects.toThrow(/Missing family member key signature/);

    // 2. Rejects all-zero 64-byte signature (no bypass):
    await expect(
      unlockFromVaultKeys(
        {
          user_id: userId,
          has_secret_key: false,
          pub_user_kem: b64uEncode(userXwingKp.publicKey),
          pub_user_sign: b64uEncode(userEdPub),
          wrapped_user_keys: b64uEncode(wrappedUser),
          family_keys: [
            {
              family_id: familyId,
              key_epoch: 1,
              strict_tno: false,
              recovery_escrow_active: false,
              recovery_escrow_stale: false,
              wrapped_vk: b64uEncode(wrappedVk64),
              signature: b64uEncode(new Uint8Array(64)),
            },
          ],
          demo_bundles: [],
          vault_epoch: epoch as unknown as Record<string, string | number>,
        },
        new Uint8Array(muk),
      ),
    ).rejects.toThrow(/Invalid family member key signature/);

    // 3. Rejects rogue server `signer_pub_user_sign` when self-signed (`!signer_user_id`):
    const rogueSig = await signFmkAad(rogueEdSeed, aad, wrappedVk64);
    await expect(
      unlockFromVaultKeys(
        {
          user_id: userId,
          has_secret_key: false,
          pub_user_kem: b64uEncode(userXwingKp.publicKey),
          pub_user_sign: b64uEncode(userEdPub),
          wrapped_user_keys: b64uEncode(wrappedUser),
          family_keys: [
            {
              family_id: familyId,
              key_epoch: 1,
              strict_tno: false,
              recovery_escrow_active: false,
              wrapped_vk: b64uEncode(wrappedVk64),
              signature: rogueSig,
              signer_pub_user_sign: b64uEncode(rogueEdPub),
            } as unknown as NonNullable<Parameters<typeof unlockFromVaultKeys>[0]["family_keys"]>[number],
          ],
          demo_bundles: [],
          vault_epoch: epoch as unknown as Record<string, string | number>,
        },
        new Uint8Array(muk),
      ),
    ).rejects.toThrow(/Invalid family member key signature/);

    // 4. Rejects pub_vault mismatch, accepts pipe-delimited ownEdPub signature with matching pub_vault:
    const pipeSig = b64uEncode(
      await ed25519Sign(
        userEdSeed,
        concatBytes(utf8Bytes(`dm-fmk-sig-v3|${familyId}|${userId}|1|`), wrappedVk64),
      ),
    );
    const wrongPvKp = xwingKeygenDerand(new Uint8Array(32).fill(0xee));
    await expect(
      unlockFromVaultKeys(
        {
          user_id: userId,
          has_secret_key: false,
          pub_user_kem: b64uEncode(userXwingKp.publicKey),
          pub_user_sign: b64uEncode(userEdPub),
          wrapped_user_keys: b64uEncode(wrappedUser),
          family_keys: [
            {
              family_id: familyId,
              key_epoch: 1,
              strict_tno: false,
              recovery_escrow_active: false,
              wrapped_vk: b64uEncode(wrappedVk64),
              signature: pipeSig,
              pub_vault: b64uEncode(wrongPvKp.publicKey),
            } as unknown as NonNullable<Parameters<typeof unlockFromVaultKeys>[0]["family_keys"]>[number],
          ],
          demo_bundles: [],
          vault_epoch: epoch as unknown as Record<string, string | number>,
        },
        new Uint8Array(muk),
      ),
    ).rejects.toThrow(/Vault public key mismatch/);

    const validPvKp = xwingKeygenDerand(pvSeed);
    expect(
      await unlockFromVaultKeys(
        {
          user_id: userId,
          has_secret_key: false,
          pub_user_kem: b64uEncode(userXwingKp.publicKey),
          pub_user_sign: b64uEncode(userEdPub),
          wrapped_user_keys: b64uEncode(wrappedUser),
          family_keys: [
            {
              family_id: familyId,
              key_epoch: 1,
              strict_tno: false,
              recovery_escrow_active: false,
              wrapped_vk: b64uEncode(wrappedVk64),
              signature: pipeSig,
              pub_vault: b64uEncode(validPvKp.publicKey),
            } as unknown as NonNullable<Parameters<typeof unlockFromVaultKeys>[0]["family_keys"]>[number],
          ],
          demo_bundles: [],
          vault_epoch: epoch as unknown as Record<string, string | number>,
        },
        new Uint8Array(muk),
      ),
    ).toBe(1);

    const tier1 = await getUnlockedTier1ForEscrow(familyId);
    expect(tier1).not.toBeNull();
    expect(tier1!.dkStandard).toEqual(dkStandard);
    expect(tier1!.privVaultSeed).toEqual(pvSeed);

    // 5. Expired epoch resilience: storeVaultBundles with expired epoch keeps bundles & sets epoch=null,
    // and prepareVaultRequestHeaders returns {} instead of throwing!
    await clearVaultCustody();
    const expiredEpoch = await makeSignedEpoch(0x41, {
      issuedAt: now - 7200,
      expiresAt: now - 3600,
    });
    await storeVaultBundles(
      [
        {
          familyId,
          keyEpoch: 1,
          dkStandard,
          privVaultSeed: pvSeed,
        },
      ],
      expiredEpoch,
    );
    expect(await hasVaultBundle(familyId)).toBe(true);
    expect(
      await prepareVaultRequestHeaders({
        path: `/families/${familyId}/members`,
        method: "GET",
        bearerToken: "tok",
      }),
    ).toEqual({});

    // Installing a fresh epoch then allows sealing grants, and rejects >1h rollback:
    const freshEpoch = await makeSignedEpoch(0x41, {
      issuedAt: now,
      expiresAt: now + 3600,
    });
    await cacheVaultEpoch(freshEpoch);
    const headersAfterRefresh = await prepareVaultRequestHeaders({
      path: `/families/${familyId}/members`,
      method: "GET",
      bearerToken: "tok",
    });
    expect(headersAfterRefresh["X-Vault-Grant"]).toBeTruthy();

    // Clock skew clamp [-900, 900]:
    expect(updateVaultClockSkew(new Date((now + 120) * 1000).toUTCString())).toBeGreaterThanOrEqual(
      118,
    );
    expect(updateVaultClockSkew(new Date((now + 5000) * 1000).toUTCString())).toBe(0);

    // Rollback check (`epoch.issued_at + 3600 < currentEpoch.issued_at`):
    const futureEpoch = await makeSignedEpoch(0x41, {
      issuedAt: now + 200,
      expiresAt: now + 3800,
    });
    await cacheVaultEpoch(futureEpoch);
    const rolledBack = await makeSignedEpoch(0x41, {
      issuedAt: now - 3500, // now - 3500 + 3600 = now + 100 < now + 200, yet still within validity window if expiresAt = now + 100
      expiresAt: now + 100,
    });
    await expect(cacheVaultEpoch(rolledBack)).rejects.toThrow(/rollback/);
  });

  it("falls back cleanly to main-thread fallbackBundles when SharedWorker times out or fires onerror", async () => {
    vi.useFakeTimers();
    const epoch = await makeSignedEpoch();
    const familyId = "33333333-4444-5555-6666-777777777777";
    const dkStandard = new Uint8Array(32).fill(0x51);
    const pvSeed = new Uint8Array(32).fill(0x52);

    // Mock a SharedWorker whose port hangs and never responds:
    class HangingSharedWorker {
      onerror: ((ev: Event) => void) | null = null;
      port = {
        onmessage: null as ((ev: MessageEvent) => void) | null,
        onmessageerror: null as ((ev: MessageEvent) => void) | null,
        start: () => {},
        postMessage: () => {
          /* never replies */
        },
      };
    }
    vi.stubGlobal("SharedWorker", HangingSharedWorker);

    const storePromise = storeVaultBundles(
      [{ familyId, keyEpoch: 1, dkStandard, privVaultSeed: pvSeed }],
      epoch,
    );
    await vi.advanceTimersByTimeAsync(3_100);
    await storePromise;

    // Subsequent calls bypass the dead SharedWorker in 0ms and use main-thread fallbackBundles:
    expect(await hasVaultBundle(familyId)).toBe(true);
    const grant = await vaultGrantHeaderForRequest(
      `/families/${familyId}/members`,
      "GET",
      "bearer-after-timeout",
    );
    expect(grant).toBeTruthy();
  });

  it("enforces C3 TOFU fingerprint confirmation, hosted pin verification, and pinned recovery key checks", async () => {
    const epochA = await makeSignedEpoch(0x41);
    const epochB = await makeSignedEpoch(0x99);
    const pubRecA = xwingKeygenDerand(new Uint8Array(32).fill(0x21)).publicKey;
    const pubRecB = xwingKeygenDerand(new Uint8Array(32).fill(0x22)).publicKey;

    // 1. Custom host refuses when user cancels fingerprint confirmation (persists nothing):
    const rejectHandler = vi.fn().mockResolvedValue(false);
    setServerKeyConfirmHandler(rejectHandler);
    await expect(
      ensureServerKeysPinned({
        epoch: epochA,
        pubRecovery: pubRecA,
        origin: "https://selfhost.example.test",
        requireConfirmation: true,
      }),
    ).rejects.toThrow(/not confirmed/);
    expect(rejectHandler).toHaveBeenCalledTimes(1);
    expect(rejectHandler.mock.calls[0][0].fingerprint).toMatch(
      /^[A-Z2-7]{4}(-[A-Z2-7]{4}){7}$/,
    );
    expect(readStoredServerPin("https://selfhost.example.test")).toBeNull();

    // 2. Accepting confirmation persists {issuer_pk, recovery_sha256} keyed by origin and does not re-prompt:
    const acceptHandler = vi.fn().mockResolvedValue(true);
    setServerKeyConfirmHandler(acceptHandler);
    const pinned = await ensureServerKeysPinned({
      epoch: epochA,
      pubRecovery: pubRecA,
      origin: "https://selfhost.example.test",
      requireConfirmation: true,
    });
    expect(acceptHandler).toHaveBeenCalledTimes(1);
    expect(readStoredServerPin("https://selfhost.example.test")).toEqual({
      issuer_pk: epochA.issuer_public_key,
      recovery_sha256: pinned.recoverySha256,
    });
    await ensureServerKeysPinned({
      epoch: epochA,
      pubRecovery: pubRecA,
      origin: "https://selfhost.example.test",
      requireConfirmation: true,
    });
    expect(acceptHandler).toHaveBeenCalledTimes(1);

    // 3. Recovery key hash verification accepts pinned key and rejects swapped key:
    await verifyPinnedRecoveryKey(pubRecA, "https://selfhost.example.test");
    await expect(
      verifyPinnedRecoveryKey(pubRecB, "https://selfhost.example.test"),
    ).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);

    // 4. Populated hosted pin verifies without prompting and hard-refuses mismatch:
    setServerKeyConfirmHandler(rejectHandler);
    const hostedPins = {
      "hosted.example.org": {
        issuer_ed25519_b64u: epochA.issuer_public_key,
        recovery_xwing_sha256_hex: pinned.recoverySha256,
      },
    };
    await ensureServerKeysPinned({
      epoch: epochA,
      pubRecovery: pubRecA,
      origin: "https://hosted.example.org",
      hostedPinsOverride: hostedPins,
      requireConfirmation: true,
    });
    await expect(
      ensureServerKeysPinned({
        epoch: epochB,
        pubRecovery: pubRecA,
        origin: "https://hosted.example.org",
        hostedPinsOverride: hostedPins,
        requireConfirmation: true,
      }),
    ).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
    await expect(
      ensureServerKeysPinned({
        epoch: epochA,
        pubRecovery: pubRecB,
        origin: "https://hosted.example.org",
        hostedPinsOverride: hostedPins,
        requireConfirmation: true,
      }),
    ).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
  });

  it("never silently accepts a first-seen server key when no prompt is installed (the default requires confirmation)", async () => {
    setServerKeyConfirmHandler(null);
    const epoch = await makeSignedEpoch(0x52);
    const pubRec = xwingKeygenDerand(new Uint8Array(32).fill(0x23)).publicKey;
    const origin = "https://first-seen.example.test";
    await expect(ensureServerKeysPinned({ epoch, pubRecovery: pubRec, origin })).rejects.toThrow(/confirmation is required/);
    expect(readStoredServerPin(origin)).toBeNull();
    // A pin stored without a recovery hash gains one only through confirmation too.
    localStorage.setItem(serverPinStorageKey(origin), JSON.stringify({ issuer_pk: epoch.issuer_public_key, recovery_sha256: null }));
    await expect(ensureServerKeysPinned({ epoch, pubRecovery: pubRec, origin })).rejects.toThrow(/confirmation is required/);
    expect(readStoredServerPin(origin)?.recovery_sha256).toBeNull();
    // A CHANGED key is refused outright, prompt or not.
    setServerKeyConfirmHandler(() => true);
    const other = await makeSignedEpoch(0x53);
    await expect(ensureServerKeysPinned({ epoch: other, origin })).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
  });

  it("tells the server-key prompt why it is shown: first use, or a recovery key added since (Decision D)", async () => {
    const epoch = await makeSignedEpoch(0x57);
    const pubRec = xwingKeygenDerand(new Uint8Array(32).fill(0x27)).publicKey;
    const origin = "https://reason.example.test";
    const confirm = vi.fn().mockResolvedValue(true);
    setServerKeyConfirmHandler(confirm);
    await ensureServerKeysPinned({ epoch, origin, requireConfirmation: true });
    expect(confirm.mock.calls[0][0].reason).toBe("first_use");
    // The host was confirmed with no recovery key; one appears later.
    await ensureServerKeysPinned({ epoch, pubRecovery: pubRec, origin, requireConfirmation: true });
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(confirm.mock.calls[1][0].reason).toBe("recovery_key_added");

    const host = "https://app.example.test";
    expect(serverKeyPromptCopy("first_use", host)).toEqual({
      title: outwardFixture.copy.server_key_prompt.title,
      body: outwardFixture.copy.server_key_prompt.first_use.replace("{origin}", host),
    });
    expect(serverKeyPromptCopy("recovery_key_added", host).body).toBe(
      outwardFixture.copy.server_key_prompt.recovery_key_added.replace("{origin}", host),
    );
    // No reason (an older caller) reads as first use.
    expect(serverKeyPromptCopy(undefined, host)).toEqual(serverKeyPromptCopy("first_use", host));
  });

  it("refuses a confirmed first-use key that a concurrent confirmation has since pinned differently", async () => {
    const origin = "https://concurrent.example.test";
    const epochA = await makeSignedEpoch(0x61);
    const epochB = await makeSignedEpoch(0x62);
    // Both prompts are open at once; their answers arrive later, A's first.
    const answers: Array<(ok: boolean) => void> = [];
    setServerKeyConfirmHandler(() => new Promise<boolean>((resolve) => answers.push(resolve)));
    const a = ensureServerKeysPinned({ epoch: epochA, origin });
    const b = ensureServerKeysPinned({ epoch: epochB, origin });
    await vi.waitFor(() => expect(answers).toHaveLength(2));
    answers[0](true);
    await a;
    answers[1](true);
    await expect(b).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
    expect(readStoredServerPin(origin)?.issuer_pk).toBe(epochA.issuer_public_key);
  });

  it("emits 130B RFC 9807 0x02 opaque_record and 173B 0x04 Argon2id recovery_wrapped on registration", async () => {
    const familyId = "11111111-2222-3333-4444-555555555555";
    const userId = "99999999-8888-7777-6666-555555555555";
    const password = "correct-horse-battery-staple";
    const email = "Patient@Example.COM";

    const { blindScalar, blindedElementB64 } = await prepareOpaqueRegistration(password);
    const oprfKey = new Uint8Array(32).fill(0x33);
    const evaluated = p256_oprf.oprf.blindEvaluate(oprfKey, b64uDecode(blindedElementB64));
    const serverStaticPub = p256.getPublicKey(new Uint8Array(32).fill(0x44), true);

    const { finishIn, bundle, recoveryPhrase } = await buildOpaqueRegistrationFinish({
      password,
      email,
      blindScalar,
      startOut: {
        ceremony_id: "cer-test-1",
        evaluated_element: b64uEncode(evaluated),
        server_public_key: b64uEncode(serverStaticPub),
        user_id: userId,
        family_id: familyId,
        verification_required: false,
        pub_recovery: null,
        recovery_escrow_enabled: false,
      },
      strictTno: true,
    });

    const recordBytes = b64uDecode(finishIn.opaque_record);
    expect(recordBytes.length).toBe(OPAQUE_RECORD_LEN);
    expect(recordBytes[0]).toBe(OPAQUE_RECORD_VERSION);

    const recWrappedBytes = b64uDecode(finishIn.recovery_wrapped);
    expect(recWrappedBytes.length).toBe(RECOVERY_WRAP_V4_BLOB_LEN);
    expect(recWrappedBytes[0]).toBe(RECOVERY_WRAP_V4_VERSION);

    const unwrapped128 = await unwrapVaultFromRecoveryKey({
      recoveryKey: recoveryPhrase,
      familyId,
      wrapped: recWrappedBytes,
    });
    const expected128 = concatBytes(
      bundle.dkStandard,
      bundle.privVaultSeed!,
      bundle.dkPrivate!,
      bundle.privVaultPrivateSeed!,
    );
    expect(bytesToHex(unwrapped128)).toBe(bytesToHex(expected128));

    // the sign-up carries the commitments of the keys it just made, for both slots.
    expect(finishIn.kc_std).toBe(b64uEncode(await commitStandard(bundle.dkStandard, familyId, 1)));
    expect(finishIn.kc_priv).toBe(b64uEncode(await commitPrivate(bundle.dkPrivate!, familyId, 1)));
  });

  it("seals minimal X-Vault-Grant with flags === 0x00 (ONLY dk_standard) by default and scopes optional keys per request", async () => {
    const epochSeed = new Uint8Array(32).fill(0x42);
    const epochKp = xwingKeygenDerand(epochSeed);
    const epoch = await makeSignedEpoch(0x41);
    const familyId = "11111111-2222-3333-4444-555555555555";
    const dkStandard = new Uint8Array(32).fill(0x11);
    const dkPrivate = new Uint8Array(32).fill(0x22);
    const privVaultSeed = new Uint8Array(32).fill(0x33);
    const privVaultPrivateSeed = new Uint8Array(32).fill(0x44);

    await storeVaultBundles(
      [
        {
          familyId,
          keyEpoch: 1,
          dkStandard,
          dkPrivate,
          privVaultSeed,
          privVaultPrivateSeed,
        },
      ],
      epoch,
    );

    const openGrantPlaintext = async (
      headerVal: string,
      method: string,
      path: string,
      bearerToken: string,
    ): Promise<{ flags: number; keysBytes: Uint8Array }> => {
      const raw = b64uDecode(headerVal);
      expect(raw[0]).toBe(1);
      const kidLen = utf8Bytes(epoch.kid).length;
      const tsBytes = raw.subarray(1 + kidLen, 1 + kidLen + 8);
      const kemStart = 1 + kidLen + 8;
      const kemCt = raw.subarray(kemStart, kemStart + 1120);
      const nonce = raw.subarray(kemStart + 1120, kemStart + 1120 + 12);
      const ct = raw.subarray(kemStart + 1120 + 12);
      const ss = xwingDecaps(kemCt, epochKp);
      const tokenHash = await sha256(utf8Bytes(bearerToken));
      const cleanPath = path.split("?")[0];
      const aad = concatBytes(
        utf8Bytes("dm-vault-grant-v1|"),
        utf8Bytes(epoch.kid),
        tsBytes,
        tokenHash,
        utf8Bytes(`|${method.toUpperCase()}|${cleanPath}`),
      );
      const hkdfBase = await crypto.subtle.importKey(
        "raw",
        new Uint8Array(ss).buffer,
        "HKDF",
        false,
        ["deriveKey"],
      );
      const aeadKey = await crypto.subtle.deriveKey(
        {
          name: "HKDF",
          hash: "SHA-256",
          salt: new Uint8Array(0),
          info: new Uint8Array(concatBytes(utf8Bytes("dm-grant-aead-v1|"), aad)).buffer,
        },
        hkdfBase,
        { name: "AES-GCM", length: 256 },
        false,
        ["decrypt"],
      );
      const pt = new Uint8Array(
        await crypto.subtle.decrypt(
          {
            name: "AES-GCM",
            iv: new Uint8Array(nonce).buffer,
            additionalData: new Uint8Array(aad).buffer,
          },
          aeadKey,
          new Uint8Array(ct).buffer,
        ),
      );
      // Header is version(1) + familyId(16) + keyEpoch(2) + flags(1) = 20 bytes
      return { flags: pt[19], keysBytes: pt.subarray(20) };
    };

    const path = `/families/${familyId}/members`;
    const token = "bearer-grant-test";

    // Default: ONLY dk_standard (flags === 0x00, 32 bytes of key material):
    const defaultGrant = await vaultGrantHeaderForRequest(path, "GET", token);
    expect(defaultGrant).toBeTruthy();
    const openedDefault = await openGrantPlaintext(defaultGrant!, "GET", path, token);
    expect(openedDefault.flags).toBe(0x00);
    expect(openedDefault.keysBytes.length).toBe(32);
    expect(bytesToHex(openedDefault.keysBytes)).toBe(bytesToHex(dkStandard));

    // includePrivate: dk_standard + dk_private (flags === 0x01, 64 bytes):
    const privGrant = await vaultGrantHeaderForRequest(path, "GET", token, null, {
      includePrivate: true,
    });
    expect(privGrant).toBeTruthy();
    const openedPriv = await openGrantPlaintext(privGrant!, "GET", path, token);
    expect(openedPriv.flags).toBe(0x01);
    expect(openedPriv.keysBytes.length).toBe(64);
    expect(bytesToHex(openedPriv.keysBytes)).toBe(bytesToHex(concatBytes(dkStandard, dkPrivate)));

    // includeBlindSeeds alone: dk_standard + the standard ingest seed. The PRIVATE ingest seed
    // (flags & 0x04) never rides without the private key (this assertion used to pin the
    // opposite: 0x04 set and 96 bytes).
    const seedsGrant = await vaultGrantHeaderForRequest(path, "GET", token, null, {
      includeBlindSeeds: true,
    });
    expect(seedsGrant).toBeTruthy();
    const openedSeeds = await openGrantPlaintext(seedsGrant!, "GET", path, token);
    expect(openedSeeds.flags).toBe(0x02);
    expect(openedSeeds.keysBytes.length).toBe(64);
    expect(bytesToHex(openedSeeds.keysBytes)).toBe(
      bytesToHex(concatBytes(dkStandard, privVaultSeed)),
    );

    // Both asked for: the private key AND both seeds.
    const bothGrant = await vaultGrantHeaderForRequest(path, "GET", token, null, {
      includePrivate: true,
      includeBlindSeeds: true,
    });
    const openedBoth = await openGrantPlaintext(bothGrant!, "GET", path, token);
    expect(openedBoth.flags).toBe(0x07);
    expect(bytesToHex(openedBoth.keysBytes)).toBe(
      bytesToHex(concatBytes(dkStandard, dkPrivate, privVaultSeed, privVaultPrivateSeed)),
    );

    // After a 72-hour recovery the device holds the standard key alone, and says so.
    await clearVaultCustody();
    await storeVaultBundles([{ familyId, keyEpoch: 1, dkStandard }], epoch);
    const without = await vaultGrantHeaderForRequest(path, "GET", token, null, { includePrivate: true });
    const openedWithout = await openGrantPlaintext(without!, "GET", path, token);
    expect(openedWithout.flags).toBe(0x08);
    expect(bytesToHex(openedWithout.keysBytes)).toBe(bytesToHex(dkStandard));
  });

  it("accepts a backup issuer or recovery pin, and refuses every recovery key for a pinned host that names none", async () => {
    const epochA = await makeSignedEpoch(0x41);
    const epochB = await makeSignedEpoch(0x99);
    const epochC = await makeSignedEpoch(0x55);
    const pubRecA = xwingKeygenDerand(new Uint8Array(32).fill(0x11)).publicKey;
    const pubRecB = xwingKeygenDerand(new Uint8Array(32).fill(0x22)).publicKey;
    const pubRecC = xwingKeygenDerand(new Uint8Array(32).fill(0x33)).publicKey;
    const hashA = bytesToHex(await sha256(pubRecA));
    const hashB = bytesToHex(await sha256(pubRecB));
    const origin = "https://hosted.example.org";
    const confirm = vi.fn().mockResolvedValue(true);
    setServerKeyConfirmHandler(confirm);

    // Primary OR any backup is accepted, for the issuer key and for the recovery key.
    const rotating = {
      "hosted.example.org": {
        issuer_ed25519_b64u: epochA.issuer_public_key,
        recovery_xwing_sha256_hex: hashA,
        issuer_ed25519_backup_b64u: [epochB.issuer_public_key],
        recovery_xwing_sha256_backup_hex: [hashB.toUpperCase()],
      },
    };
    for (const [epoch, pubRecovery] of [[epochA, pubRecA], [epochB, pubRecB], [epochB, pubRecA]] as const) {
      await ensureServerKeysPinned({ epoch, pubRecovery, origin, hostedPinsOverride: rotating, requireConfirmation: true });
    }
    await verifyPinnedRecoveryKey(pubRecA, origin, rotating);
    await verifyPinnedRecoveryKey(pubRecB, origin, rotating);
    await expect(verifyPinnedRecoveryKey(pubRecC, origin, rotating)).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
    await expect(
      ensureServerKeysPinned({ epoch: epochC, origin, hostedPinsOverride: rotating, requireConfirmation: true }),
    ).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
    await expect(
      ensureServerKeysPinned({ epoch: epochA, pubRecovery: pubRecC, origin, hostedPinsOverride: rotating }),
    ).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);

    // A host pinned by a BACKUP issuer key alone is still a pinned host (no first-use prompt).
    const backupOnly = {
      "hosted.example.org": {
        issuer_ed25519_b64u: null,
        recovery_xwing_sha256_hex: null,
        issuer_ed25519_backup_b64u: [epochB.issuer_public_key],
        recovery_xwing_sha256_backup_hex: [],
      },
    };
    const issuerOnly = await ensureServerKeysPinned({
      epoch: epochB, pubRecovery: pubRecA, origin, hostedPinsOverride: backupOnly, requireConfirmation: true,
    });
    // The offered recovery key is not authenticated, and nothing may be sealed to it. This used
    // to accept ANY recovery key for such a host.
    expect(issuerOnly.recoverySha256).toBeNull();
    await expect(verifyPinnedRecoveryKey(pubRecA, origin, backupOnly)).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
    await expect(
      ensureServerKeysPinned({ epoch: epochA, origin, hostedPinsOverride: backupOnly, requireConfirmation: true }),
    ).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
    expect(confirm).not.toHaveBeenCalled();
    expect(readStoredServerPin(origin)).toBeNull();

    // A host with no entry (or an entry naming no issuer) keeps first-use confirmation.
    const empty = { "hosted.example.org": { issuer_ed25519_b64u: null, recovery_xwing_sha256_hex: null, issuer_ed25519_backup_b64u: [], recovery_xwing_sha256_backup_hex: [] } };
    await ensureServerKeysPinned({ epoch: epochA, pubRecovery: pubRecA, origin, hostedPinsOverride: empty, requireConfirmation: true });
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(readStoredServerPin(origin)).toEqual({ issuer_pk: epochA.issuer_public_key, recovery_sha256: hashA });
  });

  it("holds the pending second-factor key across its own round's session boundary, for five minutes in all", async () => {
    vi.useFakeTimers();
    const boundary = () => {
      // What every sign-in POST (the second-factor round included) raises before it is sent.
      window.dispatchEvent(new CustomEvent("dm-browser-boundary", { detail: false }));
      window.dispatchEvent(new Event("dm-local-phi-cleared"));
    };
    stashPendingTwofaMuk(new Uint8Array(32).fill(0x3c), "ch-1");

    // A wrong code: the round fails, and the key is still there for the retry.
    await expect(
      withPendingTwofaMuk("ch-1", async () => { boundary(); throw new Error("wrong code"); }),
    ).rejects.toThrow("wrong code");

    // The retry is accepted four minutes in; the key comes back intact.
    await vi.advanceTimersByTimeAsync(4 * 60_000);
    const ok = await withPendingTwofaMuk("ch-1", async () => { boundary(); return "verified"; });
    expect(ok.result).toBe("verified");
    expect(ok.lapsed).toBe(false);
    expect(Array.from(ok.muk!).every((b) => b === 0x3c)).toBe(true);

    // A failed round never extends the five minutes: re-stashed at 4:00, gone at 5:00.
    stashPendingTwofaMuk(new Uint8Array(32).fill(0x3d), "ch-2");
    await vi.advanceTimersByTimeAsync(4 * 60_000);
    await expect(withPendingTwofaMuk("ch-2", async () => { throw new Error("wrong code"); })).rejects.toThrow();
    await vi.advanceTimersByTimeAsync(60_000 + 1);
    const late = await withPendingTwofaMuk("ch-2", async () => "verified");
    expect(late).toEqual({ result: "verified", muk: null, lapsed: true });

    // A challenge that never had a key (a passkey sign-in asking for a code) is not "lapsed".
    expect(await withPendingTwofaMuk("ch-none", async () => "verified")).toEqual({
      result: "verified", muk: null, lapsed: false,
    });

    // Outside a round, a boundary still destroys a pending key.
    stashPendingTwofaMuk(new Uint8Array(32).fill(0x3e), "ch-3");
    boundary();
    expect(consumePendingTwofaMuk("ch-3")).toBeNull();
  });

  it("marks a session the OPAQUE flow opened, so its own journal is sealed or refused with no key in memory", async () => {
    const userId = "99999999-8888-7777-6666-555555555555";
    // No pin, no epoch, no key: the old rule let this prose leave as plain text.
    expect(isTnoCustodyActive()).toBe(false);
    expect(await mustSealOwnJournal(userId)).toBe(false);

    markOpaqueSession(userId.toUpperCase());
    expect(isOpaqueSession(userId)).toBe(true);
    expect(isOpaqueSession("11111111-2222-3333-4444-555555555555")).toBe(false);
    expect(await mustSealOwnJournal(userId)).toBe(true);
    await expect(
      requireClientJournalCiphertext(userId, "2026-12-01", "Never in plain text."),
    ).rejects.toMatchObject({ status: 428, nothingSent: true, message: "Unlock your vault before saving private diary notes." });

    // The session ending removes the mark.
    window.dispatchEvent(new CustomEvent("dm-browser-boundary", { detail: true }));
    expect(isOpaqueSession(userId)).toBe(false);
    expect(await mustSealOwnJournal(userId)).toBe(false);
  });
});

describe("resealStaleRecoveryCopies", () => {
  const userId = "99999999-8888-7777-6666-555555555555";
  const unlocked = "11111111-2222-3333-4444-555555555555";
  const locked = "22222222-3333-4444-5555-666666666666";
  const fresh = "33333333-4444-5555-6666-777777777777";
  const pubRecovery = xwingKeygenDerand(new Uint8Array(32).fill(0x21)).publicKey;
  const vaultKeys = {
    user_id: userId,
    has_secret_key: false,
    vault_epoch: {},
    family_keys: [
      { family_id: unlocked, recovery_escrow_stale: true },
      { family_id: locked, recovery_escrow_stale: true },
      { family_id: fresh, recovery_escrow_stale: false },
    ],
  } as never;

  beforeEach(async () => {
    setServerKeyConfirmHandler(() => true);
    const epoch = await makeSignedEpoch(0x41);
    await ensureServerKeysPinned({ epoch, pubRecovery, requireConfirmation: true });
    for (const familyId of [unlocked, fresh]) {
      await storeVaultBundles(
        [
          {
            familyId,
            keyEpoch: 1,
            dkStandard: new Uint8Array(32).fill(0x11),
            dkPrivate: null,
            privVaultSeed: new Uint8Array(32).fill(0x33),
            privVaultPrivateSeed: null,
          },
        ],
        epoch,
      );
    }
  });

  afterEach(async () => {
    setServerKeyConfirmHandler(null);
    await clearVaultCustody();
    localStorage.clear();
  });

  it("seals each out-of-date copy this browser holds under the current address, and only those", async () => {
    const send = vi.fn().mockResolvedValue({});
    const resealed = await resealStaleRecoveryCopies({
      vaultKeys,
      email: async () => "after@example.com",
      pubRecovery: async () => b64uEncode(pubRecovery),
      send,
    });
    expect(resealed).toBe(1);
    expect(send).toHaveBeenCalledTimes(1);
    const body = send.mock.calls[0][0];
    expect(body.family_id).toBe(unlocked);
    // A whole X-Wing v4 escrow copy, which the server checks with the recovery service.
    expect(b64uDecode(body.recovery_hsm_wrapped)).toHaveLength(1286);
  });

  it("sends nothing for a recovery key that is not the pinned one", async () => {
    const send = vi.fn();
    const other = xwingKeygenDerand(new Uint8Array(32).fill(0x22)).publicKey;
    const resealed = await resealStaleRecoveryCopies({
      vaultKeys,
      email: async () => "after@example.com",
      pubRecovery: async () => b64uEncode(other),
      send,
    });
    expect(resealed).toBe(0);
    expect(send).not.toHaveBeenCalled();
  });

  it("asks for nothing when no copy is out of date", async () => {
    const pub = vi.fn();
    const resealed = await resealStaleRecoveryCopies({
      vaultKeys: { user_id: userId, family_keys: [{ family_id: fresh }] } as never,
      email: async () => "after@example.com",
      pubRecovery: pub,
      send: vi.fn(),
    });
    expect(resealed).toBe(0);
    expect(pub).not.toHaveBeenCalled();
  });
});

describe("holdsPasswordNeverSentEvidence and hosted pin entries", () => {
  const origin = "https://hosted.example.org";
  const empty = {
    issuer_ed25519_b64u: null,
    recovery_xwing_sha256_hex: null,
    issuer_ed25519_backup_b64u: [],
    recovery_xwing_sha256_backup_hex: [],
  };

  beforeEach(() => localStorage.clear());

  // Regression: a hosted origin with placeholder pins never falls back to the password-sending
  // login. Counting only populated entries let a fresh browser on a hosted origin be downgraded
  // to sending its password whenever the server claimed to be password-era.
  it("counts a placeholder entry with no issuer key", async () => {
    const { holdsPasswordNeverSentEvidence } = await import("./vaultCustody");
    expect(
      holdsPasswordNeverSentEvidence(origin, { "hosted.example.org": empty } as never),
    ).toBe(true);
  });

  it("counts the shipped table's hosted origins whatever their pin values", async () => {
    const { holdsPasswordNeverSentEvidence } = await import("./vaultCustody");
    const shipped = Object.keys(tnoPinsJson.hosts);
    expect(shipped.length).toBeGreaterThan(0);
    for (const host of shipped) expect(holdsPasswordNeverSentEvidence(`https://${host}`)).toBe(true);
  });

  it("does not count an origin with no hosted entry and nothing stored", async () => {
    const { holdsPasswordNeverSentEvidence } = await import("./vaultCustody");
    expect(holdsPasswordNeverSentEvidence("https://health.example.org", {} as never)).toBe(false);
  });

  it("counts an entry that names an issuer key", async () => {
    const { holdsPasswordNeverSentEvidence } = await import("./vaultCustody");
    expect(
      holdsPasswordNeverSentEvidence(origin, {
        "hosted.example.org": { ...empty, issuer_ed25519_b64u: "AAAA" },
      } as never),
    ).toBe(true);
  });
});
