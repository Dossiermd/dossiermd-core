import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { p256, p256_oprf } from "@noble/curves/nist.js";
import { expand as hkdfExpand, extract as hkdfExtract } from "@noble/hashes/hkdf.js";
import { hmac } from "@noble/hashes/hmac.js";
import { sha256 as nobleSha256 } from "@noble/hashes/sha2.js";
import { describe, expect, it } from "vitest";
import {
  OPAQUE_CONTEXT,
  OPAQUE_KE1_LEN,
  OPAQUE_KE2_LEN,
  OPAQUE_KE3_LEN,
  OPAQUE_RECORD_LEN,
  OPAQUE_RECORD_VERSION,
  OPAQUE_SERVER_IDENTITY,
  RECOVERY_ESCROW_V4_BLOB_LEN,
  RECOVERY_WRAP_V4_BLOB_LEN,
  RECOVERY_WRAP_V4_VERSION,
  b64uDecode,
  b64uEncode,
  bytesToHex,
  bytesToUtf8,
  computeBlindIndex,
  concatBytes,
  decapsulateBatchDek,
  decryptEnvelopeV21,
  decryptEnvelopeV3,
  fieldContext,
  decryptJournalProse,
  deriveFallbackVkJournal,
  ed25519PublicKeyFromSeed,
  ed25519Sign,
  ed25519Verify,
  encryptJournalProse,
  generateClientSecretKey,
  hexToBytes,
  normalizeClientSecretKey,
  normalizeRecoveryKey,
  opaqueClientFinishLogin,
  opaqueClientFinishRegistration,
  opaqueClientStartLogin,
  oprfBlind,
  recoveryContactHash,
  sealTier1ToRecovery,
  sealVaultGrant,
  serverKeyFingerprint,
  sha256,
  unwrapUserPrivateBundle,
  unwrapVaultFromRecoveryKey,
  unwrapVkJournal,
  utf8Bytes,
  verifyGrantEpoch,
  wrapUserPrivateBundle,
  wrapVaultToRecoveryKey,
  wrapVkJournal,
  xwingDecaps,
  xwingEncaps,
  xwingEncapsDerand,
  xwingKeygen,
  xwingKeygenDerand,
  type OpaqueKsf,
} from "./tnoCrypto";

const vectors = JSON.parse(
  readFileSync(resolve(__dirname, "../../../tests/fixtures/tno_crypto_vectors_v1.json"), "utf8"),
);

describe("tnoCrypto cross-platform twin parity (tno_crypto_vectors_v1.json)", () => {
  it("matches X-Wing ML-KEM-768 + X25519 golden vectors byte-for-byte", () => {
    const xw = vectors.xwing;
    const kp = xwingKeygenDerand(hexToBytes(xw.seed));
    expect(bytesToHex(kp.publicKey)).toBe(xw.public_key);

    const { ciphertext, sharedSecret } = xwingEncapsDerand(kp.publicKey, hexToBytes(xw.eseed));
    expect(bytesToHex(ciphertext)).toBe(xw.ciphertext);
    expect(bytesToHex(sharedSecret)).toBe(xw.shared_secret);
    expect(bytesToHex(xwingDecaps(ciphertext, kp))).toBe(xw.shared_secret);
    expect(bytesToHex(xwingDecaps(ciphertext, hexToBytes(xw.seed)))).toBe(xw.shared_secret);

    // Implicit rejection on bit-flip
    const tampered = new Uint8Array(ciphertext);
    tampered[0] ^= 1;
    expect(bytesToHex(xwingDecaps(tampered, kp))).not.toBe(xw.shared_secret);
  });

  it("runs RFC 9807 OPAQUE-P256-SHA256 (identity + Argon2id, NFKC equivalence, 3DH, user bundle wrap)", async () => {
    const op = vectors.opaque;
    const xw = vectors.xwing;

    // RFC 9807 server simulator for self-contained end-to-end verification:
    const u16be = (n: number) => new Uint8Array([(n >>> 8) & 0xff, n & 0xff]);
    const expandLabel = (
      secret: Uint8Array,
      label: string,
      ctx: Uint8Array,
      length: number,
    ): Uint8Array => {
      const full = utf8Bytes(`OPAQUE-${label}`);
      return hkdfExpand(
        nobleSha256,
        secret,
        concatBytes(u16be(length), new Uint8Array([full.length]), full, new Uint8Array([ctx.length]), ctx),
        length,
      );
    };
    const runServerKe2 = (params: {
      oprfKey: Uint8Array;
      serverStaticPriv: Uint8Array;
      serverStaticPub: Uint8Array;
      record: Uint8Array;
      ke1: Uint8Array;
      clientIdentity: Uint8Array;
      serverIdentity: Uint8Array;
      context: Uint8Array;
      maskingNonce: Uint8Array;
      serverNonce: Uint8Array;
      serverEphPriv: Uint8Array;
    }) => {
      expect(params.record.length).toBe(OPAQUE_RECORD_LEN);
      expect(params.record[0]).toBe(OPAQUE_RECORD_VERSION);
      expect(params.ke1.length).toBe(OPAQUE_KE1_LEN);

      const clientStaticPub = params.record.subarray(1, 34);
      const maskingKey = params.record.subarray(34, 66);
      const envelope = params.record.subarray(66, 130);
      const blinded = params.ke1.subarray(0, 33);
      const clientEphPub = params.ke1.subarray(65, 98);

      const evaluated = p256_oprf.oprf.blindEvaluate(params.oprfKey, blinded);
      const pad = hkdfExpand(
        nobleSha256,
        maskingKey,
        concatBytes(params.maskingNonce, utf8Bytes("CredentialResponsePad")),
        97,
      );
      const clearResp = concatBytes(params.serverStaticPub, envelope);
      const maskedResp = new Uint8Array(97);
      for (let i = 0; i < 97; i++) maskedResp[i] = clearResp[i] ^ pad[i];

      const serverEphPub = p256.getPublicKey(params.serverEphPriv, true);
      const ke2WithoutMac = concatBytes(
        evaluated,
        params.maskingNonce,
        maskedResp,
        params.serverNonce,
        serverEphPub,
      );
      expect(ke2WithoutMac.length).toBe(227);

      const dh1 = p256.getSharedSecret(params.serverEphPriv, clientEphPub, true).subarray(1, 33);
      const dh2 = p256.getSharedSecret(params.serverStaticPriv, clientEphPub, true).subarray(1, 33);
      const dh3 = p256.getSharedSecret(params.serverEphPriv, clientStaticPub, true).subarray(1, 33);
      const preamble = concatBytes(
        utf8Bytes("OPAQUEv1-"),
        u16be(params.context.length),
        params.context,
        u16be(params.clientIdentity.length),
        params.clientIdentity,
        params.ke1,
        u16be(params.serverIdentity.length),
        params.serverIdentity,
        ke2WithoutMac,
      );
      const prk = hkdfExtract(nobleSha256, concatBytes(dh1, dh2, dh3), new Uint8Array(0));
      const preambleHash = nobleSha256(preamble);
      const handshakeSecret = expandLabel(prk, "HandshakeSecret", preambleHash, 32);
      const sessionKey = expandLabel(prk, "SessionKey", preambleHash, 32);
      const km2 = expandLabel(handshakeSecret, "ServerMAC", new Uint8Array(0), 32);
      const km3 = expandLabel(handshakeSecret, "ClientMAC", new Uint8Array(0), 32);
      const serverMac = hmac(nobleSha256, km2, preambleHash);
      const expectedKe3 = hmac(nobleSha256, km3, nobleSha256(concatBytes(preamble, serverMac)));
      const ke2 = concatBytes(ke2WithoutMac, serverMac);
      expect(ke2.length).toBe(OPAQUE_KE2_LEN);
      return { ke2, expectedKe3, sessionKey };
    };

    const oprfKey = hexToBytes(op.oprf_scalar);
    const serverStaticPriv = hexToBytes(op.server_static_priv);
    const serverStaticPub = p256.getPublicKey(serverStaticPriv, true);
    const maskingNonce = hexToBytes(op.masking_nonce);
    const serverNonce = hexToBytes(op.server_nonce);
    const serverEphPriv = hexToBytes(op.server_eph_priv);

    // 1. Both `identity` (RFC 9807 KAT mode) and `argon2id` (production KSF) round-trip cleanly:
    for (const ksf of ["identity", "argon2id"] as OpaqueKsf[]) {
      const secretKey = ksf === "argon2id" ? op.secret_key : null;
      const regBlind = await oprfBlind(op.password, {
        secretKey,
        detBlind: BigInt("0x" + op.reg_blind),
      });
      const regEval = p256_oprf.oprf.blindEvaluate(oprfKey, regBlind.blindedElement);
      const reg = await opaqueClientFinishRegistration({
        password: op.password,
        blindScalar: regBlind.blindScalar,
        evaluatedElement: regEval,
        serverPublicKey: serverStaticPub,
        userIdentity: op.user_identity,
        secretKey,
        ksf,
        detEnvNonce: hexToBytes(op.env_nonce),
      });
      expect(reg.registrationRecord.length).toBe(OPAQUE_RECORD_LEN);
      expect(reg.registrationRecord[0]).toBe(OPAQUE_RECORD_VERSION);

      const cState = await opaqueClientStartLogin({
        password: op.password,
        userIdentity: op.user_identity,
        secretKey,
        ksf,
        detBlind: BigInt("0x" + op.login_blind),
        detNonce: hexToBytes(op.client_nonce),
        detEphPriv: BigInt("0x" + op.client_eph_priv),
      });
      expect(cState.ke1.length).toBe(OPAQUE_KE1_LEN);

      const { ke2, expectedKe3, sessionKey } = runServerKe2({
        oprfKey,
        serverStaticPriv,
        serverStaticPub,
        record: reg.registrationRecord,
        ke1: cState.ke1,
        clientIdentity: utf8Bytes(op.user_identity.trim().toLowerCase().normalize("NFKC")),
        serverIdentity: OPAQUE_SERVER_IDENTITY,
        context: OPAQUE_CONTEXT,
        maskingNonce,
        serverNonce,
        serverEphPriv,
      });

      const finished = await opaqueClientFinishLogin(cState, ke2);
      expect(finished.ke3.length).toBe(OPAQUE_KE3_LEN);
      expect(bytesToHex(finished.ke3)).toBe(bytesToHex(expectedKe3));
      expect(bytesToHex(finished.muk)).toBe(bytesToHex(reg.muk));
      expect(bytesToHex(finished.exportKey)).toBe(bytesToHex(reg.exportKey));
      expect(bytesToHex(finished.sessionKey)).toBe(bytesToHex(sessionKey));

      // Tampering server MAC in KE2 fails authentication:
      const badMacKe2 = new Uint8Array(ke2);
      badMacKe2[badMacKe2.length - 1] ^= 0xff;
      await expect(opaqueClientFinishLogin(cState, badMacKe2)).rejects.toThrow(/server MAC/i);

      // Wrong password fails envelope authentication:
      const wrongState = await opaqueClientStartLogin({
        password: op.password + "!",
        userIdentity: op.user_identity,
        secretKey,
        ksf,
      });
      const wrongKe2 = runServerKe2({
        oprfKey,
        serverStaticPriv,
        serverStaticPub,
        record: reg.registrationRecord,
        ke1: wrongState.ke1,
        clientIdentity: utf8Bytes(op.user_identity.trim().toLowerCase().normalize("NFKC")),
        serverIdentity: OPAQUE_SERVER_IDENTITY,
        context: OPAQUE_CONTEXT,
        maskingNonce,
        serverNonce,
        serverEphPriv,
      });
      await expect(opaqueClientFinishLogin(wrongState, wrongKe2.ke2)).rejects.toThrow(
        /envelope|P-256|point/i,
      );
    }

    // 2. Unicode NFKC password equivalence (NFC "café" === NFD "cafe\u0301", full-width === ASCII):
    const nfcBlind = await oprfBlind("caf\u00e9-\uff21\uff22", {
      detBlind: BigInt("0x" + op.reg_blind),
    });
    const nfdBlind = await oprfBlind("cafe\u0301-AB", {
      detBlind: BigInt("0x" + op.reg_blind),
    });
    expect(bytesToHex(nfcBlind.blindedElement)).toBe(bytesToHex(nfdBlind.blindedElement));

    const nfcEval = p256_oprf.oprf.blindEvaluate(oprfKey, nfcBlind.blindedElement);
    const nfcReg = await opaqueClientFinishRegistration({
      password: "caf\u00e9-\uff21\uff22",
      blindScalar: nfcBlind.blindScalar,
      evaluatedElement: nfcEval,
      serverPublicKey: serverStaticPub,
      userIdentity: "Patient@Example.COM",
      ksf: "identity",
      detEnvNonce: hexToBytes(op.env_nonce),
    });
    const nfdLoginState = await opaqueClientStartLogin({
      password: "cafe\u0301-AB",
      userIdentity: "  patient@example.com ",
      ksf: "identity",
    });
    const nfdServer = runServerKe2({
      oprfKey,
      serverStaticPriv,
      serverStaticPub,
      record: nfcReg.registrationRecord,
      ke1: nfdLoginState.ke1,
      clientIdentity: utf8Bytes("patient@example.com"),
      serverIdentity: OPAQUE_SERVER_IDENTITY,
      context: OPAQUE_CONTEXT,
      maskingNonce,
      serverNonce,
      serverEphPriv,
    });
    const nfdFinished = await opaqueClientFinishLogin(nfdLoginState, nfdServer.ke2);
    expect(bytesToHex(nfdFinished.muk)).toBe(bytesToHex(nfcReg.muk));

    // 3. Assert exact cross-platform byte-for-byte parity against Python golden vectors (`opaque_rfc9807_v2`):
    for (const variant of ["identity", "argon2id"] as const) {
      const v2 = vectors.opaque_rfc9807_v2[variant];
      const v2Ksf: OpaqueKsf = v2.ksf === "identity" ? "identity" : "argon2id";
      const v2Blind = await oprfBlind(v2.password, {
        secretKey: v2.secret_key ?? null,
        detBlind: BigInt("0x" + v2.reg_blind),
      });
      expect(bytesToHex(v2Blind.blindedElement)).toBe(v2.reg_blinded);

      const v2Reg = await opaqueClientFinishRegistration({
        password: v2.password,
        blindScalar: v2Blind.blindScalar,
        evaluatedElement: hexToBytes(v2.reg_evaluated),
        serverPublicKey: hexToBytes(v2.server_static_pub),
        userIdentity: v2.user_identity,
        secretKey: v2.secret_key ?? null,
        ksf: v2Ksf,
        detEnvNonce: hexToBytes(v2.env_nonce),
      });
      expect(bytesToHex(v2Reg.registrationRecord)).toBe(v2.registration_record);
      expect(bytesToHex(v2Reg.muk)).toBe(v2.muk);

      const v2State = await opaqueClientStartLogin({
        password: v2.nfkc_equivalent_password ?? v2.password,
        userIdentity: v2.user_identity,
        secretKey: v2.secret_key ?? null,
        ksf: v2Ksf,
        detBlind: BigInt("0x" + v2.login_blind),
        detNonce: hexToBytes(v2.client_nonce),
        detEphPriv: BigInt("0x" + v2.client_eph_priv),
      });
      expect(bytesToHex(v2State.ke1)).toBe(v2.ke1);

      const v2Fin = await opaqueClientFinishLogin(v2State, hexToBytes(v2.ke2));
      expect(bytesToHex(v2Fin.ke3)).toBe(v2.ke3);
      expect(bytesToHex(v2Fin.muk)).toBe(v2.muk);
      expect(bytesToHex(v2Fin.sessionKey)).toBe(v2.session_key);

      const v2Wrapped = await wrapUserPrivateBundle({
        muk: v2Reg.muk,
        xwingSeed: hexToBytes(xw.seed),
        ed25519Seed: hexToBytes(v2.user_ed25519_seed),
        userId: v2.user_id,
        detNonce: hexToBytes(v2.user_wrap_nonce),
      });
      expect(bytesToHex(v2Wrapped)).toBe(v2.wrapped_user_bundle);
      const v2Unwrapped = await unwrapUserPrivateBundle(v2Reg.muk, v2Wrapped, v2.user_id);
      expect(bytesToHex(v2Unwrapped.xwingSeed)).toBe(xw.seed);
      expect(bytesToHex(v2Unwrapped.ed25519Seed)).toBe(v2.user_ed25519_seed);
    }
  });

  it("wraps and unwraps 128B vault bundles under 0x04 Argon2id Recovery Key (173B)", async () => {
    const familyId = "11111111-2222-3333-4444-555555555555";
    const bundle128 = new Uint8Array(128);
    for (let i = 0; i < 128; i++) bundle128[i] = i & 0xff;
    const recoveryKey = "anchor autumn beacon birch breeze canyon cedar cipher";
    const detSalt = new Uint8Array(16).fill(0x5a);
    const detNonce = new Uint8Array(12).fill(0xa5);

    const wrapped = await wrapVaultToRecoveryKey({
      recoveryKey,
      familyId,
      bundle128,
      detSalt,
      detNonce,
    });
    expect(wrapped.length).toBe(RECOVERY_WRAP_V4_BLOB_LEN);
    expect(wrapped.length).toBe(173);
    expect(wrapped[0]).toBe(RECOVERY_WRAP_V4_VERSION);

    // NFKC + case + whitespace normalization equivalence:
    expect(normalizeRecoveryKey("  ANCHOR\t\nAutumn   beacon  ")).toBe("anchor autumn beacon");
    const recovered = await unwrapVaultFromRecoveryKey({
      recoveryKey: "  ANCHOR   AUTUMN\tbeacon birch breeze canyon cedar cipher  ",
      familyId: familyId.toUpperCase(),
      wrapped,
    });
    expect(bytesToHex(recovered)).toBe(bytesToHex(bundle128));

    // Wrong Recovery Key or wrong familyId AAD fails authentication:
    await expect(
      unwrapVaultFromRecoveryKey({
        recoveryKey: "wrong autumn beacon birch breeze canyon cedar cipher",
        familyId,
        wrapped,
      }),
    ).rejects.toThrow();
    await expect(
      unwrapVaultFromRecoveryKey({
        recoveryKey,
        familyId: "99999999-2222-3333-4444-555555555555",
        wrapped,
      }),
    ).rejects.toThrow();

    // Rejects legacy 0x03 version byte:
    const v3Fake = new Uint8Array(wrapped);
    v3Fake[0] = 0x03;
    await expect(
      unwrapVaultFromRecoveryKey({ recoveryKey, familyId, wrapped: v3Fake }),
    ).rejects.toThrow(/invalid 0x04/);

    // Assert exact cross-platform byte-for-byte parity against Python golden vector (`recovery_wrap_v4`):
    const rv4 = vectors.recovery_wrap_v4;
    const vecBlob = await wrapVaultToRecoveryKey({
      recoveryKey: rv4.recovery_key,
      familyId: rv4.family_id,
      bundle128: hexToBytes(rv4.raw_128),
      detSalt: hexToBytes(rv4.salt),
      detNonce: hexToBytes(rv4.nonce),
    });
    expect(bytesToHex(vecBlob)).toBe(rv4.wrapped_hex);
    const vecPt = await unwrapVaultFromRecoveryKey({
      recoveryKey: rv4.recovery_key,
      familyId: rv4.family_id,
      wrapped: hexToBytes(rv4.wrapped_hex),
    });
    expect(bytesToHex(vecPt)).toBe(rv4.raw_128);
  });

  it("matches SignedGrantEpoch Ed25519 verification and X-Vault-Grant wire bytes", async () => {
    const vg = vectors.vault_grant;
    const issuerPub = await ed25519PublicKeyFromSeed(hexToBytes(vg.identity_ed25519_seed));
    expect(b64uEncode(issuerPub)).toBe(vg.epoch_header.issuer_public_key);

    await verifyGrantEpoch(vg.epoch_header, issuerPub, vg.timestamp);
    await expect(
      verifyGrantEpoch(vg.epoch_header, issuerPub, vg.epoch_header.expires_at + 301),
    ).rejects.toThrow(/grant epoch outside validity window/);
    await expect(
      verifyGrantEpoch(vg.epoch_header, issuerPub, vg.epoch_header.issued_at - 301),
    ).rejects.toThrow(/grant epoch outside validity window/);
    const sealed = await sealVaultGrant({
      epoch: vg.epoch_header,
      bundle: {
        familyId: vg.family_id,
        keyEpoch: vg.key_epoch,
        dkStandard: hexToBytes(vg.dk_standard),
        dkPrivate: hexToBytes(vg.dk_private),
        privVaultSeed: hexToBytes(vg.priv_vault_seed),
      },
      bearerToken: vg.bearer_token,
      method: vg.method,
      path: vg.path,
      timestamp: vg.timestamp,
      pinnedIssuerPublicKey: issuerPub,
      detEseed: hexToBytes(vg.grant_eseed),
      detNonce: hexToBytes(vg.grant_nonce),
    });
    expect(sealed).toBe(vg.header_value);

    // A device that holds no private key says so (flags & 0x08).
    const withoutPrivateKey = await sealVaultGrant({
      epoch: vg.epoch_header,
      bundle: {
        familyId: vg.family_id,
        keyEpoch: vg.key_epoch,
        dkStandard: hexToBytes(vg.dk_standard),
        privVaultSeed: hexToBytes(vg.priv_vault_seed),
        noPrivateKey: true,
      },
      bearerToken: vg.bearer_token,
      method: vg.method,
      path: vg.path,
      timestamp: vg.timestamp,
      pinnedIssuerPublicKey: issuerPub,
      detEseed: hexToBytes(vg.grant_eseed),
      detNonce: hexToBytes(vg.grant_nonce),
    });
    expect(withoutPrivateKey).toBe(vg.no_private_key_header_value);

    await expect(
      verifyGrantEpoch(
        { ...vg.epoch_header, issued_at: 0 },
        issuerPub,
        vg.timestamp,
      ),
    ).rejects.toThrow(/lifetime/);
    await expect(
      verifyGrantEpoch(
        { ...vg.epoch_header, expires_at: vg.epoch_header.issued_at + 86401 },
        issuerPub,
        vg.timestamp,
      ),
    ).rejects.toThrow(/lifetime/);
    expect(b64uDecode("  AQIDBA== \n")).toEqual(new Uint8Array([1, 2, 3, 4]));

    // Ed25519 sign + verify round-trip
    const sig = await ed25519Sign(hexToBytes(vg.identity_ed25519_seed), utf8Bytes("dossiermd-test"));
    expect(await ed25519Verify(issuerPub, utf8Bytes("dossiermd-test"), sig)).toBe(true);
    expect(await ed25519Verify(issuerPub, utf8Bytes("tampered"), sig)).toBe(false);
  });

  it("decrypts Python-encrypted Envelope v2.1, Envelope v3 batches, and matches blind indexes", async () => {
    const env = vectors.envelope;
    const xw = vectors.xwing;

    const ptStd = await decryptEnvelopeV21({
      familyId: env.family_id,
      slotKey: hexToBytes(env.dk_standard),
      blob: hexToBytes(env.v21_std_ciphertext),
      context: env.v21_std_context,
    });
    expect(bytesToUtf8(ptStd)).toBe(env.v21_std_plaintext);

    const ptPriv = await decryptEnvelopeV21({
      familyId: env.family_id,
      slotKey: hexToBytes(env.dk_private),
      blob: hexToBytes(env.v21_priv_ciphertext),
      context: env.v21_priv_context,
    });
    expect(bytesToUtf8(ptPriv)).toBe(env.v21_priv_plaintext);

    const batchDek = await decapsulateBatchDek({
      kemCiphertext: hexToBytes(env.v3_kem_ciphertext),
      commitTag: hexToBytes(env.v3_commit_tag),
      keypair: hexToBytes(xw.seed),
      familyId: env.family_id,
      batchId: env.v3_batch_id,
      slot: 1,
    });
    const ptV3 = await decryptEnvelopeV3({
      familyId: env.family_id,
      batchDek,
      blob: hexToBytes(env.v3_row_ciphertext),
      context: env.v3_context,
    });
    expect(bytesToUtf8(ptV3)).toBe(env.v3_plaintext);

    // ADR-0067: the context names the column, so a sibling column of the same row fails.
    for (const v of vectors.field_context.vectors) {
      expect(fieldContext(v.label, v.row_id, v.column)).toBe(v.context);
    }
    expect(() => fieldContext("record", "a|b", "title_ciphertext")).toThrow();
    expect(() => fieldContext("record", "abc", "Title")).toThrow();
    for (const swap of vectors.field_context.swapped) {
      const blob = hexToBytes(env[swap.ciphertext]);
      const attempt =
        swap.ciphertext === "v3_row_ciphertext"
          ? decryptEnvelopeV3({ familyId: env.family_id, batchDek, blob, context: swap.context })
          : decryptEnvelopeV21({
              familyId: env.family_id,
              slotKey: hexToBytes(swap.ciphertext === "v21_priv_ciphertext" ? env.dk_private : env.dk_standard),
              blob,
              context: swap.context,
            });
      await expect(attempt).rejects.toThrow();
    }

    const blindHex = await computeBlindIndex(
      hexToBytes(env.dk_standard),
      env.blind_index_domain,
      env.blind_index_input,
    );
    expect(blindHex).toBe(env.blind_index_hex);

    const randomKp = xwingKeygen();
    const { ciphertext, sharedSecret } = xwingEncaps(randomKp.publicKey);
    expect(bytesToHex(xwingDecaps(ciphertext, randomKp))).toBe(bytesToHex(sharedSecret));
    const generatedSk = generateClientSecretKey();
    expect(generatedSk).toMatch(/^DM3-[2-9A-Z]{6}-[2-9A-Z]{6}-[2-9A-Z]{6}-[2-9A-Z]{6}$/);
    expect(generatedSk.length).toBe(31);
    expect(bytesToUtf8(normalizeClientSecretKey("dm3-ab12-\u212a\u00df!@#"))).toBe("DM3AB12");

    // Slot 0x04 Client-Only VK_Journal vector parity
    const jv4 = vectors.journal_v4;
    const muk = hexToBytes(vectors.opaque.muk);
    const vkJ = hexToBytes(jv4.vk_journal);
    const wrappedVkJ = await wrapVkJournal({
      muk,
      vkJournal: vkJ,
      userId: jv4.user_id,
      detNonce: hexToBytes(jv4.wrap_nonce),
    });
    expect(bytesToHex(wrappedVkJ)).toBe(jv4.wrapped_vk_journal);
    expect(bytesToHex(await unwrapVkJournal(muk, wrappedVkJ, jv4.user_id))).toBe(jv4.vk_journal);
    expect(bytesToHex(await deriveFallbackVkJournal(hexToBytes(xw.seed), jv4.user_id))).toBe(
      jv4.fallback_vk_journal,
    );
    const encJ = await encryptJournalProse({
      vkJournal: vkJ,
      text: jv4.plaintext,
      authorUserId: jv4.user_id,
      entryDateIso: jv4.entry_date,
      familyId: jv4.family_id.toUpperCase(),
      memberId: jv4.member_id,
      detNonce: hexToBytes(jv4.entry_nonce),
    });
    expect(encJ).toBe(jv4.encrypted_text);
    expect(
      await decryptJournalProse({
        vkJournal: vkJ,
        encryptedTextB64: encJ,
        authorUserId: jv4.user_id,
        entryDateIso: jv4.entry_date,
      }),
    ).toEqual({ text: jv4.plaintext, familyId: jv4.family_id, memberId: jv4.member_id });
    await expect(
      decryptJournalProse({
        vkJournal: vkJ,
        encryptedTextB64: encJ,
        authorUserId: jv4.user_id,
        entryDateIso: "2026-12-01",
      }),
    ).rejects.toThrow();
  });

  it("matches recovery_escrow_v4 (1286B) and server_key_fingerprint_v1 golden vectors byte-for-byte", async () => {
    const rec = vectors.recovery_escrow_v4;
    const contactHash = await recoveryContactHash(rec.email);
    expect(bytesToHex(contactHash)).toBe(rec.contact_hash);

    const blob = await sealTier1ToRecovery({
      pubRecovery: hexToBytes(rec.recovery_public_key),
      familyId: rec.family_id,
      ownerUserId: rec.owner_user_id,
      email: rec.email,
      minDelaySeconds: rec.min_delay_seconds,
      dkStandard: hexToBytes(rec.dk_standard),
      privVaultSeed: hexToBytes(rec.priv_vault_seed),
      detEseed: hexToBytes(rec.encaps_seed),
      detNonce: hexToBytes(rec.nonce),
    });
    expect(blob.length).toBe(RECOVERY_ESCROW_V4_BLOB_LEN);
    expect(blob.length).toBe(1286);
    expect(bytesToHex(blob)).toBe(rec.blob_hex);

    const fp = vectors.server_key_fingerprint_v1;
    const pubRecoveryBytes = hexToBytes(fp.pub_recovery_hex);
    expect(bytesToHex(await sha256(pubRecoveryBytes))).toBe(fp.pub_recovery_sha256_hex);
    expect(
      await serverKeyFingerprint(hexToBytes(fp.issuer_public_key_hex), pubRecoveryBytes),
    ).toBe(fp.fingerprint);
  });

  it("rejects self-signed (wrong issuer) and low-timestamp expired grant epochs (no <= 1e9 bypass)", async () => {
    const vg = vectors.vault_grant;
    const pinnedIssuer = await ed25519PublicKeyFromSeed(hexToBytes(vg.identity_ed25519_seed));
    const rogueSeed = new Uint8Array(32).fill(0x99);
    const rogueIssuer = await ed25519PublicKeyFromSeed(rogueSeed);
    const epochPk = b64uDecode(vg.epoch_header.public_key);

    // Self-signed under rogue issuer is rejected when pinnedIssuer is provided:
    const u64be = (n: number) => {
      const out = new Uint8Array(8);
      new DataView(out.buffer).setBigUint64(0, BigInt(n), false);
      return out;
    };
    const buildEpoch = async (seed: Uint8Array, pub: Uint8Array, issuedAt: number, expiresAt: number) => {
      const kid = "ep_test_hardening";
      const msg = new Uint8Array([
        ...utf8Bytes("dm-grant-epoch-v1|"),
        ...utf8Bytes(kid),
        ...u64be(issuedAt),
        ...u64be(expiresAt),
        ...epochPk,
      ]);
      const sig = await ed25519Sign(seed, msg);
      return {
        kid,
        issued_at: issuedAt,
        expires_at: expiresAt,
        public_key: vg.epoch_header.public_key,
        issuer_public_key: b64uEncode(pub),
        signature: b64uEncode(sig),
      };
    };

    const rogueEpoch = await buildEpoch(rogueSeed, rogueIssuer, vg.timestamp - 60, vg.timestamp + 3600);
    await expect(verifyGrantEpoch(rogueEpoch, pinnedIssuer, vg.timestamp)).rejects.toThrow(
      /issuer key mismatch/,
    );

    // Low-timestamp epoch (`expires_at <= 1e9`) MUST be rejected when `nowSec` is past expiry:
    const lowTsEpoch = await buildEpoch(
      hexToBytes(vg.identity_ed25519_seed),
      pinnedIssuer,
      1000,
      2000,
    );
    await expect(verifyGrantEpoch(lowTsEpoch, pinnedIssuer, vg.timestamp)).rejects.toThrow(
      /outside validity window/,
    );
  });

  it("still opens an entry that an earlier version edited, for its own family and entry only", async () => {
    const jv4 = vectors.journal_v4;
    const { family_id: familyId, entry_id: entryId, encrypted_text: encryptedTextB64 } = jv4.edited_before;
    const open = (ids: { familyId?: string; entryId?: string }) =>
      decryptJournalProse({ vkJournal: hexToBytes(jv4.vk_journal), encryptedTextB64, authorUserId: jv4.user_id, entryDateIso: jv4.entry_date, ...ids });
    expect(await open({ familyId, entryId })).toEqual({ text: jv4.plaintext, familyId, memberId: null });
    await expect(open({ familyId, entryId: familyId })).rejects.toThrow();
    await expect(open({ familyId: entryId, entryId })).rejects.toThrow();
    await expect(open({})).rejects.toThrow();
  });
});

describe("the place inside a journal seal", () => {
  const jv4 = vectors.journal_v4;
  const base = { vkJournal: hexToBytes(jv4.vk_journal), authorUserId: jv4.user_id, entryDateIso: jv4.entry_date };

  it("is unknown for words sealed before it was written, whatever family the server names", async () => {
    const opened = await decryptJournalProse({
      ...base, encryptedTextB64: jv4.sealed_without_place, familyId: jv4.family_id, entryId: jv4.edited_before.entry_id,
    });
    expect(opened).toEqual({ text: jv4.plaintext, familyId: null, memberId: null });
  });

  it("can't be claimed by the words, nor be left out or broken by an id", async () => {
    const text = "family:x|member:y\nmine";
    const sealed = await encryptJournalProse({ ...base, text, familyId: "f1", memberId: "p1" });
    expect(await decryptJournalProse({ ...base, encryptedTextB64: sealed })).toEqual({ text, familyId: "f1", memberId: "p1" });
    for (const ids of [{ familyId: "", memberId: "p1" }, { familyId: "f1", memberId: " " }, { familyId: "f1|member:p2\n", memberId: "p1" }, { familyId: "f1|member:p2\nx", memberId: "p1" }])
      await expect(encryptJournalProse({ ...base, text, ...ids })).rejects.toThrow();
  });
});

describe("recovery phrase normalisation (shared vectors)", () => {
  const cases: { name: string; input: string; normalized: string }[] =
    vectors.recovery_phrase_normalization.cases;
  it.each(cases)("$name", ({ input, normalized }) => {
    expect(normalizeRecoveryKey(input)).toBe(normalized);
  });

  it("unwraps the golden recovery wrap from a phrase pasted with a byte-order mark", async () => {
    const rv4 = vectors.recovery_wrap_v4;
    const pasted = `\ufeff${rv4.recovery_key.toUpperCase().replaceAll(" ", "\u00a0")}\r\n`;
    const raw = await unwrapVaultFromRecoveryKey({
      recoveryKey: pasted,
      familyId: rv4.family_id,
      wrapped: hexToBytes(rv4.wrapped_hex),
    });
    expect(bytesToHex(raw)).toBe(rv4.raw_128);
  });
});
