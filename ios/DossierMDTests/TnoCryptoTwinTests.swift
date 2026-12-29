import XCTest
@testable import DossierMD

/// Verifies iOS Swift `TnoCrypto` byte-for-byte parity against
/// `tests/fixtures/tno_crypto_vectors_v1.json` (shared with Python `test_tno_crypto.py`,
/// Web `tnoCrypto.test.ts`, and Android `TnoCryptoTwinTest.kt`).
final class TnoCryptoTwinTests: XCTestCase {
    private struct Fixture: Decodable {
        struct XWing: Decodable {
            let seed: String; let eseed: String; let public_key: String
            let ciphertext: String; let shared_secret: String
        }
        struct OpaqueRfc9807Case: Decodable {
            let password: String
            let nfkc_equivalent_password: String?
            let secret_key: String?
            let user_identity: String
            let server_identity: String?
            let context: String?
            let ksf: String?
            let server_static_pub: String
            let reg_blind: String
            let reg_blinded: String
            let reg_evaluated: String
            let env_nonce: String
            let registration_record: String
            let muk: String
            let login_blind: String
            let client_nonce: String
            let client_eph_priv: String
            let ke1: String
            let ke2: String
            let ke3: String
            let session_key: String
            let user_id: String
            let user_ed25519_seed: String
            let user_wrap_nonce: String
            let wrapped_user_bundle: String
        }
        struct OpaqueRfc9807V2: Decodable {
            let argon2id: OpaqueRfc9807Case
            let identity: OpaqueRfc9807Case
        }
        struct RecoveryWrapV4: Decodable {
            let recovery_key: String
            let family_id: String
            let raw_128: String
            let salt: String
            let nonce: String
            let wrapped_hex: String
        }
        struct VaultGrant: Decodable {
            let epoch_header: TnoCrypto.SignedGrantEpochWire
            let family_id: String; let key_epoch: Int
            let dk_standard: String; let dk_private: String; let priv_vault_seed: String
            let bearer_token: String; let method: String; let path: String
            let timestamp: UInt64; let grant_eseed: String; let grant_nonce: String
            let header_value: String; let no_private_key_header_value: String
        }
        struct Envelope: Decodable {
            let family_id: String; let dk_standard: String; let dk_private: String
            let v21_std_context: String; let v21_std_plaintext: String; let v21_std_ciphertext: String
            let v21_priv_context: String; let v21_priv_plaintext: String; let v21_priv_ciphertext: String
            let v3_batch_id: String; let v3_kem_ciphertext: String; let v3_commit_tag: String
            let v3_context: String; let v3_plaintext: String; let v3_row_ciphertext: String
            let blind_index_domain: String; let blind_index_input: String; let blind_index_hex: String
        }
        struct JournalV4: Decodable {
            let user_id: String; let vk_journal: String; let wrap_nonce: String
            let wrapped_vk_journal: String; let fallback_vk_journal: String
            let entry_date: String; let entry_nonce: String; let plaintext: String; let encrypted_text: String
            let family_id: String; let member_id: String; let sealed_without_place: String
            struct EditedBefore: Decodable { let family_id: String; let entry_id: String; let encrypted_text: String }
            let edited_before: EditedBefore
        }
        struct RecoveryEscrowV4: Decodable {
            let recovery_xwing_seed: String; let recovery_public_key: String
            let encaps_seed: String; let nonce: String
            let family_id: String; let owner_user_id: String; let email: String
            let contact_hash: String; let min_delay_seconds: UInt32
            let dk_standard: String; let priv_vault_seed: String; let blob_hex: String
        }
        struct ServerKeyFingerprintV1: Decodable {
            let issuer_public_key_hex: String; let issuer_public_key_b64u: String
            let pub_recovery_hex: String; let pub_recovery_sha256_hex: String
            let fingerprint: String
        }
        struct RecoveryPhraseNormalization: Decodable {
            struct Case: Decodable { let name: String; let input: String; let normalized: String }
            let cases: [Case]
        }
        struct FieldContext: Decodable {
            struct Vector: Decodable { let label: String; let row_id: String; let column: String; let context: String }
            struct Swap: Decodable { let ciphertext: String; let context: String }
            let vectors: [Vector]
            let swapped: [Swap]
        }
        let xwing: XWing
        let field_context: FieldContext
        let opaque_rfc9807_v2: OpaqueRfc9807V2
        let recovery_wrap_v4: RecoveryWrapV4
        let recovery_phrase_normalization: RecoveryPhraseNormalization
        let vault_grant: VaultGrant
        let envelope: Envelope
        let journal_v4: JournalV4
        let recovery_escrow_v4: RecoveryEscrowV4
        let server_key_fingerprint_v1: ServerKeyFingerprintV1
    }

    private func verifyOpaqueRfc9807Case(_ c: Fixture.OpaqueRfc9807Case, xwingSeedHex: String, defaultKsf: TnoCrypto.OpaqueKsf) throws -> Data {
        let ksf: TnoCrypto.OpaqueKsf = (c.ksf == "identity") ? .identity : defaultKsf
        let serverId = c.server_identity.map { Data($0.utf8) } ?? TnoCrypto.opaqueServerIdentity
        let ctx = c.context.map { Data($0.utf8) } ?? TnoCrypto.opaqueContext

        let (_, blinded) = try TnoCrypto.oprfBlind(
            password: c.password,
            secretKey: c.secret_key,
            detBlind: TnoCrypto.BigUInt(hex: c.reg_blind)
        )
        XCTAssertEqual(TnoCrypto.bytesToHex(blinded), c.reg_blinded)

        let reg = try TnoCrypto.opaqueClientFinishRegistration(
            password: c.password,
            blindScalar: TnoCrypto.BigUInt(hex: c.reg_blind),
            evaluatedElement: try TnoCrypto.hexToBytes(c.reg_evaluated),
            serverPublicKey: try TnoCrypto.hexToBytes(c.server_static_pub),
            userIdentity: c.user_identity,
            secretKey: c.secret_key,
            ksf: ksf,
            serverIdentity: serverId,
            detEnvNonce: try TnoCrypto.hexToBytes(c.env_nonce)
        )
        XCTAssertEqual(reg.registrationRecord.count, TnoCrypto.opaqueRecordLen)
        XCTAssertEqual(reg.registrationRecord.first, TnoCrypto.opaqueRecordVersion)
        XCTAssertEqual(TnoCrypto.bytesToHex(reg.registrationRecord), c.registration_record)
        XCTAssertEqual(TnoCrypto.bytesToHex(reg.muk), c.muk)

        if let nfkcPw = c.nfkc_equivalent_password {
            let (_, nfkcBlinded) = try TnoCrypto.oprfBlind(
                password: nfkcPw,
                secretKey: c.secret_key,
                detBlind: TnoCrypto.BigUInt(hex: c.reg_blind)
            )
            XCTAssertEqual(TnoCrypto.bytesToHex(nfkcBlinded), c.reg_blinded)
            let nfkcReg = try TnoCrypto.opaqueClientFinishRegistration(
                password: nfkcPw,
                blindScalar: TnoCrypto.BigUInt(hex: c.reg_blind),
                evaluatedElement: try TnoCrypto.hexToBytes(c.reg_evaluated),
                serverPublicKey: try TnoCrypto.hexToBytes(c.server_static_pub),
                userIdentity: c.user_identity,
                secretKey: c.secret_key,
                ksf: ksf,
                serverIdentity: serverId,
                detEnvNonce: try TnoCrypto.hexToBytes(c.env_nonce)
            )
            XCTAssertEqual(TnoCrypto.bytesToHex(nfkcReg.registrationRecord), c.registration_record)
            XCTAssertEqual(TnoCrypto.bytesToHex(nfkcReg.muk), c.muk)
        }

        let lState = try TnoCrypto.opaqueClientStartLogin(
            password: c.password,
            userIdentity: c.user_identity,
            secretKey: c.secret_key,
            ksf: ksf,
            serverIdentity: serverId,
            context: ctx,
            detBlind: TnoCrypto.BigUInt(hex: c.login_blind),
            detNonce: try TnoCrypto.hexToBytes(c.client_nonce),
            detEphPriv: TnoCrypto.BigUInt(hex: c.client_eph_priv)
        )
        XCTAssertEqual(lState.ke1.count, TnoCrypto.opaqueKe1Len)
        XCTAssertEqual(TnoCrypto.bytesToHex(lState.ke1), c.ke1)

        let ke2Bytes = try TnoCrypto.hexToBytes(c.ke2)
        XCTAssertEqual(ke2Bytes.count, TnoCrypto.opaqueKe2Len)
        let fin = try TnoCrypto.opaqueClientFinishLogin(lState, ke2: ke2Bytes)
        XCTAssertEqual(fin.ke3.count, TnoCrypto.opaqueKe3Len)
        XCTAssertEqual(TnoCrypto.bytesToHex(fin.ke3), c.ke3)
        XCTAssertEqual(TnoCrypto.bytesToHex(fin.muk), c.muk)
        XCTAssertEqual(TnoCrypto.bytesToHex(fin.sessionKey), c.session_key)

        let wrappedUser = try TnoCrypto.wrapUserPrivateBundle(
            muk: reg.muk,
            xwingSeed: try TnoCrypto.hexToBytes(xwingSeedHex),
            ed25519Seed: try TnoCrypto.hexToBytes(c.user_ed25519_seed),
            userId: c.user_id,
            detNonce: try TnoCrypto.hexToBytes(c.user_wrap_nonce)
        )
        XCTAssertEqual(TnoCrypto.bytesToHex(wrappedUser), c.wrapped_user_bundle)
        let unwrappedUser = try TnoCrypto.unwrapUserPrivateBundle(muk: reg.muk, wrapped: wrappedUser, userId: c.user_id)
        XCTAssertEqual(TnoCrypto.bytesToHex(unwrappedUser.xwingSeed), xwingSeedHex)
        XCTAssertEqual(TnoCrypto.bytesToHex(unwrappedUser.ed25519Seed), c.user_ed25519_seed)
        return reg.muk
    }

    /// The P-256 reductions behind the OPAQUE exchange. The first case of each modulus takes the
    /// division's rare "add the divisor back" step, which the protocol vectors do not reach.
    func testP256ReductionMatchesReferenceValues() {
        let p = "ffffffff00000001000000000000000000000000ffffffffffffffffffffffff"
        let n = "ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551"
        let max = String(repeating: "f", count: 128)
        for (value, modulus, expected) in [
            ("1487be32eb7841cd1487be3300000000000000001487be32ffffffffffffffffeb7841ccffffffffffffffff0c6d14677ec781c4", p,
             "ffffffff00000001000000000000000000000000ffffffff0c6d14677ec781c3"),
            (max, p, "00000004fffffffdfffffffffffffffefffffffbffffffff0000000000000002"),
            (p, p, ""),
            ("fffffffd00000002fffffffdffffffffbce6faae2d49a929a58a8db914ef8fcad843c167f2465a18", n,
             "ffffffff00000000ffffffffffffffffbce6faada7179e84c4c3d6cceea97f69"),
            (max, n, "66e12d94f3d956202845b2392b6bec594699799c49bd6fa683244c95be79eea1"),
        ] {
            XCTAssertEqual(TnoCrypto.BigUInt(hex: value).mod(TnoCrypto.BigUInt(hex: modulus)), TnoCrypto.BigUInt(hex: expected), value)
        }
    }

    /// The device's half of a sign-in runs inside the sign-in deadline. Reducing one bit at a time
    /// took about 25 s in a debug build, so every debug sign-in ended in "Can't reach DossierMD".
    func testTheSignInArithmeticFitsWellInsideTheSignInDeadline() throws {
        let started = Date()
        let (blind, blinded) = try TnoCrypto.oprfBlind(password: "a password")
        _ = try TnoCrypto.oprfFinalize(password: "a password", blindScalar: blind, evaluatedElement: blinded)
        XCTAssertLessThan(Date().timeIntervalSince(started), OfflinePolicy.formWriteDeadline / 4)
    }

    func testTnoCryptoVectorsMatchByteForByte() throws {
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "tno_crypto_vectors_v1", withExtension: "json"))
        let f = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))

        // 1. X-Wing
        let kp = try TnoCrypto.xwingKeygenDerand(try TnoCrypto.hexToBytes(f.xwing.seed))
        XCTAssertEqual(TnoCrypto.bytesToHex(kp.publicKey), f.xwing.public_key)
        let enc = try TnoCrypto.xwingEncapsDerand(kp.publicKey, try TnoCrypto.hexToBytes(f.xwing.eseed))
        XCTAssertEqual(TnoCrypto.bytesToHex(enc.ciphertext), f.xwing.ciphertext)
        XCTAssertEqual(TnoCrypto.bytesToHex(enc.sharedSecret), f.xwing.shared_secret)
        XCTAssertEqual(TnoCrypto.bytesToHex(try TnoCrypto.xwingDecaps(enc.ciphertext, kp)), f.xwing.shared_secret)

        // 2. RFC 9807 OPAQUE-P256-SHA256 (Argon2id + identity KATs + NFKC) & Recovery Wrap 0x04
        let argon2Muk = try verifyOpaqueRfc9807Case(
            f.opaque_rfc9807_v2.argon2id,
            xwingSeedHex: f.xwing.seed,
            defaultKsf: .argon2id
        )
        _ = try verifyOpaqueRfc9807Case(
            f.opaque_rfc9807_v2.identity,
            xwingSeedHex: f.xwing.seed,
            defaultKsf: .identity
        )

        let rw = f.recovery_wrap_v4
        let vkBundle = try TnoCrypto.hexToBytes(rw.raw_128)
        let wrapped = try TnoCrypto.wrapRecoveryKeyV4(
            recoveryKey: rw.recovery_key,
            familyId: rw.family_id,
            vkBundle: vkBundle,
            detSalt: try TnoCrypto.hexToBytes(rw.salt),
            detNonce: try TnoCrypto.hexToBytes(rw.nonce)
        )
        XCTAssertEqual(wrapped.count, TnoCrypto.recoveryWrapV4BlobLen)
        XCTAssertEqual(wrapped.first, TnoCrypto.recoveryWrapV4Version)
        XCTAssertEqual(TnoCrypto.bytesToHex(wrapped), rw.wrapped_hex)
        let unwrapped = try TnoCrypto.unwrapRecoveryKeyV4(
            recoveryKey: rw.recovery_key,
            familyId: rw.family_id,
            blob: wrapped
        )
        XCTAssertEqual(unwrapped, vkBundle)

        // One recovery-phrase rule on every platform, and a BOM-pasted phrase opens the wrap.
        XCTAssertFalse(f.recovery_phrase_normalization.cases.isEmpty)
        for c in f.recovery_phrase_normalization.cases {
            XCTAssertEqual(TnoCrypto.normalizeRecoveryKey(c.input), c.normalized, c.name)
        }
        let pasted = "\u{FEFF}" + rw.recovery_key.uppercased().replacingOccurrences(of: " ", with: "\u{00A0}") + "\r\n"
        XCTAssertEqual(
            try TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: pasted, familyId: rw.family_id, blob: wrapped),
            vkBundle
        )

        // 3. Vault Grant
        let sealed = try TnoCrypto.sealVaultGrant(
            epoch: f.vault_grant.epoch_header,
            bundle: TnoCrypto.VaultKeyBundle(
                familyId: f.vault_grant.family_id,
                keyEpoch: f.vault_grant.key_epoch,
                dkStandard: try TnoCrypto.hexToBytes(f.vault_grant.dk_standard),
                dkPrivate: try TnoCrypto.hexToBytes(f.vault_grant.dk_private),
                privVaultSeed: try TnoCrypto.hexToBytes(f.vault_grant.priv_vault_seed),
                privVaultPrivateSeed: nil
            ),
            bearerToken: f.vault_grant.bearer_token,
            method: f.vault_grant.method,
            path: f.vault_grant.path,
            timestamp: f.vault_grant.timestamp,
            detEseed: try TnoCrypto.hexToBytes(f.vault_grant.grant_eseed),
            detNonce: try TnoCrypto.hexToBytes(f.vault_grant.grant_nonce)
        )
        XCTAssertEqual(sealed, f.vault_grant.header_value)

        // A device that holds no private key says so (flags & 0x08).
        let withoutPrivateKey = try TnoCrypto.sealVaultGrant(
            epoch: f.vault_grant.epoch_header,
            bundle: TnoCrypto.VaultKeyBundle(
                familyId: f.vault_grant.family_id,
                keyEpoch: f.vault_grant.key_epoch,
                dkStandard: try TnoCrypto.hexToBytes(f.vault_grant.dk_standard),
                dkPrivate: nil,
                privVaultSeed: try TnoCrypto.hexToBytes(f.vault_grant.priv_vault_seed),
                privVaultPrivateSeed: nil,
                noPrivateKey: true
            ),
            bearerToken: f.vault_grant.bearer_token,
            method: f.vault_grant.method,
            path: f.vault_grant.path,
            timestamp: f.vault_grant.timestamp,
            detEseed: try TnoCrypto.hexToBytes(f.vault_grant.grant_eseed),
            detNonce: try TnoCrypto.hexToBytes(f.vault_grant.grant_nonce)
        )
        XCTAssertEqual(withoutPrivateKey, f.vault_grant.no_private_key_header_value)

        // 4. Envelope v2.1, v3 & Blind Index
        let ptStd = try TnoCrypto.decryptEnvelopeV21(
            familyId: f.envelope.family_id,
            slotKey: try TnoCrypto.hexToBytes(f.envelope.dk_standard),
            blob: try TnoCrypto.hexToBytes(f.envelope.v21_std_ciphertext),
            context: f.envelope.v21_std_context
        )
        XCTAssertEqual(String(data: ptStd, encoding: .utf8), f.envelope.v21_std_plaintext)

        let bdek = try TnoCrypto.decapsulateBatchDek(
            kemCiphertext: try TnoCrypto.hexToBytes(f.envelope.v3_kem_ciphertext),
            commitTag: try TnoCrypto.hexToBytes(f.envelope.v3_commit_tag),
            keypair: kp,
            familyId: f.envelope.family_id,
            batchId: f.envelope.v3_batch_id
        )
        let ptV3 = try TnoCrypto.decryptEnvelopeV3(
            familyId: f.envelope.family_id,
            batchDek: bdek,
            blob: try TnoCrypto.hexToBytes(f.envelope.v3_row_ciphertext),
            context: f.envelope.v3_context
        )
        XCTAssertEqual(String(data: ptV3, encoding: .utf8), f.envelope.v3_plaintext)

        // ADR-0067: the context names the column, so a sibling column of the same row fails.
        for v in f.field_context.vectors {
            XCTAssertEqual(try TnoCrypto.fieldContext(label: v.label, rowId: v.row_id, column: v.column), v.context)
        }
        XCTAssertThrowsError(try TnoCrypto.fieldContext(label: "record", rowId: "a|b", column: "title_ciphertext"))
        XCTAssertThrowsError(try TnoCrypto.fieldContext(label: "record", rowId: "abc", column: "Title"))
        let blobs = [
            "v21_std_ciphertext": f.envelope.v21_std_ciphertext,
            "v21_priv_ciphertext": f.envelope.v21_priv_ciphertext,
            "v3_row_ciphertext": f.envelope.v3_row_ciphertext,
        ]
        for swap in f.field_context.swapped {
            let blob = try TnoCrypto.hexToBytes(try XCTUnwrap(blobs[swap.ciphertext]))
            if swap.ciphertext == "v3_row_ciphertext" {
                XCTAssertThrowsError(try TnoCrypto.decryptEnvelopeV3(
                    familyId: f.envelope.family_id, batchDek: bdek, blob: blob, context: swap.context))
            } else {
                let key = swap.ciphertext == "v21_priv_ciphertext" ? f.envelope.dk_private : f.envelope.dk_standard
                XCTAssertThrowsError(try TnoCrypto.decryptEnvelopeV21(
                    familyId: f.envelope.family_id, slotKey: try TnoCrypto.hexToBytes(key), blob: blob, context: swap.context))
            }
        }
        XCTAssertEqual(
            TnoCrypto.computeBlindIndex(
                dkStandard: try TnoCrypto.hexToBytes(f.envelope.dk_standard),
                domain: f.envelope.blind_index_domain,
                value: f.envelope.blind_index_input
            ),
            f.envelope.blind_index_hex
        )

        // 5. Slot 0x04 Client-Only VK_Journal
        let vkJ = try TnoCrypto.hexToBytes(f.journal_v4.vk_journal)
        let wrappedVkJ = try TnoCrypto.wrapVkJournal(
            muk: argon2Muk,
            vkJournal: vkJ,
            userId: f.journal_v4.user_id,
            detNonce: try TnoCrypto.hexToBytes(f.journal_v4.wrap_nonce)
        )
        XCTAssertEqual(TnoCrypto.bytesToHex(try TnoCrypto.unwrapVkJournal(muk: argon2Muk, wrapped: wrappedVkJ, userId: f.journal_v4.user_id)), f.journal_v4.vk_journal)
        XCTAssertEqual(
            TnoCrypto.bytesToHex(try TnoCrypto.deriveFallbackVkJournal(xwingSeed: try TnoCrypto.hexToBytes(f.xwing.seed), userId: f.journal_v4.user_id)),
            f.journal_v4.fallback_vk_journal
        )
        let encJ = try TnoCrypto.encryptJournalProse(
            vkJournal: vkJ,
            text: f.journal_v4.plaintext,
            authorUserId: f.journal_v4.user_id,
            entryDateIso: f.journal_v4.entry_date,
            familyId: f.journal_v4.family_id.uppercased(),
            memberId: f.journal_v4.member_id,
            detNonce: try TnoCrypto.hexToBytes(f.journal_v4.entry_nonce)
        )
        XCTAssertEqual(encJ, f.journal_v4.encrypted_text)
        XCTAssertEqual(
            try TnoCrypto.decryptJournalProse(
                vkJournal: vkJ,
                encryptedTextB64: encJ,
                authorUserId: f.journal_v4.user_id,
                entryDateIso: f.journal_v4.entry_date
            ),
            TnoCrypto.OpenedJournal(text: f.journal_v4.plaintext, familyId: f.journal_v4.family_id, memberId: f.journal_v4.member_id)
        )
        // Words sealed before the place was written: it is unknown, whatever family the server names.
        XCTAssertEqual(
            try TnoCrypto.decryptJournalProse(
                vkJournal: vkJ, encryptedTextB64: f.journal_v4.sealed_without_place, authorUserId: f.journal_v4.user_id,
                entryDateIso: f.journal_v4.entry_date, familyId: f.journal_v4.family_id, entryId: "e1"
            ),
            TnoCrypto.OpenedJournal(text: f.journal_v4.plaintext, familyId: nil, memberId: nil)
        )
        // The words can't claim a place, and an id can't leave it out or break it.
        func seal(_ family: String, _ member: String) throws -> String {
            try TnoCrypto.encryptJournalProse(vkJournal: vkJ, text: "family:x|member:y\nmine", authorUserId: "u1", entryDateIso: "2026-11-30", familyId: family, memberId: member)
        }
        XCTAssertEqual(
            try TnoCrypto.decryptJournalProse(vkJournal: vkJ, encryptedTextB64: try seal("f1", "p1"), authorUserId: "u1", entryDateIso: "2026-11-30"),
            TnoCrypto.OpenedJournal(text: "family:x|member:y\nmine", familyId: "f1", memberId: "p1")
        )
        for (family, member) in [("", "p1"), ("f1", " "), ("f1|member:p2\n", "p1"), ("f1|member:p2\nx", "p1"), ("f1", "p1\r\nx")] { XCTAssertThrowsError(try seal(family, member)) }
        // An entry that an earlier version edited opens for its own family and entry only.
        let edited = f.journal_v4.edited_before
        func openEdited(_ familyId: String?, _ entryId: String?) -> TnoCrypto.OpenedJournal? {
            try? TnoCrypto.decryptJournalProse(
                vkJournal: vkJ, encryptedTextB64: edited.encrypted_text, authorUserId: f.journal_v4.user_id,
                entryDateIso: f.journal_v4.entry_date, familyId: familyId, entryId: entryId
            )
        }
        XCTAssertEqual(
            openEdited(edited.family_id, edited.entry_id),
            TnoCrypto.OpenedJournal(text: f.journal_v4.plaintext, familyId: edited.family_id, memberId: nil)
        )
        XCTAssertNil(openEdited(edited.family_id, edited.family_id))
        XCTAssertNil(openEdited(edited.entry_id, edited.entry_id))
        XCTAssertNil(openEdited(nil, nil))

        // 6. VaultCustody HTTP-date, canonicalApiPath, family/unit paths & Secret Key generation
        XCTAssertEqual(VaultCustody.parseHttpDateSec("Sun, 06 Nov 1994 08:49:37 GMT"), 784_111_777)
        XCTAssertEqual(VaultCustody.parseHttpDateSec("Thu, 01 Jan 1970 00:00:00 GMT"), 0)
        XCTAssertEqual(VaultCustody.parseHttpDateSec("Thu, 29 Feb 2024 23:59:59 GMT"), 1_709_251_199)
        XCTAssertNil(VaultCustody.parseHttpDateSec("Wed, 29 Feb 2023 12:00:00 GMT"))
        XCTAssertEqual(VaultCustody.canonicalApiPath("/api/v1/measurements?limit=5"), "/api/v1/measurements")
        XCTAssertEqual(VaultCustody.canonicalApiPath("/api/families/\(f.vault_grant.family_id)/records"), "/families/\(f.vault_grant.family_id)/records")
        XCTAssertEqual(VaultCustody.familyIdFromPath("/units/\(f.vault_grant.family_id)/invitations"), f.vault_grant.family_id)
        let generatedSk = TnoCrypto.generateClientSecretKey()
        XCTAssertEqual(generatedSk.count, 31)
        XCTAssertTrue(generatedSk.hasPrefix("DM3-"))
        XCTAssertEqual(TnoCrypto.randomBytes(0).count, 0)

        // 7. Recovery Escrow v4 (1286B) & Server-Key Fingerprint v1
        let recKp = try TnoCrypto.xwingKeygenDerand(try TnoCrypto.hexToBytes(f.recovery_escrow_v4.recovery_xwing_seed))
        XCTAssertEqual(TnoCrypto.bytesToHex(recKp.publicKey), f.recovery_escrow_v4.recovery_public_key)
        XCTAssertEqual(
            TnoCrypto.bytesToHex(TnoCrypto.recoveryContactHash(f.recovery_escrow_v4.email)),
            f.recovery_escrow_v4.contact_hash
        )
        let escrowV4 = try TnoCrypto.sealTier1ToRecovery(
            pubRecovery: try TnoCrypto.hexToBytes(f.recovery_escrow_v4.recovery_public_key),
            familyId: f.recovery_escrow_v4.family_id,
            ownerUserId: f.recovery_escrow_v4.owner_user_id,
            ownerEmail: f.recovery_escrow_v4.email,
            dkStandard: try TnoCrypto.hexToBytes(f.recovery_escrow_v4.dk_standard),
            privVaultSeed: try TnoCrypto.hexToBytes(f.recovery_escrow_v4.priv_vault_seed),
            minDelaySeconds: f.recovery_escrow_v4.min_delay_seconds,
            detEseed: try TnoCrypto.hexToBytes(f.recovery_escrow_v4.encaps_seed),
            detNonce: try TnoCrypto.hexToBytes(f.recovery_escrow_v4.nonce)
        )
        XCTAssertEqual(escrowV4.count, 1286)
        XCTAssertEqual(TnoCrypto.bytesToHex(escrowV4), f.recovery_escrow_v4.blob_hex)

        let fpIssuer = try TnoCrypto.hexToBytes(f.server_key_fingerprint_v1.issuer_public_key_hex)
        let fpRec = try TnoCrypto.hexToBytes(f.server_key_fingerprint_v1.pub_recovery_hex)
        XCTAssertEqual(TnoCrypto.bytesToHex(TnoCrypto.sha256(fpRec)), f.server_key_fingerprint_v1.pub_recovery_sha256_hex)
        XCTAssertEqual(
            try TnoCrypto.serverKeyFingerprint(issuerPk: fpIssuer, pubRecovery: fpRec),
            f.server_key_fingerprint_v1.fingerprint
        )
    }

    func testRound2VaultCustodyAndOfflineJournalProjection() throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            VaultUnlockPrompt.shared.clear()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        VaultUnlockPrompt.shared.clear()

        let fid = "11111111-2222-3333-4444-555555555555"
        let uid = "00000000-0000-0000-0000-000000000001"
        let muk = Data((0..<32).map { UInt8($0 + 7) })
        let xwingSeed = Data((0..<32).map { UInt8($0 + 1) })
        let edSeed = Data((0..<32).map { UInt8($0 + 33) })
        let userKp = try TnoCrypto.xwingKeygenDerand(xwingSeed)
        let ownEdPub = try TnoCrypto.ed25519PublicKeyFromSeed(edSeed)
        let wrappedUser = try TnoCrypto.wrapUserPrivateBundle(muk: muk, xwingSeed: xwingSeed, ed25519Seed: edSeed, userId: uid)

        let aad = Data("fmk:v3:\(fid):\(uid):1".utf8)
        let fullVk = Data((0..<128).map { UInt8($0 + 9) })
        let pvPub = try TnoCrypto.xwingKeygenDerand(Data(fullVk[32..<64])).publicKey
        let pvpPub = try TnoCrypto.xwingKeygenDerand(Data(fullVk[96..<128])).publicKey
        let wrappedVk = try TnoCrypto.wrapKeyToXwing(recipientPubKey: userKp.publicKey, secretBytes: fullVk, aad: aad)
        let sigMsg = Data("dm-fmk-sig-v3|".utf8) + aad + Data("|".utf8) + wrappedVk
        let validSig = try TnoCrypto.ed25519Sign(edSeed, sigMsg)

        let baseFk = FamilyMemberKeyOut(
            family_id: fid,
            key_epoch: 1,
            strict_tno: false,
            recovery_escrow_active: true,
            pub_vault: TnoCrypto.b64uEncode(pvPub),
            pub_vault_private: TnoCrypto.b64uEncode(pvpPub),
            wrapped_vk: TnoCrypto.b64uEncode(wrappedVk),
            signer_user_id: uid,
            signer_pub_user_sign: TnoCrypto.b64uEncode(ownEdPub),
            signature: TnoCrypto.b64uEncode(validSig)
        )
        // The vault-keys answer carries a current epoch signed by this server's pinned issuer:
        // unlockFromVaultKeys refuses anything else (see testAKeyBundleIsStoredOnlyUnderAPinnedSignedEpoch).
        let vkIssuerSeed = Data((0..<32).map { UInt8($0 + 61) })
        let vkIssuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(vkIssuerSeed)
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(Network.baseURL), issuerPublicKey: vkIssuerPub, pubRecovery: nil)
        let vkNow = UInt64(Date().timeIntervalSince1970)
        let vkEpoch = try makeSignedEpoch(
            seed: vkIssuerSeed, pub: vkIssuerPub,
            epPk: try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 67) })).publicKey,
            kid: "epround200000001", issued: vkNow - 60, expires: vkNow + 3540
        )
        let baseVk = VaultKeysOut(
            user_id: uid,
            has_secret_key: false,
            pub_user_kem: TnoCrypto.b64uEncode(userKp.publicKey),
            pub_user_sign: TnoCrypto.b64uEncode(ownEdPub),
            wrapped_user_keys: TnoCrypto.b64uEncode(wrappedUser),
            family_keys: [baseFk],
            vault_epoch: epochJSONValue(vkEpoch)
        )

        /// The family's copy is refused, nothing of it is held, and the family is named.
        func assertRefused(_ keys: VaultKeysOut, _ what: String) throws {
            XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(keys, muk: muk), 0, what)
            XCTAssertFalse(VaultCustody.hasBundle(fid), what)
            XCTAssertEqual(VaultUnlockPrompt.shared.blockOf(fid), .unreadable, what)
            VaultUnlockPrompt.shared.clear()
        }

        // Missing signature rejected
        var missingSigFk = baseFk
        missingSigFk.signature = nil
        var missingSigVk = baseVk
        missingSigVk.family_keys = [missingSigFk]
        try assertRefused(missingSigVk, "missing signature")

        // Spoofed self-signed signer_pub_user_sign rejected (strictly pinned to ownEdPub)
        let rogueSeed = Data((0..<32).map { UInt8($0 + 99) })
        let roguePub = try TnoCrypto.ed25519PublicKeyFromSeed(rogueSeed)
        let rogueSig = try TnoCrypto.ed25519Sign(rogueSeed, sigMsg)
        var spoofedFk = baseFk
        spoofedFk.signer_pub_user_sign = TnoCrypto.b64uEncode(roguePub)
        spoofedFk.signature = TnoCrypto.b64uEncode(rogueSig)
        var spoofedVk = baseVk
        spoofedVk.family_keys = [spoofedFk]
        try assertRefused(spoofedVk, "spoofed signer")

        // Mismatched fk.pub_vault rejected
        let wrongPvPub = try TnoCrypto.xwingKeygenDerand(Data(repeating: 0x5a, count: 32)).publicKey
        var badPvFk = baseFk
        badPvFk.pub_vault = TnoCrypto.b64uEncode(wrongPvPub)
        var badPvVk = baseVk
        badPvVk.family_keys = [badPvFk]
        try assertRefused(badPvVk, "mismatched pub_vault")

        // Empty family_keys with MUK still unlocks VK_Journal
        var emptyFamVk = baseVk
        emptyFamVk.family_keys = []
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(emptyFamVk, muk: muk, appLockEnabled: true), 0)
        XCTAssertTrue(VaultCustody.hasJournalKey(uid))

        // Valid unlock + Mode B export/lock/restore + offline 0x04 projectJournal
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(baseVk, muk: muk, appLockEnabled: true), 1)
        let encryptedProse = try XCTUnwrap(VaultCustody.encryptJournalText(authorUserId: uid, entryDateIso: "2026-11-30", plaintext: "Offline 0x04 diary note", familyId: "f1", memberId: "p1"))
        let exported = try XCTUnwrap(VaultCustody.exportForAppLock())
        VaultCustody.lockInMemory()
        XCTAssertFalse(VaultCustody.hasBundle(fid))
        XCTAssertFalse(VaultCustody.hasJournalKey(uid))
        XCTAssertTrue(VaultCustody.restoreFromAppLock(exported))
        XCTAssertTrue(VaultCustody.hasBundle(fid))
        XCTAssertTrue(VaultCustody.hasJournalKey(uid))

        let upsert = JournalEntryUpsert(
            member_id: "mem-1",
            entry_date: "2026-11-30",
            text: "",
            encrypted_text: encryptedProse,
            mood: 4,
            tags: ["relaxed"],
            record_ids: []
        )
        let upsertJson = String(decoding: try JSONEncoder().encode(upsert), as: UTF8.self)
        let pending = OfflineQueue.PendingWrite(
            idempotencyKey: "12345678-1234-1234-1234-1234567890ab",
            kind: "journal_entry",
            familyId: fid,
            pathSuffix: "journal-entries",
            bodyJson: upsertJson,
            capturedAtEpochMs: 1_700_000_000_000,
            method: "PUT"
        )
        let projected = projectJournal([], [pending], fid, "mem-1", authorUserId: uid)
        XCTAssertEqual(projected.first?.text, "Offline 0x04 diary note")

        // Epoch window (>86400s, issuedAt=0), TOFU issuer pin, [-900, 900] skew clamp & rollback guard
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let epPk = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 3) })).publicKey
        func makeEpoch(seed: Data, pub: Data, kid: String, issued: UInt64, expires: UInt64) throws -> TnoCrypto.SignedGrantEpochWire {
            var iBe = issued.bigEndian, eBe = expires.bigEndian
            let msg = Data("dm-grant-epoch-v1|".utf8) + Data(kid.utf8) + Data(bytes: &iBe, count: 8) + Data(bytes: &eBe, count: 8) + epPk
            let sig = try TnoCrypto.ed25519Sign(seed, msg)
            return TnoCrypto.SignedGrantEpochWire(
                kid: kid,
                issuedAt: issued,
                expiresAt: expires,
                publicKeyB64u: TnoCrypto.b64uEncode(epPk),
                issuerPublicKeyB64u: TnoCrypto.b64uEncode(pub),
                signatureB64u: TnoCrypto.b64uEncode(sig)
            )
        }
        XCTAssertThrowsError(try TnoCrypto.verifyGrantEpoch(makeEpoch(seed: edSeed, pub: ownEdPub, kid: "wide0001", issued: nowSec, expires: nowSec + 86_401), nowSec: nowSec))
        XCTAssertThrowsError(try TnoCrypto.verifyGrantEpoch(makeEpoch(seed: edSeed, pub: ownEdPub, kid: "zero0001", issued: 0, expires: 3600), nowSec: nowSec))

        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(Network.baseURL), issuerPublicKey: ownEdPub, pubRecovery: nil)
        let ep1 = try makeEpoch(seed: edSeed, pub: ownEdPub, kid: "ep000001", issued: nowSec - 1000, expires: nowSec + 2600)
        VaultCustody.cacheEpoch(ep1, dateHeader: "Sun, 06 Nov 1994 08:49:37 GMT")
        XCTAssertEqual(VaultCustody.currentEpochForTest(), ep1)
        XCTAssertEqual(VaultCustody.currentClockSkewSecForTest(), -900)
        XCTAssertEqual(VaultCustody.pinnedIssuerForTest(), ownEdPub)

        let epRogue = try makeEpoch(seed: rogueSeed, pub: roguePub, kid: "ep000002", issued: nowSec - 1000, expires: nowSec + 2600)
        VaultCustody.cacheEpoch(epRogue)
        XCTAssertEqual(VaultCustody.currentEpochForTest(), ep1)

        let epAdvance = try makeEpoch(seed: edSeed, pub: ownEdPub, kid: "ep000003", issued: nowSec - 800, expires: nowSec + 2800)
        VaultCustody.cacheEpoch(epAdvance)
        let epRollback = try makeEpoch(seed: edSeed, pub: ownEdPub, kid: "ep000000", issued: nowSec - 4500, expires: nowSec - 900)
        VaultCustody.cacheEpoch(epRollback)
        XCTAssertEqual(VaultCustody.currentEpochForTest(), epAdvance)
    }

    // MARK: - Always-OPAQUE, Recovery Escrow and Family-Scoping Hardening Tests

    /// The wire shape of `vault_epoch` (what `VaultCustody.parseEpochDict` reads).
    private func epochJSONValue(_ ep: TnoCrypto.SignedGrantEpochWire) -> [String: JSONValue] {
        [
            "kid": .string(ep.kid),
            "issued_at": .number(Double(ep.issuedAt)),
            "expires_at": .number(Double(ep.expiresAt)),
            "public_key": .string(ep.publicKeyB64u),
            "issuer_public_key": .string(ep.issuerPublicKeyB64u),
            "signature": .string(ep.signatureB64u),
        ]
    }

    private func makeSignedEpoch(seed: Data, pub: Data, epPk: Data, kid: String, issued: UInt64, expires: UInt64) throws -> TnoCrypto.SignedGrantEpochWire {
        var iBe = issued.bigEndian, eBe = expires.bigEndian
        let msg = Data("dm-grant-epoch-v1|".utf8) + Data(kid.utf8) + Data(bytes: &iBe, count: 8) + Data(bytes: &eBe, count: 8) + epPk
        let sig = try TnoCrypto.ed25519Sign(seed, msg)
        return TnoCrypto.SignedGrantEpochWire(
            kid: kid,
            issuedAt: issued,
            expiresAt: expires,
            publicKeyB64u: TnoCrypto.b64uEncode(epPk),
            issuerPublicKeyB64u: TnoCrypto.b64uEncode(pub),
            signatureB64u: TnoCrypto.b64uEncode(sig)
        )
    }

    func testGrantEpochRejectsSelfSignedAndExpiredEpochs() throws {
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let pinnedSeed = Data((0..<32).map { UInt8($0 + 11) })
        let pinnedPub = try TnoCrypto.ed25519PublicKeyFromSeed(pinnedSeed)
        let rogueSeed = Data((0..<32).map { UInt8($0 + 77) })
        let roguePub = try TnoCrypto.ed25519PublicKeyFromSeed(rogueSeed)
        let epPk = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 5) })).publicKey

        // Self-signed epoch under rogue key rejected when pinned to pinnedPub
        let selfSigned = try makeSignedEpoch(seed: rogueSeed, pub: roguePub, epPk: epPk, kid: "rogue001", issued: nowSec - 60, expires: nowSec + 3540)
        XCTAssertThrowsError(try TnoCrypto.verifyGrantEpoch(selfSigned, pinnedIssuerPublicKey: pinnedPub, nowSec: nowSec))

        // Low-epoch-number expiry bypass (expires_at <= 1e9) is removed: must be rejected
        let lowExpiry = try makeSignedEpoch(seed: pinnedSeed, pub: pinnedPub, epPk: epPk, kid: "0011223344556677", issued: 100, expires: 500)
        XCTAssertThrowsError(try TnoCrypto.verifyGrantEpoch(lowExpiry, pinnedIssuerPublicKey: pinnedPub, nowSec: nowSec))

        // Recently expired epoch (past 300s skew allowance) rejected
        let expired = try makeSignedEpoch(seed: pinnedSeed, pub: pinnedPub, epPk: epPk, kid: "expired1", issued: nowSec - 4000, expires: nowSec - 400)
        XCTAssertThrowsError(try TnoCrypto.verifyGrantEpoch(expired, pinnedIssuerPublicKey: pinnedPub, nowSec: nowSec))
    }

    func testServerKeyPinMismatchRejectedAndPinSurvivesLogout() throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()

        let customUrl = URL(string: "https://selfhosted.example.test:8443/")!
        let origin = VaultCustody.canonicalOrigin(customUrl)
        let issuerSeedA = Data((0..<32).map { UInt8($0 + 15) })
        let issuerPubA = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeedA)
        let issuerSeedB = Data((0..<32).map { UInt8($0 + 45) })
        let issuerPubB = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeedB)
        let recPubA = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 21) })).publicKey
        let recPubB = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 61) })).publicKey

        // First-time custom host requires explicit confirmation; cannot cache epochs or seal escrow beforehand
        let initial = try VaultCustody.evaluateServerKeys(issuerPublicKey: issuerPubA, pubRecovery: recPubA, baseURL: customUrl)
        if case .needsConfirmation(let gotOrigin, let fp, let gotIssuer, _, let reason) = initial {
            XCTAssertEqual(reason, .firstUse)
            XCTAssertEqual(gotOrigin, origin)
            XCTAssertEqual(gotIssuer, issuerPubA)
            XCTAssertEqual(fp, try TnoCrypto.serverKeyFingerprint(issuerPk: issuerPubA, pubRecovery: recPubA))
        } else {
            XCTFail("Expected .needsConfirmation for unpinned host, got \(initial)")
        }
        // Without a recovery key it shows what web and the server-fingerprint command show.
        if case .needsConfirmation(_, let fp, _, _, _) = try VaultCustody.evaluateServerKeys(
            issuerPublicKey: issuerPubA, pubRecovery: nil, baseURL: customUrl
        ) {
            XCTAssertEqual(fp, TnoCrypto.b64uEncode(issuerPubA))
        } else {
            XCTFail("Expected .needsConfirmation without a recovery key")
        }
        XCTAssertThrowsError(try VaultCustody.verifyRecoveryKeyAgainstPin(recPubA, baseURL: customUrl))

        // Confirm pin -> verified
        try VaultCustody.confirmServerKeyPin(origin: origin, issuerPublicKey: issuerPubA, pubRecovery: recPubA)
        XCTAssertNoThrow(try VaultCustody.verifyRecoveryKeyAgainstPin(recPubA, baseURL: customUrl))

        // Logout (`clearAll()`) MUST preserve the server-key pin
        VaultCustody.clearAll()
        XCTAssertEqual(VaultCustody.pinnedIssuerForTest(baseURL: customUrl), issuerPubA)

        // Mismatched issuer or pub_recovery after logout is hard-refused with exact contract message
        let issuerMismatch = try VaultCustody.evaluateServerKeys(issuerPublicKey: issuerPubB, pubRecovery: recPubA, baseURL: customUrl)
        XCTAssertEqual(issuerMismatch, .mismatch(VaultCustody.pinMismatchMessage))
        let recMismatch = try VaultCustody.evaluateServerKeys(issuerPublicKey: issuerPubA, pubRecovery: recPubB, baseURL: customUrl)
        XCTAssertEqual(recMismatch, .mismatch(VaultCustody.pinMismatchMessage))
        XCTAssertThrowsError(try VaultCustody.verifyRecoveryKeyAgainstPin(recPubB, baseURL: customUrl))

        // Populated hosted pin hard-verifies issuer & pub_recovery without TOFU
        let hostedUrl = URL(string: "https://app.example.com/")!
        VaultCustody.setBundledPinsOverrideForTest([
            "app.example.com": VaultCustody.HostedPinEntry(
                issuer_ed25519_b64u: TnoCrypto.b64uEncode(issuerPubA),
                recovery_xwing_sha256_hex: TnoCrypto.bytesToHex(TnoCrypto.sha256(recPubA))
            ),
        ])
        if case .verified = try VaultCustody.evaluateServerKeys(issuerPublicKey: issuerPubA, pubRecovery: recPubA, baseURL: hostedUrl) {
            // ok
        } else {
            XCTFail("Expected populated hosted pin to verify")
        }
        XCTAssertEqual(
            try VaultCustody.evaluateServerKeys(issuerPublicKey: issuerPubB, pubRecovery: recPubA, baseURL: hostedUrl),
            .mismatch(VaultCustody.pinMismatchMessage)
        )
    }

    func test428NamingDifferentFamilySendsNoKeys() async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-428.localhost/")!
        let famA = "11111111-2222-3333-4444-555555555555"
        let famB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let issuerSeed = Data((0..<32).map { UInt8($0 + 19) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let epPk = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 23) })).publicKey
        let ep = try makeSignedEpoch(seed: issuerSeed, pub: issuerPub, epPk: epPk, kid: "ep428001", issued: nowSec - 60, expires: nowSec + 3540)
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: nil)
        // Before the keys: signing out wipes them.
        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        try tokens.save(TokenPair(access_token: "test-access-428", refresh_token: "test-refresh-428", token_type: "bearer"))
        defer { tokens.clear() }
        try VaultCustody.storeBundles([
            TnoCrypto.VaultKeyBundle(familyId: famA, keyEpoch: 1, dkStandard: Data(repeating: 0x11, count: 32), dkPrivate: nil, privVaultSeed: Data(repeating: 0x12, count: 32), privVaultPrivateSeed: nil),
            TnoCrypto.VaultKeyBundle(familyId: famB, keyEpoch: 1, dkStandard: Data(repeating: 0x22, count: 32), dkPrivate: nil, privVaultSeed: Data(repeating: 0x23, count: 32), privVaultPrivateSeed: nil),
        ], epoch: ep, appLockEnabled: true, baseURL: baseUrl)

        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })

        // Server returns 428 naming famB for a request addressing famA -> client must NOT retry with famB keys
        TnoStubURLProtocol.handler = { _ in
            let body = #"{"detail":{"code":"vault_locked","family_id":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}}"#
            return (428, "application/json", Data(body.utf8))
        }
        do {
            _ = try await api.members(famA)
            XCTFail("Expected HTTP 428 error when server names a different family")
        } catch let err as ApiError {
            XCTAssertEqual(err.status, 428)
        }
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 1, "Must not retry 428 naming a different family")

        // Non-family path (`/auth/me`) returning 428 naming famB -> must send NO X-Vault-Grant and NOT retry
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in
            let body = #"{"detail":{"code":"vault_locked","family_id":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}}"#
            return (428, "application/json", Data(body.utf8))
        }
        do {
            _ = try await api.me()
            XCTFail("Expected HTTP 428 error on non-family path")
        } catch let err as ApiError {
            XCTAssertEqual(err.status, 428)
        }
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 1)
        XCTAssertNil(TnoStubURLProtocol.captured.first?.headers["X-Vault-Grant"])
    }

    func testAlwaysOpaqueLoginAndSignupNeverSendPassword() async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-opaque.localhost/")!
        let secretPassword = "Tr0ub4dor&3-NeverOnWire!"
        let email = "patient@example.test"
        let fid = "11111111-2222-3333-4444-555555555555"
        let uid = "00000000-0000-0000-0000-000000000001"

        // Pin server keys so escrow sealing succeeds during sign-up
        let issuerSeed = Data((0..<32).map { UInt8($0 + 31) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let recPub = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 41) })).publicKey
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: recPub)

        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        defer { tokens.clear() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })
        let repo = DossierMDRepository(api: api, tokens: tokens)

        // 1. Login: must hit `/auth/opaque/login/start` and NEVER `/auth/login`, and never include password
        TnoStubURLProtocol.handler = { req in
            let path = req.url?.path ?? ""
            if path.hasSuffix("/auth/opaque/login/start") {
                return (401, "application/json", Data(#"{"detail":"invalid credentials"}"#.utf8))
            }
            XCTFail("Unexpected endpoint called during login: \(path)")
            return (500, "application/json", Data(#"{"detail":"unexpected"}"#.utf8))
        }
        do {
            _ = try await repo.login(email: email, password: secretPassword)
            XCTFail("Expected 401 from stubbed OPAQUE login start")
        } catch let err as ApiError {
            XCTAssertEqual(err.status, 401)
        }
        XCTAssertEqual(TnoStubURLProtocol.captured.map(\.path), ["/auth/opaque/login/start"])
        for req in TnoStubURLProtocol.captured {
            XCTAssertFalse(req.bodyText.contains(secretPassword), "Password leaked in login request body")
            for (_, v) in req.headers {
                XCTAssertFalse(v.contains(secretPassword), "Password leaked in login request header")
            }
        }

        // 2. Sign-up: must hit `/auth/opaque/register/start` -> `/finish` and NEVER `/auth/register`, and never include password
        TnoStubURLProtocol.reset()
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "tno_crypto_vectors_v1", withExtension: "json"))
        let f = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        let regEvaluatedHex = f.opaque_rfc9807_v2.argon2id.reg_evaluated
        let serverStaticPubHex = f.opaque_rfc9807_v2.argon2id.server_static_pub
        var capturedFinishBody: Data?
        TnoStubURLProtocol.handler = { req in
            let path = req.url?.path ?? ""
            if path.hasSuffix("/auth/opaque/register/start") {
                let startJson: [String: Any] = [
                    "ceremony_id": "ceremony-reg-00000001",
                    "user_id": uid,
                    "family_id": fid,
                    "evaluated_element": TnoCrypto.b64uEncode(try! TnoCrypto.hexToBytes(regEvaluatedHex)),
                    "server_public_key": TnoCrypto.b64uEncode(try! TnoCrypto.hexToBytes(serverStaticPubHex)),
                    "recovery_escrow_enabled": true,
                    "pub_recovery": TnoCrypto.b64uEncode(recPub),
                    "verification_required": true,
                ]
                return (200, "application/json", try! JSONSerialization.data(withJSONObject: startJson))
            }
            if path.hasSuffix("/auth/opaque/register/finish") {
                capturedFinishBody = TnoStubURLProtocol.readBody(req)
                // Return 409 after capturing the full OPAQUE finish payload so we don't need full loadSession stubs
                return (409, "application/json", Data(#"{"detail":"captured"}"#.utf8))
            }
            XCTFail("Unexpected endpoint called during sign-up: \(path)")
            return (500, "application/json", Data(#"{"detail":"unexpected"}"#.utf8))
        }
        let acceptance = AccountAcceptanceRequest(
            age_confirmed: true,
            health_consent_version: "2026-01",
            health_data_consent: true,
            privacy_version: "2026-01",
            terms_accepted: true,
            terms_version: "2026-01",
            timezone: "UTC"
        )
        // The start asks for the emailed code: the finish waits for it and carries it.
        let pending = try await repo.startSignup(
            email: email,
            password: secretPassword,
            displayName: "Patient",
            familyName: "Family",
            country: "US",
            acceptance: acceptance
        )
        XCTAssertTrue(pending.needsCode)
        XCTAssertEqual(TnoStubURLProtocol.captured.map(\.path), ["/auth/opaque/register/start"])
        do {
            _ = try await repo.finishSignup(pending, emailCode: "123 456")
            XCTFail("Expected stubbed 409 after finish capture")
        } catch let err as ApiError {
            XCTAssertEqual(err.status, 409)
        }
        XCTAssertEqual(
            TnoStubURLProtocol.captured.map(\.path),
            ["/auth/opaque/register/start", "/auth/opaque/register/finish"]
        )
        for req in TnoStubURLProtocol.captured {
            XCTAssertFalse(req.bodyText.contains(secretPassword), "Password leaked in sign-up request body")
            for (_, v) in req.headers {
                XCTAssertFalse(v.contains(secretPassword), "Password leaked in sign-up request header")
            }
        }
        let finData = try XCTUnwrap(capturedFinishBody)
        let finObj = try JSONDecoder().decode(OpaqueRegisterFinishIn.self, from: finData)
        XCTAssertEqual(finObj.email_code, "123456")
        let opaqueRecordBytes = try TnoCrypto.b64uDecode(finObj.opaque_record)
        XCTAssertEqual(opaqueRecordBytes.count, TnoCrypto.opaqueRecordLen)
        XCTAssertEqual(opaqueRecordBytes.first, TnoCrypto.opaqueRecordVersion)
        let recWrappedB64 = try XCTUnwrap(finObj.recovery_wrapped)
        let recWrappedBytes = try TnoCrypto.b64uDecode(recWrappedB64)
        XCTAssertEqual(recWrappedBytes.count, TnoCrypto.recoveryWrapV4BlobLen)
        XCTAssertEqual(recWrappedBytes.first, TnoCrypto.recoveryWrapV4Version)
        let escrowB64 = try XCTUnwrap(finObj.recovery_hsm_wrapped)
        XCTAssertEqual(try TnoCrypto.b64uDecode(escrowB64).count, 1286)
        // The server refuses a sign-up without both key commitments (422).
        XCTAssertEqual(try TnoCrypto.b64uDecode(finObj.kc_std).count, KeyCommitment.commitmentLen)
        XCTAssertEqual(try TnoCrypto.b64uDecode(finObj.kc_priv).count, KeyCommitment.commitmentLen)
        XCTAssertNotEqual(finObj.kc_std, finObj.kc_priv)
    }

    /// Once the finish has made the account, its one-time recovery phrase comes back whatever
    /// happens next on this device. Here the key epoch cannot be read, so the keys cannot be kept:
    /// the session is dropped and the person signs in after saving the phrase.
    /// TWIN: Android SignUpPhraseSafetyTest.
    func testSignUpKeepsThePhraseWhenTheDeviceCannotKeepTheSession() async throws {
        try await signUpWithoutAKeyEpoch { outcome, tokens in
            XCTAssertFalse(tokens.hasSession(), "no keys, no session")
            // The key epoch could not be read, so the server key check refused the keys: its own
            // warning is kept. (An unsigned simulator fails earlier, at the keychain, with none.)
            if let problem = outcome.keyProblem {
                XCTAssertEqual(problem, VaultCustody.ServerKeyUnverifiedError().errorDescription)
            }
            XCTAssertEqual(SIGNUP_SIGN_IN_AFTER, "Your account was created. Sign in to continue.")
        }
    }

    /// The answer lands after someone else signed in on this phone: the phrase still comes back, and
    /// that login keeps its own session. TWIN: Android NextLoginTest.
    func testALateSignUpKeepsItsPhraseAndLeavesTheNextLoginAlone() async throws {
        let next = TokenPair(access_token: "next-access", refresh_token: "next-refresh", token_type: "bearer")
        try await signUpWithoutAKeyEpoch(duringFinish: { try! $0.save(next) }) { outcome, tokens in
            XCTAssertNil(outcome.keyProblem)
            XCTAssertEqual(tokens.accessToken(), "next-access")
            XCTAssertEqual(tokens.refreshToken(), "next-refresh")
            XCTAssertFalse(VaultCustody.hasBundle("11111111-2222-3333-4444-555555555555"))
        }
    }

    private func signUpWithoutAKeyEpoch(
        duringFinish: @escaping (TokenStore) -> Void = { _ in },
        check: (DossierMDRepository.OpaqueRegisterOutcome, TokenStore) -> Void
    ) async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-signup-phrase.localhost/")!
        let fid = "11111111-2222-3333-4444-555555555555"
        let uid = "00000000-0000-0000-0000-000000000001"
        let issuerSeed = Data((0..<32).map { UInt8($0 + 31) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let recPub = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 41) })).publicKey
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: recPub)

        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        defer { tokens.clear() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })
        let repo = DossierMDRepository(api: api, tokens: tokens)

        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "tno_crypto_vectors_v1", withExtension: "json"))
        let f = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        let regEvaluatedHex = f.opaque_rfc9807_v2.argon2id.reg_evaluated
        let serverStaticPubHex = f.opaque_rfc9807_v2.argon2id.server_static_pub
        TnoStubURLProtocol.handler = { req in
            let path = req.url?.path ?? ""
            if path.hasSuffix("/auth/opaque/register/start") {
                let startJson: [String: Any] = [
                    "ceremony_id": "ceremony-reg-00000002",
                    "user_id": uid,
                    "family_id": fid,
                    "evaluated_element": TnoCrypto.b64uEncode(try! TnoCrypto.hexToBytes(regEvaluatedHex)),
                    "server_public_key": TnoCrypto.b64uEncode(try! TnoCrypto.hexToBytes(serverStaticPubHex)),
                    "recovery_escrow_enabled": true,
                    "pub_recovery": TnoCrypto.b64uEncode(recPub),
                    "verification_required": true,
                ]
                return (200, "application/json", try! JSONSerialization.data(withJSONObject: startJson))
            }
            if path.hasSuffix("/auth/opaque/register/finish") {
                duringFinish(tokens)
                return (200, "application/json", Data(#"{"access_token":"a-new","refresh_token":"r-new","token_type":"bearer"}"#.utf8))
            }
            // The key epoch read fails after the account was made.
            return (503, "application/json", Data(#"{"detail":"unavailable"}"#.utf8))
        }
        let acceptance = AccountAcceptanceRequest(
            age_confirmed: true,
            health_consent_version: "2026-01",
            health_data_consent: true,
            privacy_version: "2026-01",
            terms_accepted: true,
            terms_version: "2026-01",
            timezone: "UTC"
        )
        let pending = try await repo.startSignup(email: "new@example.test", password: "Tr0ub4dor&3-NeverOnWire!",
                                                 displayName: "Patient", familyName: "Family", country: "US",
                                                 acceptance: acceptance)

        let outcome = try await repo.finishSignup(pending, emailCode: "123456")

        XCTAssertTrue(outcome.signInRequired)
        XCTAssertNil(outcome.session)
        XCTAssertEqual(outcome.recoveryPhrase.split(separator: " ").count, 24)
        check(outcome, tokens)
    }

    func testOpaqueRfc9807NfkcAndRecoveryWrapV4() throws {
        // 1. NFKC password normalization parity (NFD vs NFC, ligature vs ASCII)
        let detBlind = TnoCrypto.BigUInt(hex: "112233445566778899aabbccddeeff00112233445566778899aabbccddeeff01")
        let (_, blindedNfd) = try TnoCrypto.oprfBlind(password: "caf\u{0065}\u{0301}", detBlind: detBlind)
        let (_, blindedNfc) = try TnoCrypto.oprfBlind(password: "caf\u{00E9}", detBlind: detBlind)
        XCTAssertEqual(blindedNfd, blindedNfc)

        let (_, blindedLig) = try TnoCrypto.oprfBlind(password: "\u{FB01}le", detBlind: detBlind)
        let (_, blindedAscii) = try TnoCrypto.oprfBlind(password: "file", detBlind: detBlind)
        XCTAssertEqual(blindedLig, blindedAscii)

        // 2. 31-character Secret Key normalization & separation
        let sk = "DM3-234567-ABCDEF-GHJKLM-NPQRST"
        XCTAssertEqual(sk.count, 31)
        let (_, bSk1) = try TnoCrypto.oprfBlind(password: "pass", secretKey: sk, detBlind: detBlind)
        let (_, bSk2) = try TnoCrypto.oprfBlind(password: "pass", secretKey: "dm3234567abcdefghjklmnpqrst", detBlind: detBlind)
        let (_, bNoSk) = try TnoCrypto.oprfBlind(password: "pass", secretKey: nil, detBlind: detBlind)
        XCTAssertEqual(bSk1, bSk2)
        XCTAssertNotEqual(bSk1, bNoSk)

        // 3. Reject legacy 288-byte v1 KE2
        let loginState = try TnoCrypto.opaqueClientStartLogin(password: "pass", userIdentity: "patient@example.com")
        XCTAssertEqual(loginState.ke1.count, TnoCrypto.opaqueKe1Len)
        XCTAssertThrowsError(try TnoCrypto.opaqueClientFinishLogin(loginState, ke2: Data(repeating: 0, count: 288)))

        // 4. Recovery Wrap 0x04 Argon2id (173 B) round-trip + NFKC + tamper rejection
        let fid = "11111111-2222-3333-4444-555555555555"
        let bundle = Data((0..<128).map { UInt8($0 &+ 17) })
        let recoveryKey = VaultCustody.generateRecoveryPhrase24()
        let wrapped = try TnoCrypto.wrapRecoveryKeyV4(recoveryKey: recoveryKey, familyId: fid, vkBundle: bundle)
        XCTAssertEqual(wrapped.count, 173)
        XCTAssertEqual(wrapped[0], 0x04)

        let unwrapped = try TnoCrypto.unwrapRecoveryKeyV4(
            recoveryKey: "  " + recoveryKey.uppercased().replacingOccurrences(of: " ", with: "   ") + "\n",
            familyId: fid.uppercased(),
            blob: wrapped
        )
        XCTAssertEqual(unwrapped, bundle)

        // Wrong recovery key, wrong family AAD, or legacy 0x03 version byte must fail
        XCTAssertThrowsError(try TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: "wrong recovery key", familyId: fid, blob: wrapped))
        XCTAssertThrowsError(try TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: recoveryKey, familyId: "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", blob: wrapped))
        var legacyVersion = wrapped
        legacyVersion[0] = 0x03
        XCTAssertThrowsError(try TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: recoveryKey, familyId: fid, blob: legacyVersion))
    }

    // MARK: - Grant, Background-Write and Journal Hardening Tests

    private func openVaultGrantForTest(
        _ headerValue: String,
        epochKp: TnoCrypto.XWingKeyPair,
        bearerToken: String,
        method: String,
        path: String
    ) throws -> (flags: UInt8, dkStandard: Data, dkPrivate: Data?, privVaultSeed: Data?, privVaultPrivateSeed: Data?) {
        let raw = try TnoCrypto.b64uDecode(headerValue)
        XCTAssertEqual(raw[0], 1)
        let kidBytes = Data(raw[1..<17])
        let tsBytes = Data(raw[17..<25])
        let kemCtEnd = 25 + TnoCrypto.xwingCtLen
        let kemCt = Data(raw[25..<kemCtEnd])
        let nonce = Data(raw[kemCtEnd..<(kemCtEnd + 12)])
        let ct = Data(raw[(kemCtEnd + 12)..<raw.count])

        let ss = try TnoCrypto.xwingDecaps(kemCt, epochKp)
        let tokenHash = TnoCrypto.sha256(Data(bearerToken.utf8))
        let cleanPath = path.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? path
        let aad = Data("dm-vault-grant-v1|".utf8) + kidBytes + tsBytes + tokenHash + Data("|\(method.trimmingCharacters(in: .whitespaces).uppercased())|\(cleanPath)".utf8)
        let aeadKey = TnoCrypto.hkdfSha256(ikm: ss, salt: nil, info: Data("dm-grant-aead-v1|".utf8) + aad, length: 32)
        let pt = try TnoCrypto.aesGcmDecrypt(key: aeadKey, nonce: nonce, ciphertextAndTag: ct, aad: aad)
        XCTAssertEqual(pt[0], 1)
        let flags = pt[19]
        var off = 20
        let dkStd = Data(pt[off..<(off + 32)]); off += 32
        var dkPriv: Data? = nil
        if (flags & 0x01) != 0 { dkPriv = Data(pt[off..<(off + 32)]); off += 32 }
        var pvSeed: Data? = nil
        if (flags & 0x02) != 0 { pvSeed = Data(pt[off..<(off + 32)]); off += 32 }
        var pvpSeed: Data? = nil
        if (flags & 0x04) != 0 { pvpSeed = Data(pt[off..<(off + 32)]); off += 32 }
        XCTAssertEqual(off, pt.count)
        return (flags, dkStd, dkPriv, pvSeed, pvpSeed)
    }

    func testMinimalVaultGrantAnd428SingleRetry() async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-grant.localhost/")!
        let famA = "11111111-2222-3333-4444-555555555551"
        let famB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        let bearer = "test-access-a"
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let issuerSeed = Data((0..<32).map { UInt8($0 + 21) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let epochKp = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 27) }))
        let ep = try makeSignedEpoch(seed: issuerSeed, pub: issuerPub, epPk: epochKp.publicKey, kid: "epgr000000000001", issued: nowSec - 60, expires: nowSec + 3540)

        let dkStd = Data(repeating: 0x11, count: 32)
        let dkPriv = Data(repeating: 0x22, count: 32)
        let pvSeed = Data(repeating: 0x33, count: 32)
        let pvpSeed = Data(repeating: 0x44, count: 32)

        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: nil)
        // Before the keys: signing out wipes them.
        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        try tokens.save(TokenPair(access_token: bearer, refresh_token: "test-refresh-a", token_type: "bearer"))
        defer { tokens.clear() }
        try VaultCustody.storeBundles([
            TnoCrypto.VaultKeyBundle(familyId: famA, keyEpoch: 1, dkStandard: dkStd, dkPrivate: dkPriv, privVaultSeed: pvSeed, privVaultPrivateSeed: pvpSeed),
        ], epoch: ep, appLockEnabled: true, baseURL: baseUrl)

        // 1. Default X-Vault-Grant carries ONLY dk_standard (flags == 0x00)
        let defaultGrant = try XCTUnwrap(
            VaultCustody.grantHeaderForRequest(rawPath: "/families/\(famA)/members", method: "GET", bearerToken: bearer, baseURL: baseUrl)
        )
        let openedDefault = try openVaultGrantForTest(defaultGrant, epochKp: epochKp, bearerToken: bearer, method: "GET", path: "/families/\(famA)/members")
        XCTAssertEqual(openedDefault.flags, 0x00)
        XCTAssertEqual(openedDefault.dkStandard, dkStd)
        XCTAssertNil(openedDefault.dkPrivate)
        XCTAssertNil(openedDefault.privVaultSeed)
        XCTAssertNil(openedDefault.privVaultPrivateSeed)

        // 2. 428 vault_private_key_required triggers a single retry with flags == 0x01 and succeeds
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })

        var attempt = 0
        TnoStubURLProtocol.handler = { _ in
            attempt += 1
            if attempt == 1 {
                let body = #"{"detail":{"code":"vault_private_key_required","family_id":"11111111-2222-3333-4444-555555555551"}}"#
                return (428, "application/json", Data(body.utf8))
            }
            return (200, "application/json", Data("[]".utf8))
        }
        _ = try await api.members(famA)
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 2)
        let firstGrant = try openVaultGrantForTest(
            try XCTUnwrap(TnoStubURLProtocol.captured[0].headers["X-Vault-Grant"]),
            epochKp: epochKp, bearerToken: bearer, method: "GET", path: "/families/\(famA)/members"
        )
        XCTAssertEqual(firstGrant.flags, 0x00)
        let retryGrant = try openVaultGrantForTest(
            try XCTUnwrap(TnoStubURLProtocol.captured[1].headers["X-Vault-Grant"]),
            epochKp: epochKp, bearerToken: bearer, method: "GET", path: "/families/\(famA)/members"
        )
        XCTAssertEqual(retryGrant.flags, 0x01)
        XCTAssertEqual(retryGrant.dkPrivate, dkPriv)
        XCTAssertNil(retryGrant.privVaultSeed)

        // 3. Family scoping preserved: 428 vault_private_key_required naming famB on famA path MUST NOT retry
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in
            let body = #"{"detail":{"code":"vault_private_key_required","family_id":"\#(famB)"}}"#
            return (428, "application/json", Data(body.utf8))
        }
        do {
            _ = try await api.members(famA)
            XCTFail("Expected 428 on mismatched family_id")
        } catch let err as ApiError {
            XCTAssertEqual(err.status, 428)
        }
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 1)
    }

    func testBackgroundBatchUploadOmitsVaultGrant() async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-rekey.localhost/")!
        let fid = "11111111-2222-3333-4444-555555555555"
        let bearer = "test-access-b"
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let issuerSeed = Data((0..<32).map { UInt8($0 + 35) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let epPk = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 37) })).publicKey
        let ep = try makeSignedEpoch(seed: issuerSeed, pub: issuerPub, epPk: epPk, kid: "eprk000000000001", issued: nowSec - 60, expires: nowSec + 3540)
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: nil)
        // Before the keys: signing out wipes them.
        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        try tokens.save(TokenPair(access_token: bearer, refresh_token: "test-refresh-b", token_type: "bearer"))
        defer { tokens.clear() }
        try VaultCustody.storeBundles([
            TnoCrypto.VaultKeyBundle(familyId: fid, keyEpoch: 1, dkStandard: Data(repeating: 0x11, count: 32), dkPrivate: Data(repeating: 0x22, count: 32), privVaultSeed: Data(repeating: 0x33, count: 32), privVaultPrivateSeed: nil),
        ], epoch: ep, appLockEnabled: true, baseURL: baseUrl)

        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })

        TnoStubURLProtocol.handler = { _ in (200, "application/json", Data("[]".utf8)) }
        _ = try await api.batch(fid, MeasurementBatch(source: "device", source_id: nil, measurements: []))
        let cap = try XCTUnwrap(TnoStubURLProtocol.captured.first)
        XCTAssertNil(cap.headers["X-Vault-Grant"], "Background /measurements/batch MUST NOT attach X-Vault-Grant")
        // The server takes a keyless batch only from a request that says so on the wire.
        XCTAssertEqual(ApiService.backgroundWriteHeader, "X-DossierMD-Background-Write")
        XCTAssertEqual(cap.headers[ApiService.backgroundWriteHeader], "1", "a keyless batch must carry the background-write marker on the wire")

        // The counted device batch is the same route and the same contract.
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in (200, "application/json", Data("[]".utf8)) }
        _ = try await api.batchDevice(fid, MeasurementBatch(source: "device", source_id: nil, measurements: []))
        let device = try XCTUnwrap(TnoStubURLProtocol.captured.first)
        XCTAssertNil(device.headers["X-Vault-Grant"])
        XCTAssertEqual(device.headers[ApiService.backgroundWriteHeader], "1")

        // Overwrites of a custom series need the keys, so that batch is an ordinary write.
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in (200, "application/json", Data("[]".utf8)) }
        _ = try await api.batchDevice(fid, MeasurementBatch(source: "device", source_id: nil, measurements: []), keyless: false)
        let keyed = try XCTUnwrap(TnoStubURLProtocol.captured.first)
        XCTAssertNotNil(keyed.headers["X-Vault-Grant"])
        XCTAssertNil(keyed.headers[ApiService.backgroundWriteHeader])

        // The pending pass asks for private emergency copies only when it holds the private key.
        // TWIN: Android OutwardSharesTest.the_pending_pass_refreshes_a_private_copy_only_with_the_private_key.
        for (dkPrivate, asked) in [(Data(repeating: 0x22, count: 32) as Data?, "private_keys=true"), (nil, "private_keys=false")] {
            try VaultCustody.storeBundles([
                TnoCrypto.VaultKeyBundle(familyId: fid, keyEpoch: 1, dkStandard: Data(repeating: 0x11, count: 32), dkPrivate: dkPrivate, privVaultSeed: Data(repeating: 0x33, count: 32), privVaultPrivateSeed: nil),
            ], epoch: ep, appLockEnabled: true, baseURL: baseUrl)
            TnoStubURLProtocol.reset()
            var query: String?
            TnoStubURLProtocol.handler = { request in
                query = request.url?.query
                return (200, "application/json", Data(#"{"schedules":[],"emergency":[]}"#.utf8))
            }
            let done = try await OutwardShares.processPending(api, familyId: fid)
            XCTAssertEqual(done, 0)
            XCTAssertEqual(query, asked)
        }
    }


    // MARK: - Security-review remediation (pins, second-factor key, zero-knowledge, background, journal, sign-up)

    /// `shared/tno-pins.json` lists backup keys per host. A backup issuer or backup
    /// recovery hash is accepted exactly as the primary is; anything else is still a mismatch, and
    /// a pinned host with no recovery hash at all still seals no escrow.
    func testHostedPinAcceptsPrimaryOrAnyBackupKey() throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()

        let hostedUrl = URL(string: "https://app.example.com/")!
        let fid = "11111111-2222-3333-4444-555555555555"
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let seedA = Data((0..<32).map { UInt8($0 + 15) }), seedB = Data((0..<32).map { UInt8($0 + 45) })
        let issuerA = try TnoCrypto.ed25519PublicKeyFromSeed(seedA)
        let issuerB = try TnoCrypto.ed25519PublicKeyFromSeed(seedB)
        let issuerC = try TnoCrypto.ed25519PublicKeyFromSeed(Data((0..<32).map { UInt8($0 + 75) }))
        let recA = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 21) })).publicKey
        let recB = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 61) })).publicKey
        let recC = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 91) })).publicKey
        func hash(_ pub: Data) -> String { TnoCrypto.bytesToHex(TnoCrypto.sha256(pub)) }

        VaultCustody.setBundledPinsOverrideForTest([
            "app.example.com": VaultCustody.HostedPinEntry(
                issuer_ed25519_b64u: TnoCrypto.b64uEncode(issuerA),
                recovery_xwing_sha256_hex: hash(recA),
                issuer_ed25519_backup_b64u: [TnoCrypto.b64uEncode(issuerB)],
                recovery_xwing_sha256_backup_hex: [hash(recB).uppercased()]
            ),
        ])

        for (issuer, rec) in [(issuerA, recA), (issuerB, recB), (issuerA, recB), (issuerB, recA)] {
            if case .verified = try VaultCustody.evaluateServerKeys(issuerPublicKey: issuer, pubRecovery: rec, baseURL: hostedUrl) {
                // ok
            } else {
                XCTFail("a pinned primary or backup key was not accepted")
            }
        }
        XCTAssertEqual(
            try VaultCustody.evaluateServerKeys(issuerPublicKey: issuerC, pubRecovery: recA, baseURL: hostedUrl),
            .mismatch(VaultCustody.pinMismatchMessage)
        )
        XCTAssertEqual(
            try VaultCustody.evaluateServerKeys(issuerPublicKey: issuerB, pubRecovery: recC, baseURL: hostedUrl),
            .mismatch(VaultCustody.pinMismatchMessage)
        )
        XCTAssertNoThrow(try VaultCustody.verifyRecoveryKeyAgainstPin(recA, baseURL: hostedUrl))
        XCTAssertNoThrow(try VaultCustody.verifyRecoveryKeyAgainstPin(recB, baseURL: hostedUrl))
        XCTAssertThrowsError(try VaultCustody.verifyRecoveryKeyAgainstPin(recC, baseURL: hostedUrl))

        // An epoch signed by the BACKUP issuer is cached and seals a grant; a rogue one is not.
        let epochKp = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 27) }))
        let rogue = try makeSignedEpoch(seed: Data((0..<32).map { UInt8($0 + 75) }), pub: issuerC, epPk: epochKp.publicKey, kid: "eprogue000000001", issued: nowSec - 60, expires: nowSec + 3540)
        VaultCustody.cacheEpoch(rogue, baseURL: hostedUrl)
        XCTAssertNil(VaultCustody.currentEpochForTest())
        let rotated = try makeSignedEpoch(seed: seedB, pub: issuerB, epPk: epochKp.publicKey, kid: "epbackup00000001", issued: nowSec - 60, expires: nowSec + 3540)
        try VaultCustody.storeBundles([
            TnoCrypto.VaultKeyBundle(familyId: fid, keyEpoch: 1, dkStandard: Data(repeating: 0x11, count: 32), dkPrivate: nil, privVaultSeed: nil, privVaultPrivateSeed: nil),
        ], epoch: rotated, appLockEnabled: true, baseURL: hostedUrl)
        XCTAssertEqual(VaultCustody.currentEpochForTest(), rotated, "an epoch signed by a pinned backup issuer was rejected")
        let grant = try XCTUnwrap(
            VaultCustody.grantHeaderForRequest(rawPath: "/families/\(fid)/members", method: "GET", bearerToken: "bearer-backup", baseURL: hostedUrl)
        )
        XCTAssertEqual(
            try openVaultGrantForTest(grant, epochKp: epochKp, bearerToken: "bearer-backup", method: "GET", path: "/families/\(fid)/members").dkStandard,
            Data(repeating: 0x11, count: 32)
        )

        // Fails closed: an issuer-only pin (no recovery hash, primary or backup) accepts no recovery key.
        VaultCustody.setBundledPinsOverrideForTest([
            "app.example.com": VaultCustody.HostedPinEntry(
                issuer_ed25519_b64u: TnoCrypto.b64uEncode(issuerA), recovery_xwing_sha256_hex: nil,
                issuer_ed25519_backup_b64u: [TnoCrypto.b64uEncode(issuerB)], recovery_xwing_sha256_backup_hex: []
            ),
        ])
        XCTAssertThrowsError(try VaultCustody.verifyRecoveryKeyAgainstPin(recA, baseURL: hostedUrl))
    }

    /// The shipped pin file (with its two backup arrays) and the older shape both decode.
    func testThePinFileDecodesWithAndWithoutBackupArrays() throws {
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "tno-pins", withExtension: "json"))
        let file = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let hosts = try XCTUnwrap(file["hosts"] as? [String: Any])
        XCTAssertFalse(hosts.isEmpty)
        let shipped = try JSONDecoder().decode(
            [String: VaultCustody.HostedPinEntry].self, from: JSONSerialization.data(withJSONObject: hosts)
        )
        XCTAssertEqual(Set(shipped.keys), Set(hosts.keys))
        for (host, entry) in shipped {
            XCTAssertNotNil(entry.issuer_ed25519_backup_b64u, "\(host) lost its backup issuer list")
            XCTAssertNotNil(entry.recovery_xwing_sha256_backup_hex, "\(host) lost its backup recovery list")
        }
        let older = try JSONDecoder().decode(
            VaultCustody.HostedPinEntry.self,
            from: Data(#"{"issuer_ed25519_b64u":"aXNzdWVy","recovery_xwing_sha256_hex":null}"#.utf8)
        )
        XCTAssertEqual(older.issuer_ed25519_b64u, "aXNzdWVy")
        XCTAssertNil(older.issuer_ed25519_backup_b64u)
        XCTAssertNil(older.recovery_xwing_sha256_backup_hex)
    }

    /// The key of a password sign-in waits five minutes for its second factor (as on
    /// web), not ten, and is single use.
    func testThePendingSecondFactorKeyLivesFiveMinutes() {
        defer { VaultCustody.clearPendingTwofaMuk() }
        XCTAssertEqual(VaultCustody.pendingTwofaLifetimeSec, 300)
        let muk = Data(repeating: 0x5A, count: 32)
        VaultCustody.stashPendingTwofaMuk(muk, challenge: "challenge-1", now: 1_000)
        XCTAssertNil(VaultCustody.consumePendingTwofaMuk(challenge: "challenge-1", now: 1_301), "the key outlived five minutes")
        VaultCustody.stashPendingTwofaMuk(muk, challenge: "challenge-1", now: 1_000)
        XCTAssertEqual(VaultCustody.consumePendingTwofaMuk(challenge: "challenge-1", now: 1_299), muk)
        XCTAssertNil(VaultCustody.consumePendingTwofaMuk(challenge: "challenge-1", now: 1_299), "the key was handed out twice")
    }

    /// The app never sends the account
    /// password: a re-auth body's password becomes the proof on this device
    /// (`OpaqueAccount`), a wrong one is the server's own 400 and nothing protected is sent, and an
    /// email change that still carries the password is never sent.
    /// TWIN: Android OpaquePasswordProofTest.kt (which also runs the exchange end to end).
    func testTheAccountPasswordIsNeverSent() async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-zk.localhost/")!
        let fid = "11111111-2222-3333-4444-555555555555"
        let secret = "Account-Passw0rd-NeverOnWire!"
        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        try tokens.save(TokenPair(access_token: "test-access-zk", refresh_token: "test-refresh-zk", token_type: "bearer"))
        defer { tokens.clear() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })
        func server(secretKey: Bool) {
            TnoStubURLProtocol.reset()
            TnoStubURLProtocol.handler = { request in
                switch request.url?.path ?? "" {
                case "/auth/vault-keys":
                    return (200, "application/json", Data(#"{"user_id":"u-1","has_secret_key":\#(secretKey),"vault_epoch":{}}"#.utf8))
                case "/me":
                    return (200, "application/json", Data(#"{"id":"u-1","email":"robert@example.test","display_name":"Robert","units":[]}"#.utf8))
                case "/auth/opaque/reauth/start":
                    // Not a KE2 this password can finish: the device reads it as a wrong password.
                    let ke2 = TnoCrypto.b64uEncode(Data(repeating: 7, count: TnoCrypto.opaqueKe2Len))
                    return (200, "application/json", Data(#"{"ceremony_id":"reauth-1","ke2":"\#(ke2)"}"#.utf8))
                default:
                    return (200, "application/json", Data("{}".utf8))
                }
            }
        }
        func assertWrongPassword(_ name: String, _ send: () async throws -> Void) async {
            server(secretKey: false)
            do {
                try await send()
                XCTFail("\(name) was sent without a proof")
            } catch let error as ApiError {
                XCTAssertEqual(error.status, 400, name)
                XCTAssertTrue(error.localizedDescription.contains(OpaqueAccount.wrongCurrentPassword) ||
                              String(describing: error).contains(OpaqueAccount.wrongCurrentPassword), name)
            } catch {
                XCTFail("\(name): unexpected \(error)")
            }
            XCTAssertEqual(TnoStubURLProtocol.captured.map(\.path), ["/auth/vault-keys", "/me", "/auth/opaque/reauth/start"], name)
            for request in TnoStubURLProtocol.captured { XCTAssertFalse(request.bodyText.contains(secret), name) }
        }
        await assertWrongPassword("2FA setup") { _ = try await api.twofaSetup(TwoFASetupRequest(current_password: secret)) }
        await assertWrongPassword("2FA disable") { _ = try await api.twofaDisable(TwoFACodeRequest(code: "123456", current_password: secret)) }
        await assertWrongPassword("password step-up") { _ = try await api.stepUp(StepUpRequest(family_id: fid, current_password: secret)) }
        await assertWrongPassword("reset-hold cancel") { _ = try await api.cancelResetHold(ResetHoldCancelRequest(current_password: secret)) }
        await assertWrongPassword("recovery phrase reissue") { _ = try await api.reissueRecoveryPhrase(fid, RecoveryReissueRequest(password: secret)) }
        await assertWrongPassword("erase family") { _ = try await api.eraseFamily(fid, FamilyEraseRequest(password: secret, totp_code: nil, confirm: "DELETE")) }
        await assertWrongPassword("delete person") { _ = try await api.deleteMember(fid, "member-1", MemberDeleteRequest(password: secret)) }

        // A mailed sign-in code's grant goes with the step that waits. TWIN: Android OpaquePasswordProofTest.kt.
        await assertWrongPassword("erase family with a mailed code") {
            _ = try await api.eraseFamily(fid, FamilyEraseRequest(password: secret, totp_code: nil, confirm: "DELETE", preauth_nonce: "nonce-1", attempt_grant: "grant-1"))
        }
        let start = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(XCTUnwrap(TnoStubURLProtocol.captured.last).bodyText.utf8)) as? [String: Any])
        XCTAssertEqual(start["preauth_nonce"] as? String, "nonce-1")
        XCTAssertEqual(start["attempt_grant"] as? String, "grant-1")

        func assertRefused(_ name: String, _ copy: String, secretKey: Bool = false, _ send: () async throws -> Void) async {
            server(secretKey: secretKey)
            do {
                try await send()
                XCTFail("\(name) was sent")
            } catch let refusal as OpaqueAccount.Refusal {
                XCTAssertEqual(refusal.message, copy, name)
            } catch {
                XCTFail("\(name): unexpected \(error)")
            }
            XCTAssertTrue(TnoStubURLProtocol.captured.allSatisfy { !$0.bodyText.contains(secret) }, name)
        }
        await assertRefused("change email", OpaqueAccount.emailChangeNotPrepared) {
            _ = try await api.changeEmail(ChangeEmailRequest(new_email: "new@example.test", current_password: secret))
        }
        XCTAssertTrue(TnoStubURLProtocol.captured.isEmpty)
        await assertRefused("Secret Key account", OpaqueAccount.secretKeyUnavailable, secretKey: true) {
            _ = try await api.reissueRecoveryPhrase(fid, RecoveryReissueRequest(password: secret))
        }
        XCTAssertEqual(TnoStubURLProtocol.captured.map(\.path), ["/auth/vault-keys"])

        // A passkey proof carries no password and is sent as it is.
        server(secretKey: false)
        _ = try? await api.stepUp(StepUpRequest(family_id: fid, passkey_handle: "handle-1", credential: [:]))
        XCTAssertEqual(TnoStubURLProtocol.captured.map(\.path), ["/auth/step-up"])
    }

    /// The proof takes the password's place: sent empty, or left out where the schema refuses an
    /// empty one (step-up, cancelling a held reset). TWIN: Android OpaquePasswordProofTest.kt.
    func testTheProofReplacesThePasswordField() throws {
        let proof = OpaqueAccount.Proof(ceremonyId: "reauth-1", ke3: "a2Uz")
        let leave = try OpaqueAccount.provenBody(Data(#"{"password":"secret","retention":"keep","preauth_nonce":"n","attempt_grant":"g"}"#.utf8), proof: proof, omit: false)
        let left = try XCTUnwrap(try JSONSerialization.jsonObject(with: leave) as? [String: Any])
        XCTAssertEqual(left["password"] as? String, "")
        XCTAssertEqual(left["retention"] as? String, "keep")
        XCTAssertEqual(left["opaque_ceremony_id"] as? String, "reauth-1")
        XCTAssertEqual(left["opaque_ke3"] as? String, "a2Uz")
        XCTAssertNil(left["preauth_nonce"])  // the start of the proof spent the mailed code
        XCTAssertNil(left["attempt_grant"])
        let stepUp = try OpaqueAccount.provenBody(Data(#"{"current_password":"secret","family_id":"f"}"#.utf8), proof: proof, omit: true)
        let up = try XCTUnwrap(try JSONSerialization.jsonObject(with: stepUp) as? [String: Any])
        XCTAssertNil(up["current_password"])
        XCTAssertEqual(up["opaque_ke3"] as? String, "a2Uz")
        XCTAssertTrue(StepUpRequest(family_id: "f", current_password: "x").omitsPasswordBesideProof)
        XCTAssertTrue(ResetHoldCancelRequest(current_password: "x").omitsPasswordBesideProof)
        XCTAssertFalse(MemberDeleteRequest(password: "x").omitsPasswordBesideProof)
        XCTAssertEqual(OpaqueAccount.storedEmail("  Ro\u{0301}bert@Example.TEST "), "r\u{00F3}bert@example.test")
    }

    /// A key bundle that cannot be fetched or unlocked after sign-in is an error the
    /// caller sees, not a `try?` — and so is a second factor that outlived the key it waited for.
    func testAVaultThatCannotBeUnlockedAfterSignInIsThrown() async throws {
        let baseUrl = URL(string: "http://tno-unlock.localhost/")!
        defer {
            OpaqueLoginStub.disarm()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        TnoStubURLProtocol.reset()
        try OpaqueLoginStub.arm(baseURL: baseUrl)

        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        defer { tokens.clear() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let pair = #"{"access_token":"unlock-access","refresh_token":"unlock-refresh","token_type":"bearer"}"#

        // 1. The key bundle read fails.
        TnoStubURLProtocol.handler = { req in
            let path = req.url?.path ?? ""
            if path.hasSuffix("/auth/opaque/login/start") { return (200, "application/json", Data(OpaqueLoginStub.loginStartBody.utf8)) }
            if path.hasSuffix("/auth/opaque/login/finish") { return (200, "application/json", Data(pair.utf8)) }
            if path.hasSuffix("/auth/vault-keys") { return (500, "application/json", Data(#"{"detail":"boom"}"#.utf8)) }
            XCTFail("the sign-in went on past a locked vault: \(path)")
            return (500, "application/json", Data(#"{"detail":"unexpected"}"#.utf8))
        }
        do {
            _ = try await repo.loginStubbed()
            XCTFail("a vault that could not be unlocked was swallowed")
        } catch is DossierMDRepository.VaultUnlockError {
            // expected
        }
        XCTAssertEqual(TnoStubURLProtocol.captured.last?.path, "/auth/vault-keys")
        XCTAssertFalse(VaultCustody.hasBundle("11111111-2222-3333-4444-555555555555"))

        // 2. The second factor arrives after the pending key is gone.
        tokens.clear()
        VaultCustody.clearAll()
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { req in
            let path = req.url?.path ?? ""
            if path.hasSuffix("/auth/opaque/login/start") { return (200, "application/json", Data(OpaqueLoginStub.loginStartBody.utf8)) }
            if path.hasSuffix("/auth/opaque/login/finish") { return (200, "application/json", Data(#"{"totp_required":true,"challenge":"challenge-1"}"#.utf8)) }
            if path.hasSuffix("/auth/2fa/verify") { return (200, "application/json", Data(pair.utf8)) }
            XCTFail("the sign-in went on past a locked vault: \(path)")
            return (500, "application/json", Data(#"{"detail":"unexpected"}"#.utf8))
        }
        guard case .totp(let challenge) = try await repo.loginStubbed() else { return XCTFail("expected the second-factor step") }
        VaultCustody.clearPendingTwofaMuk() // what five minutes do
        do {
            _ = try await repo.verifyTwofa(challenge: challenge, code: "123456")
            XCTFail("a second factor with no key left opened a locked session silently")
        } catch is DossierMDRepository.VaultUnlockError {
            // expected
        }
    }

    /// A background run's writes go out with no `X-Vault-Grant` and are not re-sent with
    /// keys after a 428; its reads, and every interactive request, are unchanged. A background
    /// write to one of the two measurement routes carries the marker on the wire (the server takes
    /// a keyless write only from a request that says so); a write to any other route does not.
    func testABackgroundRunSendsItsWritesWithoutVaultKeys() async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-background.localhost/")!
        let fid = "11111111-2222-3333-4444-555555555555"
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let issuerSeed = Data((0..<32).map { UInt8($0 + 35) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let epPk = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 37) })).publicKey
        let ep = try makeSignedEpoch(seed: issuerSeed, pub: issuerPub, epPk: epPk, kid: "epbg000000000001", issued: nowSec - 60, expires: nowSec + 3540)
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: nil)
        // Before the keys: signing out wipes them.
        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        try tokens.save(TokenPair(access_token: "test-access-bg", refresh_token: "test-refresh-bg", token_type: "bearer"))
        defer { tokens.clear() }
        try VaultCustody.storeBundles([
            TnoCrypto.VaultKeyBundle(familyId: fid, keyEpoch: 1, dkStandard: Data(repeating: 0x11, count: 32), dkPrivate: nil, privVaultSeed: Data(repeating: 0x33, count: 32), privVaultPrivateSeed: nil),
        ], epoch: ep, appLockEnabled: true, baseURL: baseUrl)

        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })
        let source = HealthSourceCreate(member_id: "member-1", kind: "apple_health", label: "iOS · HealthKit")
        TnoStubURLProtocol.handler = { _ in
            (428, "application/json", Data(#"{"detail":{"code":"vault_locked","family_id":"11111111-2222-3333-4444-555555555555"}}"#.utf8))
        }

        // Interactive: the same write carries a grant (and is re-sent once with keys after the 428).
        XCTAssertFalse(ApiService.backgroundWrite)
        _ = try? await api.registerHealthSource(fid, source)
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 2)
        XCTAssertNotNil(TnoStubURLProtocol.captured.first?.headers["X-Vault-Grant"], "an interactive write lost its grant")

        // Background, a route that does not honour the marker: no grant, no marker on the wire,
        // and no keyed re-send (the server refuses it; it waits for a foreground sync).
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in
            (428, "application/json", Data(#"{"detail":{"code":"vault_locked","family_id":"11111111-2222-3333-4444-555555555555"}}"#.utf8))
        }
        await ApiService.$backgroundWrite.withValue(true) {
            _ = try? await api.registerHealthSource(fid, source)
        }
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 1, "a background write was re-sent with keys")
        let background = try XCTUnwrap(TnoStubURLProtocol.captured.first)
        XCTAssertNil(background.headers["X-Vault-Grant"], "a background write carried vault keys")
        XCTAssertNil(background.headers[ApiService.backgroundWriteHeader], "a route that does not honour the marker was sent one")

        // Background, a single measurement: no grant, the marker ON the wire, and no keyed re-send.
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in
            (428, "application/json", Data(#"{"detail":{"code":"vault_locked","family_id":"11111111-2222-3333-4444-555555555555"}}"#.utf8))
        }
        await ApiService.$backgroundWrite.withValue(true) {
            _ = try? await api.createMeasurement(fid, bodyJson: "{}")
        }
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 1, "a background measurement was re-sent with keys")
        let reading = try XCTUnwrap(TnoStubURLProtocol.captured.first)
        XCTAssertEqual(reading.path, "/families/\(fid)/measurements")
        XCTAssertNil(reading.headers["X-Vault-Grant"], "a background measurement carried vault keys")
        XCTAssertEqual(reading.headers[ApiService.backgroundWriteHeader], "1", "a background measurement must say on the wire that it is keyless")

        // Interactive, the same measurement: a grant and no marker.
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in (200, "application/json", Data(#"{"id":"m-1"}"#.utf8)) }
        _ = try? await api.createMeasurement(fid, bodyJson: "{}")
        let interactive = try XCTUnwrap(TnoStubURLProtocol.captured.first)
        XCTAssertNotNil(interactive.headers["X-Vault-Grant"], "an interactive measurement lost its grant")
        XCTAssertNil(interactive.headers[ApiService.backgroundWriteHeader], "an interactive measurement was marked keyless")

        // The marker is honoured by exactly two routes.
        XCTAssertTrue(ApiService.takesBackgroundWriteMarker(method: "POST", path: "/families/\(fid)/measurements"))
        XCTAssertTrue(ApiService.takesBackgroundWriteMarker(method: "POST", path: "/api/v1/families/\(fid)/measurements/batch"))
        XCTAssertFalse(ApiService.takesBackgroundWriteMarker(method: "GET", path: "/families/\(fid)/measurements"))
        XCTAssertFalse(ApiService.takesBackgroundWriteMarker(method: "DELETE", path: "/families/\(fid)/measurements"))
        XCTAssertFalse(ApiService.takesBackgroundWriteMarker(method: "PATCH", path: "/families/\(fid)/measurements/m-1"))
        XCTAssertFalse(ApiService.takesBackgroundWriteMarker(method: "POST", path: "/families/\(fid)/measurements/import"))
        XCTAssertFalse(ApiService.takesBackgroundWriteMarker(method: "POST", path: "/families/\(fid)/sleep-entries"))
        XCTAssertFalse(ApiService.takesBackgroundWriteMarker(method: "POST", path: "/families/\(fid)/health-sources"))
        XCTAssertFalse(ApiService.takesBackgroundWriteMarker(method: nil, path: "/families/\(fid)/measurements"))

        // A background READ is not a write: it is sent as before.
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in (200, "application/json", Data("[]".utf8)) }
        await ApiService.$backgroundWrite.withValue(true) {
            _ = try? await api.members(fid)
        }
        XCTAssertNotNil(TnoStubURLProtocol.captured.first?.headers["X-Vault-Grant"])
        XCTAssertFalse(ApiService.backgroundWrite, "the background scope leaked out of its run")
    }

    /// The repository seals journal prose for its author and day only, so it still opens after an import
    /// or a move, and never sends it in plain when the key is gone.
    func testTheRepositorySealsJournalProseForItsAuthorAndDayOnly() throws {
        defer { VaultCustody.clearAll() }
        VaultCustody.clearAll()
        let uid = "00000000-0000-4000-8000-000000000001"
        let day = "2026-11-30"
        let plain = JournalEntryUpsert(member_id: "mem-1", entry_date: day, text: "Dictated private note", mood: 4, tags: [], record_ids: [])

        // No key on the device: refuse, never plain.
        XCTAssertThrowsError(try DossierMDRepository.sealedJournalBody(plain, familyId: "f1", authorUserId: uid))

        VaultCustody.storeJournalKey(uid, vkJournal: Data((0..<32).map { UInt8($0 + 7) }))
        let sealed = try DossierMDRepository.sealedJournalBody(plain, familyId: "f1", authorUserId: uid)
        XCTAssertEqual(sealed.text, "")
        let blob = try XCTUnwrap(sealed.encrypted_text)
        XCTAssertFalse(blob.contains("Dictated"))
        XCTAssertEqual(
            VaultCustody.decryptJournalText(authorUserId: uid, entryDateIso: day, encryptedTextB64: blob),
            "Dictated private note",
            "the author and the day must be enough to open it"
        )
        XCTAssertNil(VaultCustody.decryptJournalText(authorUserId: uid, entryDateIso: "2026-12-01", encryptedTextB64: blob))

        // No author to seal for (a family-visible or someone else's journal), or already sealed: unchanged.
        XCTAssertEqual(try DossierMDRepository.sealedJournalBody(plain, familyId: "f1", authorUserId: nil), plain)
        XCTAssertEqual(try DossierMDRepository.sealedJournalBody(sealed, familyId: "f1", authorUserId: uid), sealed)
    }

    /// A voice-dictated note for the author's private journal leaves sealed exactly as a
    /// typed one does, never in plain; with no key on the device it is refused, not sent.
    func testAVoiceJournalNoteIsSealedLikeATypedOneOrNotSent() throws {
        defer { VaultCustody.clearAll() }
        VaultCustody.clearAll()
        let uid = "00000000-0000-4000-8000-000000000001"
        let day = "2026-11-30"
        let members = try JSONDecoder().decode([MemberDto].self, from: Data(#"""
        [{"id":"m-self","display_name":"Me","is_self":true,"user_id":"00000000-0000-4000-8000-000000000001","journal_visibility":"private"},
         {"id":"m-shared","display_name":"Me too","user_id":"00000000-0000-4000-8000-000000000001","journal_visibility":"family"},
         {"id":"m-child","display_name":"Kid","journal_visibility":"private"}]
        """#.utf8))
        func row(_ memberId: String) -> VoiceDraft {
            VoiceDraft(key: 1, kind: "journal", checked: true, confidence: 1, summary: "", memberId: memberId, memberName: "")
        }
        // The one seal rule, shared with the journal screen.
        XCTAssertEqual(journalSealAuthor(members[0], uid), uid)
        XCTAssertEqual(journalSealAuthor(members[1], uid), uid, "every save stays sealed while the journal is shared")
        XCTAssertNil(journalSealAuthor(members[2], uid), "another person's journal is not sealed with my key")
        XCTAssertEqual(voiceJournalSealAuthor(row("m-self"), members: members, userId: uid, selfMemberId: "m-self"), uid)
        XCTAssertNil(voiceJournalSealAuthor(row("m-child"), members: members, userId: uid, selfMemberId: "m-self"))
        XCTAssertEqual(voiceJournalSealAuthor(row("m-self"), members: [], userId: uid, selfMemberId: "m-self"), uid,
                       "an unresolved roster must not let my own note go in plain")

        var note = VoiceApplyRequest(kind: "journal", member_id: "m-self")
        note.mood = 4
        note.journal_tags = ["tired"]
        note.journal_text = "  felt tired today  "

        // No key on the device: refused with the journal screen's message, nothing to send.
        XCTAssertEqual(JOURNAL_KEY_LOCKED, "Private diary encryption key is locked — sign in again to save private notes.")
        XCTAssertThrowsError(try note.sealedJournal(sealAuthorUserId: uid, entryDayIso: day, occurredAtIso: "2026-11-30T21:00:00Z", familyId: "f1")) {
            XCTAssertTrue($0 is JournalKeyLocked)
        }

        VaultCustody.storeJournalKey(uid, vkJournal: Data((0..<32).map { UInt8($0 + 7) }))
        let sealed = try note.sealedJournal(sealAuthorUserId: uid, entryDayIso: day, occurredAtIso: "2026-11-30T21:00:00Z", familyId: "f1")
        XCTAssertNil(sealed.journal_text, "the dictated note was still sent in plain")
        let wire = String(decoding: try JSONEncoder().encode(sealed), as: UTF8.self)
        XCTAssertFalse(wire.contains("felt tired"), "the dictated note is readable on the wire")
        XCTAssertEqual(
            VaultCustody.decryptJournalText(authorUserId: uid, entryDateIso: day, encryptedTextB64: try XCTUnwrap(sealed.encrypted_text)),
            "felt tired today",
            "the note was not sealed the way a typed first entry of that day is"
        )
        XCTAssertEqual(sealed.occurred_at, "2026-11-30T21:00:00Z", "the day it is filed under must be the day it was sealed for")
        XCTAssertEqual(sealed.mood, 4)
        XCTAssertEqual(sealed.journal_tags, ["tired"])

        // A row with its own time keeps it; a journal that is not sealed, and other kinds, are untouched.
        var timed = note
        timed.occurred_at = "2026-11-29T08:00:00Z"
        XCTAssertEqual(try timed.sealedJournal(sealAuthorUserId: uid, entryDayIso: "2026-11-29", occurredAtIso: "x", familyId: "f1").occurred_at, "2026-11-29T08:00:00Z")
        XCTAssertEqual(try note.sealedJournal(sealAuthorUserId: nil, entryDayIso: day, occurredAtIso: "x", familyId: "f1"), note)
        var symptom = note
        symptom.kind = "symptom"
        XCTAssertEqual(try symptom.sealedJournal(sealAuthorUserId: uid, entryDayIso: day, occurredAtIso: "x", familyId: "f1"), symptom)
        var moodOnly = note
        moodOnly.journal_text = nil
        XCTAssertEqual(try moodOnly.sealedJournal(sealAuthorUserId: uid, entryDayIso: day, occurredAtIso: "x", familyId: "f1"), moodOnly)

        // The day a row lands on: its own date, else today in the parse's zone.
        let utc = TimeZone(identifier: "UTC")!
        var dated = row("m-self")
        XCTAssertEqual(dated.journalDayIso(utc, 1_764_547_200_000), "2025-12-01")
        dated.date = "2025-11-20"
        XCTAssertEqual(dated.journalDayIso(utc, 1_764_547_200_000), "2025-11-20")
    }

    /// The server REPLACES a day's sealed prose (it cannot append to text it cannot read), so a
    /// dictated note leaves as the day's WHOLE text: what the day already holds, a blank line, the
    /// note, bound to the day's entry id. With no key, or a day that cannot be read or opened,
    /// nothing is sealed and nothing is sent. TWIN: Android `sealDictatedNotes` tests.
    func testADictatedNoteCarriesTheDaysWholeSealedProse() async throws {
        defer { VaultCustody.clearAll() }
        VaultCustody.clearAll()
        let uid = "00000000-0000-4000-8000-000000000001"
        let fid = "11111111-2222-4333-8444-555555555551"
        let entryId = "aaaaaaaa-0000-4000-8000-000000000001"
        let day = "2026-11-30"
        let at = "2026-11-30T21:00:00Z"
        func note(_ text: String?, member: String = "m-self") -> VoiceApplyRequest {
            var out = VoiceApplyRequest(kind: "journal", member_id: member)
            out.mood = 4
            out.journal_text = text
            return out
        }
        func entry(text: String = "", sealed: String? = nil) throws -> JournalEntryOut {
            let blob = sealed.map { "\"\($0)\"" } ?? "null"
            let json = #"{"id":"\#(entryId)","member_id":"m-self","entry_date":"\#(day)","text":"\#(text)","encrypted_text":\#(blob),"author_user_id":"\#(uid)","mood":3,"tags":[],"record_ids":[]}"#
            return try JSONDecoder().decode(JournalEntryOut.self, from: Data(json.utf8))
        }
        func opened(_ request: VoiceApplyRequest) throws -> String? {
            VaultCustody.decryptJournalText(
                authorUserId: uid, entryDateIso: day, encryptedTextB64: try XCTUnwrap(request.encrypted_text)
            )
        }

        XCTAssertEqual(VOICE_JOURNAL_DAY_UNREAD, "Couldn't open that day's journal, so your note wasn't added. Try again.")
        XCTAssertEqual(joinedJournalText("", "  felt tired  "), "felt tired")
        XCTAssertEqual(joinedJournalText(" Morning walk. \n", " felt tired "), "Morning walk.\n\nfelt tired")

        // No key on the device: refused before the day is read, nothing to send.
        let unread = DayReads()
        do {
            _ = try await sealDictatedNotes([note("felt tired")], sealAuthors: [uid], entryDays: [day], familyId: fid, occurredAtIso: at) { memberId, dayIso in
                unread.asked.append("\(memberId)|\(dayIso)")
                return nil
            }
            XCTFail("a note was sealed with no journal key")
        } catch is JournalKeyLocked {
            // expected
        }
        XCTAssertEqual(unread.asked, [])

        VaultCustody.storeJournalKey(uid, vkJournal: Data((0..<32).map { UInt8($0 + 7) }))
        let earlier = try XCTUnwrap(VaultCustody.encryptJournalText(
            authorUserId: uid, entryDateIso: day, plaintext: "Morning walk.", familyId: fid, memberId: "m-self"
        ))
        let stored = try entry(sealed: earlier)

        // The day already holds sealed prose: the request carries all of it plus the note.
        // Two notes for one day build on each other from ONE read; a mood-only
        // row and a journal that is not sealed pass through untouched.
        let reads = DayReads()
        let sealed = try await sealDictatedNotes(
            [note("  felt tired  "), note(nil), note("then slept"), note("kid note", member: "m-child")],
            sealAuthors: [uid, uid, uid, nil], entryDays: [day, day, day, day], familyId: fid, occurredAtIso: at
        ) { memberId, dayIso in
            reads.asked.append("\(memberId)|\(dayIso)")
            return stored
        }
        XCTAssertEqual(reads.asked, ["m-self|\(day)"])
        XCTAssertNil(sealed[0].journal_text, "the dictated note was still sent in plain")
        XCTAssertEqual(try opened(sealed[0]), "Morning walk.\n\nfelt tired",
                       "the dictated note would have replaced what the day already held")
        XCTAssertEqual(sealed[0].occurred_at, at)
        XCTAssertEqual(sealed[0].mood, 4)
        XCTAssertEqual(sealed[1], note(nil), "a mood-only row carries no prose and must not replace the day's")
        XCTAssertEqual(try opened(sealed[2]), "Morning walk.\n\nfelt tired\n\nthen slept")
        XCTAssertEqual(sealed[3], note("kid note", member: "m-child"))

        // A day with no entry yet: the note alone, sealed the way a typed first entry is.
        let first = try await sealDictatedNotes([note("felt tired")], sealAuthors: [uid], entryDays: [day], familyId: fid, occurredAtIso: at) { _, _ in nil }
        XCTAssertEqual(try opened(first[0]), "felt tired")

        // A day whose prose is stored readable: it is carried too.
        let typed = try entry(text: "Typed earlier.")
        let onTyped = try await sealDictatedNotes([note("felt tired")], sealAuthors: [uid], entryDays: [day], familyId: fid, occurredAtIso: at) { _, _ in typed }
        XCTAssertEqual(try opened(onTyped[0]), "Typed earlier.\n\nfelt tired")

        // The day cannot be read: nothing is sealed.
        do {
            _ = try await sealDictatedNotes([note("felt tired")], sealAuthors: [uid], entryDays: [day], familyId: fid, occurredAtIso: at) { _, _ in
                throw URLError(.timedOut)
            }
            XCTFail("a note was sealed over a day that could not be read")
        } catch is JournalDayUnread {
            // expected
        }

        // The day's prose is sealed under a key this device does not hold: nothing is sealed.
        let foreign = try TnoCrypto.encryptJournalProse(
            vkJournal: Data(repeating: 0x55, count: 32), text: "Written on another device",
            authorUserId: uid, entryDateIso: day, familyId: fid, memberId: "m-self"
        )
        let locked = try entry(sealed: foreign)
        do {
            _ = try await sealDictatedNotes([note("felt tired")], sealAuthors: [uid], entryDays: [day], familyId: fid, occurredAtIso: at) { _, _ in locked }
            XCTFail("a note was sealed over prose this device could not open")
        } catch is JournalDayUnread {
            // expected
        }

        // Words sealed for another journal: sealing the whole day again would make them look written here.
        for (family, member) in [("another-family", "m-self"), (fid, "m-other")] {
            let elsewhere = try entry(sealed: try XCTUnwrap(VaultCustody.encryptJournalText(
                authorUserId: uid, entryDateIso: day, plaintext: "from elsewhere", familyId: family, memberId: member)))
            do {
                _ = try await sealDictatedNotes([note("felt tired")], sealAuthors: [uid], entryDays: [day], familyId: fid, occurredAtIso: at) { _, _ in elsewhere }
                XCTFail("words from another journal were sealed again")
            } catch let refused as LocalWriteRefusal {
                XCTAssertEqual(refused.message, JournalElsewhereCopy.DICTATED)
            }
        }

        // A damaged entry: trying again can't help, so the message doesn't say so.
        let damaged = try JSONDecoder().decode(JournalEntryOut.self, from: Data(#"{"id":"\#(entryId)","member_id":"m","entry_date":"\#(day)","text":"","tags":[],"record_ids":[],"unreadable":"damaged"}"#.utf8))
        do {
            _ = try await sealDictatedNotes([note("felt tired")], sealAuthors: [uid], entryDays: [day], familyId: fid, occurredAtIso: at) { _, _ in damaged }
            XCTFail("a note was sealed over a damaged entry")
        } catch let refused as LocalWriteRefusal {
            XCTAssertEqual(refused.message, JournalUnreadableCopy.REFUSED)
        }
    }

    /// Sign-up sends the consent the person gave against the policy that was on screen —
    /// its versions, never constants — and nothing at all until every statement is ticked.
    func testSignUpSendsOnlyTheConsentThatWasShownAndTicked() async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let policy = AccountPolicyOut(
            minimum_age: 16, terms_version: "terms-v7", privacy_version: "privacy-v3", health_consent_version: "health-v9",
            age_statement: "I am 16 or older.", terms_statement: "I accept the terms.", health_consent_statement: "I consent.",
            terms_url: "https://example.test/terms", privacy_url: "https://example.test/privacy"
        )
        XCTAssertNil(accountAcceptance(nil, ageConfirmed: true, termsAccepted: true, healthDataConsent: true), "consent was built with no policy on screen")
        XCTAssertNil(accountAcceptance(policy, ageConfirmed: false, termsAccepted: true, healthDataConsent: true))
        XCTAssertNil(accountAcceptance(policy, ageConfirmed: true, termsAccepted: false, healthDataConsent: true))
        XCTAssertNil(accountAcceptance(policy, ageConfirmed: true, termsAccepted: true, healthDataConsent: false))
        let acceptance = try XCTUnwrap(accountAcceptance(policy, ageConfirmed: true, termsAccepted: true, healthDataConsent: true, timezone: "Europe/Amsterdam"))
        XCTAssertEqual(acceptance.terms_version, "terms-v7")
        XCTAssertEqual(acceptance.privacy_version, "privacy-v3")
        XCTAssertEqual(acceptance.health_consent_version, "health-v9")
        XCTAssertEqual(acceptance.timezone, "Europe/Amsterdam")

        // The live policy is read from the endpoint the web form uses, and the request carries
        // exactly the chosen country and that acceptance.
        let baseUrl = URL(string: "http://tno-signup.localhost/")!
        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        defer { tokens.clear() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })
        let repo = DossierMDRepository(api: api, tokens: tokens)
        var startBody: Data?
        TnoStubURLProtocol.handler = { req in
            let path = req.url?.path ?? ""
            if path.hasSuffix("/auth/account-policy") { return (200, "application/json", try! JSONEncoder().encode(policy)) }
            if path.hasSuffix("/auth/opaque/register/start") {
                startBody = TnoStubURLProtocol.readBody(req)
                return (409, "application/json", Data(#"{"detail":{"code":"account_policy_changed","message":"The terms changed."}}"#.utf8))
            }
            XCTFail("Unexpected endpoint called during sign-up: \(path)")
            return (500, "application/json", Data(#"{"detail":"unexpected"}"#.utf8))
        }
        let live = try await api.accountPolicy()
        XCTAssertEqual(live, policy)
        do {
            _ = try await repo.opaqueRegister(
                email: "patient@example.test", password: "Tr0ub4dor&3-NeverOnWire!", displayName: "Patient",
                familyName: "Family", country: "NL", acceptance: acceptance
            )
            XCTFail("expected the stubbed refusal")
        } catch let refusal as ApiError {
            XCTAssertTrue(isAccountPolicyChanged(refusal), "a changed policy must reload the form")
        }
        let sent = try JSONDecoder().decode(OpaqueRegisterStartIn.self, from: try XCTUnwrap(startBody))
        XCTAssertEqual(sent.country, "NL")
        XCTAssertEqual(sent.acceptance, acceptance)
        XCTAssertEqual(TnoStubURLProtocol.captured.map(\.path), ["/auth/account-policy", "/auth/opaque/register/start"])
    }

    /// A key bundle is held only under an epoch whose issuer is pinned for
    /// this server AND whose Ed25519 signature verifies — the checks sign-in runs. Anything else
    /// throws the plain refusal and stores nothing, on both `storeBundles` and `unlockFromVaultKeys`.
    func testAKeyBundleIsStoredOnlyUnderAPinnedSignedEpoch() throws {
        // These take the server's unwrapped demo keys, which only a demo session does.
        VaultCustody.acceptDemoBundles = true
        UserDefaults.standard.removeObject(forKey: VaultCustody.keyEpochFloorKey)
        defer {
            VaultCustody.acceptDemoBundles = false
            UserDefaults.standard.removeObject(forKey: VaultCustody.keyEpochFloorKey)
        }
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()

        let baseUrl = URL(string: "http://tno-gate.localhost/")!
        let fid = "11111111-2222-3333-4444-5555555555aa"
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let issuerSeed = Data((0..<32).map { UInt8($0 + 141) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let rogueSeed = Data((0..<32).map { UInt8($0 + 171) })
        let roguePub = try TnoCrypto.ed25519PublicKeyFromSeed(rogueSeed)
        let epPk = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 151) })).publicKey
        let good = try makeSignedEpoch(seed: issuerSeed, pub: issuerPub, epPk: epPk, kid: "epgate0000000001", issued: nowSec - 60, expires: nowSec + 3540)
        let rogue = try makeSignedEpoch(seed: rogueSeed, pub: roguePub, epPk: epPk, kid: "epgate0000000002", issued: nowSec - 60, expires: nowSec + 3540)
        // The pinned issuer's key, but a signature that does not cover this epoch (kid swapped).
        let other = try makeSignedEpoch(seed: issuerSeed, pub: issuerPub, epPk: epPk, kid: "epgate0000000003", issued: nowSec - 60, expires: nowSec + 3540)
        let forged = TnoCrypto.SignedGrantEpochWire(
            kid: good.kid, issuedAt: good.issuedAt, expiresAt: good.expiresAt,
            publicKeyB64u: good.publicKeyB64u, issuerPublicKeyB64u: good.issuerPublicKeyB64u,
            signatureB64u: other.signatureB64u
        )
        let bundle = TnoCrypto.VaultKeyBundle(familyId: fid, keyEpoch: 1, dkStandard: Data(repeating: 0x11, count: 32), dkPrivate: nil, privVaultSeed: nil, privVaultPrivateSeed: nil)
        func assertRefused(_ epoch: TnoCrypto.SignedGrantEpochWire?, _ why: String) {
            XCTAssertThrowsError(try VaultCustody.storeBundles([bundle], epoch: epoch, appLockEnabled: true, baseURL: baseUrl), why) { error in
                XCTAssertEqual(error as? VaultCustody.ServerKeyUnverifiedError, VaultCustody.ServerKeyUnverifiedError())
                XCTAssertEqual(error.localizedDescription, "Couldn't check that this is the right DossierMD server. Try again.")
            }
            XCTAssertFalse(VaultCustody.hasBundle(fid), why)
            XCTAssertNil(VaultCustody.currentEpochForTest(), why)
        }

        // No pin for this server yet: even a well-signed epoch is refused.
        assertRefused(good, "stored under an unpinned server")
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: nil)
        assertRefused(nil, "stored with no epoch")
        assertRefused(rogue, "stored under an issuer that is not pinned")
        assertRefused(forged, "stored under an epoch whose signature does not verify")

        // unlockFromVaultKeys refuses before unwrapping anything (here a demo bundle).
        let demoVk = VaultKeysOut(
            user_id: "00000000-0000-0000-0000-0000000000aa", has_secret_key: false,
            demo_bundles: [DemoVaultBundleOut(family_id: fid, key_epoch: 1, dk_standard: TnoCrypto.b64uEncode(Data(repeating: 0x11, count: 32)))],
            vault_epoch: epochJSONValue(forged)
        )
        XCTAssertThrowsError(try VaultCustody.unlockFromVaultKeys(demoVk, appLockEnabled: true, baseURL: baseUrl)) { error in
            XCTAssertTrue(error is VaultCustody.ServerKeyUnverifiedError)
        }
        var noEpochVk = demoVk
        noEpochVk.vault_epoch = [:]
        XCTAssertThrowsError(try VaultCustody.unlockFromVaultKeys(noEpochVk, appLockEnabled: true, baseURL: baseUrl))
        XCTAssertFalse(VaultCustody.hasBundle(fid))

        // The pinned, correctly signed epoch is accepted on both paths.
        var goodVk = demoVk
        goodVk.vault_epoch = epochJSONValue(good)
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(goodVk, appLockEnabled: true, baseURL: baseUrl), 1)
        XCTAssertTrue(VaultCustody.hasBundle(fid))
        XCTAssertEqual(VaultCustody.currentEpochForTest(), good)
        VaultCustody.clearAll()

        // Outside a demo session the server's unwrapped keys are never taken.
        VaultCustody.acceptDemoBundles = false
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(goodVk, appLockEnabled: true, baseURL: baseUrl), 0)
        XCTAssertFalse(VaultCustody.hasBundle(fid))
        VaultCustody.acceptDemoBundles = true

        // The highest epoch adopted is kept across sign-out: an older bundle is refused later.
        var newerVk = goodVk
        newerVk.demo_bundles = [DemoVaultBundleOut(family_id: fid, key_epoch: 2, dk_standard: TnoCrypto.b64uEncode(Data(repeating: 0x22, count: 32)))]
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(newerVk, appLockEnabled: true, baseURL: baseUrl), 1)
        VaultCustody.clearAll()
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(goodVk, appLockEnabled: true, baseURL: baseUrl), 0)
        XCTAssertFalse(VaultCustody.hasBundle(fid))
        VaultCustody.clearAll()
        XCTAssertNoThrow(try VaultCustody.storeBundles([bundle], epoch: good, appLockEnabled: true, baseURL: baseUrl))
        XCTAssertTrue(VaultCustody.hasBundle(fid))
    }

    /// A 428 `vault_private_key_required` is answered by ONE retry whose
    /// grant carries both keys; the next request goes back to the standard key alone. A server that
    /// keeps answering 428 (`vault_grant_stale` or `vault_private_key_required`) gets exactly one
    /// rebuilt retry per code, never a loop. TWIN: Android data/Network.kt (per request).
    func testThePrivateKeyRidesOnlyTheOneRetryAndA428IsRetriedOnce() async throws {
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-escalate.localhost/")!
        let fid = "11111111-2222-3333-4444-5555555555bb"
        let bearer = "test-access-escalate"
        let path = "/families/\(fid)/members"
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let issuerSeed = Data((0..<32).map { UInt8($0 + 43) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let epochKp = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 47) }))
        let ep = try makeSignedEpoch(seed: issuerSeed, pub: issuerPub, epPk: epochKp.publicKey, kid: "epescalate000001", issued: nowSec - 60, expires: nowSec + 3540)
        let dkStd = Data(repeating: 0x51, count: 32)
        let dkPriv = Data(repeating: 0x52, count: 32)
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: nil)
        // Before the keys: signing out wipes them.
        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        try tokens.save(TokenPair(access_token: bearer, refresh_token: "test-refresh-escalate", token_type: "bearer"))
        defer { tokens.clear() }
        try VaultCustody.storeBundles([
            TnoCrypto.VaultKeyBundle(familyId: fid, keyEpoch: 1, dkStandard: dkStd, dkPrivate: dkPriv, privVaultSeed: Data(repeating: 0x53, count: 32), privVaultPrivateSeed: Data(repeating: 0x54, count: 32)),
        ], epoch: ep, appLockEnabled: true, baseURL: baseUrl)

        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })
        func grant(_ i: Int) throws -> (flags: UInt8, dkStandard: Data, dkPrivate: Data?, privVaultSeed: Data?, privVaultPrivateSeed: Data?) {
            try openVaultGrantForTest(
                try XCTUnwrap(TnoStubURLProtocol.captured[i].headers["X-Vault-Grant"]),
                epochKp: epochKp, bearerToken: bearer, method: "GET", path: path
            )
        }
        func refusal(_ code: String) -> Data { Data(#"{"detail":{"code":"\#(code)","family_id":"\#(fid)"}}"#.utf8) }

        // 1. Escalation: standard key, then BOTH keys once, then the next request is standard again.
        var attempt = 0
        TnoStubURLProtocol.handler = { _ in
            attempt += 1
            return attempt == 1 ? (428, "application/json", refusal("vault_private_key_required")) : (200, "application/json", Data("[]".utf8))
        }
        _ = try await api.members(fid)
        _ = try await api.members(fid)
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 3)
        XCTAssertEqual(try grant(0).flags, 0x00)
        let escalated = try grant(1)
        XCTAssertEqual(escalated.flags, 0x01, "the retry must carry the standard and the private key")
        XCTAssertEqual(escalated.dkStandard, dkStd)
        XCTAssertEqual(escalated.dkPrivate, dkPriv)
        XCTAssertNil(escalated.privVaultSeed)
        XCTAssertNil(escalated.privVaultPrivateSeed)
        let after = try grant(2)
        XCTAssertEqual(after.flags, 0x00, "the private key was sent again after its one retry")
        XCTAssertNil(after.dkPrivate)

        // 2. A server that keeps asking for the private key gets exactly one escalated retry.
        for code in ["vault_private_key_required", "vault_grant_stale"] {
            TnoStubURLProtocol.reset()
            TnoStubURLProtocol.handler = { _ in (428, "application/json", refusal(code)) }
            do {
                _ = try await api.members(fid)
                XCTFail("expected the 428 to stand after one retry (\(code))")
            } catch let err as ApiError {
                XCTAssertEqual(err.status, 428)
            }
            XCTAssertEqual(TnoStubURLProtocol.captured.count, 2, "\(code) must be retried exactly once")
            XCTAssertEqual(try grant(0).flags, 0x00)
            // A stale grant is rebuilt with the standard key only; never escalated.
            XCTAssertEqual(try grant(1).flags, code == "vault_grant_stale" ? 0x00 : 0x01)
        }
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in (200, "application/json", Data("[]".utf8)) }
        _ = try await api.members(fid)
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 1)
        XCTAssertEqual(try grant(0).flags, 0x00)

        // 3. The scopes of one request add up: an archive needs the private key AND the ingest
        // seed. An export order is sent again too, though it never replays a lost answer.
        let exportsPath = "/families/\(fid)/exports"
        let job = #"{"id":"job","kind":"archive","status":"pending","created_at":"2026-01-01"}"#
        for (method, sentPath, answer) in [("GET", path, "[]"), ("POST", exportsPath, job)] {
            TnoStubURLProtocol.reset()
            var sent = 0
            TnoStubURLProtocol.handler = { _ in
                sent += 1
                switch sent {
                case 1: return (428, "application/json", refusal("vault_private_key_required"))
                case 2: return (428, "application/json", refusal("vault_pending_batches"))
                default: return (200, "application/json", Data(answer.utf8))
                }
            }
            if method == "GET" {
                _ = try await api.members(fid)
            } else {
                _ = try await api.requestExport(fid, ExportRequest(kind: "archive"), stepUpToken: "sentinel")
            }
            let flags = try TnoStubURLProtocol.captured.map {
                try openVaultGrantForTest(
                    try XCTUnwrap($0.headers["X-Vault-Grant"]),
                    epochKp: epochKp, bearerToken: bearer, method: method, path: sentPath
                ).flags
            }
            // 0x07: the private ingest seed goes only with both.
            XCTAssertEqual(flags, [0x00, 0x01, 0x07], sentPath)
        }

        // 4. A new API key or AI assistant connection names its family in the body, not the path.
        let token = #"{"id":"t","name":"n","family_id":"\#(fid)","last_four":"abcd","created_at":"2026-01-01T00:00:00Z"}"#
        let made = #"{"grant":{"id":"g","family_id":"\#(fid)","family_name":"F","name":"n","scope":"read","kind":"connector","created_at":"2026-01-01T00:00:00Z"},"token":"dmc_x"}"#
        for (sentPath, answer) in [("/me/api-tokens", token), ("/me/mcp/tokens", made)] {
            TnoStubURLProtocol.reset()
            var sent = 0
            TnoStubURLProtocol.handler = { _ in
                sent += 1
                return sent == 1 ? (428, "application/json", refusal("vault_pending_batches")) : (201, "application/json", Data(answer.utf8))
            }
            if sentPath == "/me/api-tokens" {
                _ = try await api.createApiToken(ApiTokenCreate(name: "n", current_password: "", family_id: fid))
            } else {
                _ = try await api.createMcpToken(McpTokenCreate(family_id: fid, name: "n"))
            }
            let flags = try TnoStubURLProtocol.captured.map {
                try openVaultGrantForTest(
                    try XCTUnwrap($0.headers["X-Vault-Grant"]),
                    epochKp: epochKp, bearerToken: bearer, method: "POST", path: sentPath
                ).flags
            }
            XCTAssertEqual(flags, [0x00, 0x02], sentPath)
        }

        // 5. A streamed answer (the assistant) is asked again the same way, once per code.
        let streamPath = "/families/\(fid)/assistant/chat/stream"
        for answers in [true, false] {
            TnoStubURLProtocol.reset()
            var sent = 0
            TnoStubURLProtocol.handler = { _ in
                sent += 1
                return sent == 2 && answers
                    ? (200, "text/event-stream", Data("data: {}\n\n".utf8))
                    : (428, "application/json", refusal("vault_private_key_required"))
            }
            do {
                _ = try await api.assistantChatStream(fid, AssistantChatRequest(question: "Fixture"))
                XCTAssertTrue(answers, "expected the 428 to stand after one retry")
            } catch let err as ApiError {
                XCTAssertFalse(answers)
                XCTAssertEqual(err.status, 428)
            }
            let flags = try TnoStubURLProtocol.captured.map {
                try openVaultGrantForTest(
                    try XCTUnwrap($0.headers["X-Vault-Grant"]),
                    epochKp: epochKp, bearerToken: bearer, method: "POST", path: streamPath
                ).flags
            }
            XCTAssertEqual(flags, [0x00, 0x01], streamPath)
        }
    }

    /// ADR-0062: a 428 `vault_key_epoch_mismatch` gets ONE refresh of that family's keys and ONE
    /// re-send. When the refresh brings no newer bundle (a member's wrap needs the unlock key, which
    /// is not kept after sign-in), or the re-send gets the same answer, the call fails with
    /// `VAULT_KEYS_CHANGED`: no session end, no other family's bundle touched, no lower epoch taken.
    func testAKeyEpochMismatchRefreshesOnceResendsOnceAndNeverGoesBackwards() async throws {
        // These take the server's unwrapped demo keys, which only a demo session does.
        VaultCustody.acceptDemoBundles = true
        UserDefaults.standard.removeObject(forKey: VaultCustody.keyEpochFloorKey)
        defer {
            VaultCustody.acceptDemoBundles = false
            UserDefaults.standard.removeObject(forKey: VaultCustody.keyEpochFloorKey)
        }
        defer {
            VaultCustody.clearAll()
            VaultCustody.resetPinsForTest()
            TnoStubURLProtocol.reset()
        }
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        TnoStubURLProtocol.reset()

        let baseUrl = URL(string: "http://tno-rotate.localhost/")!
        let fid = "11111111-2222-3333-4444-5555555555cc"
        let other = "11111111-2222-3333-4444-5555555555dd"
        let bearer = "test-access-rotate"
        let path = "/families/\(fid)/members"
        let nowSec = UInt64(Date().timeIntervalSince1970)
        let issuerSeed = Data((0..<32).map { UInt8($0 + 61) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let epochKp = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 67) }))
        let ep = try makeSignedEpoch(seed: issuerSeed, pub: issuerPub, epPk: epochKp.publicKey, kid: "eprotate00000001", issued: nowSec - 60, expires: nowSec + 3540)
        let epochJson = String(decoding: try JSONEncoder().encode(ep), as: UTF8.self)
        let oldKey = Data(repeating: 0x61, count: 32)
        let newKey = Data(repeating: 0x62, count: 32)
        let otherKey = Data(repeating: 0x63, count: 32)
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(baseUrl), issuerPublicKey: issuerPub, pubRecovery: nil)
        func hold(_ epoch: Int) throws {
            try VaultCustody.storeBundles([
                TnoCrypto.VaultKeyBundle(familyId: fid, keyEpoch: epoch, dkStandard: oldKey, dkPrivate: nil, privVaultSeed: nil, privVaultPrivateSeed: nil),
                TnoCrypto.VaultKeyBundle(familyId: other, keyEpoch: 5, dkStandard: otherKey, dkPrivate: nil, privVaultSeed: nil, privVaultPrivateSeed: nil),
            ], epoch: ep, appLockEnabled: true, baseURL: baseUrl)
        }

        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        try tokens.save(TokenPair(access_token: bearer, refresh_token: "test-refresh-rotate", token_type: "bearer"))
        defer { tokens.clear() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })

        let mismatch = Data(#"{"detail":{"code":"vault_key_epoch_mismatch","family_id":"\#(fid)","expected_key_epoch":2,"actual_key_epoch":1}}"#.utf8)
        /// `GET /auth/vault-keys` answering with the family's bundle unwrapped at `epoch` (as the
        /// demo account's is), plus another family's at a LOWER epoch than the one held.
        func vaultKeys(_ epoch: Int?) -> Data {
            let bundles = epoch.map {
                #"{"family_id":"\#(fid)","key_epoch":\#($0),"dk_standard":"\#(TnoCrypto.b64uEncode(newKey))"},"#
            } ?? ""
            return Data(#"{"user_id":"u1","has_secret_key":false,"vault_epoch":\#(epochJson),"demo_bundles":[\#(bundles){"family_id":"\#(other)","key_epoch":1,"dk_standard":"\#(TnoCrypto.b64uEncode(newKey))"}]}"#.utf8)
        }
        func captured(_ suffix: String) -> [TnoStubURLProtocol.Captured] {
            TnoStubURLProtocol.captured.filter { $0.path.hasSuffix(suffix) }
        }
        func grantKey(_ sent: TnoStubURLProtocol.Captured) throws -> Data {
            try openVaultGrantForTest(try XCTUnwrap(sent.headers["X-Vault-Grant"]),
                                      epochKp: epochKp, bearerToken: bearer, method: "GET", path: path).dkStandard
        }
        func assertSessionAndOtherFamilyKept(_ what: String) {
            XCTAssertEqual(tokens.accessToken(), bearer, what)
            XCTAssertEqual(tokens.refreshToken(), "test-refresh-rotate", what)
            XCTAssertEqual(captured("/auth/refresh").count, 0, what)
            XCTAssertEqual(VaultCustody.heldKeyEpoch(other), 5, "\(what): the other family's bundle is untouched")
        }

        // 1. The refresh brings a newer bundle: one fetch, one re-send sealed with the new key.
        try hold(1)
        var memberCalls = 0
        TnoStubURLProtocol.handler = { request in
            if request.url?.path.hasSuffix("/auth/vault-keys") == true { return (200, "application/json", vaultKeys(2)) }
            memberCalls += 1
            return memberCalls == 1 ? (428, "application/json", mismatch) : (200, "application/json", Data("[]".utf8))
        }
        _ = try await api.members(fid)
        XCTAssertEqual(captured("/auth/vault-keys").count, 1)
        XCTAssertEqual(captured("/members").count, 2)
        XCTAssertEqual(try grantKey(captured("/members")[0]), oldKey)
        XCTAssertEqual(try grantKey(captured("/members")[1]), newKey)
        XCTAssertEqual(VaultCustody.heldKeyEpoch(fid), 2)
        assertSessionAndOtherFamilyKept("refreshed")
        XCTAssertNil(VaultUnlockPrompt.shared.familyId)

        // 2. Every failing shape ends as VAULT_KEYS_CHANGED after at most one fetch and one re-send.
        //    (held epoch, what vault-keys offers, re-sends expected)
        let failing: [(name: String, held: Int, offered: Int?, keysStatus: Int, resends: Int)] = [
            ("no newer bundle for this user", 1, nil, 200, 0),
            ("the same epoch again", 1, 1, 200, 0),
            ("newer, but short of the server's hint", 0, 1, 200, 0),
            ("the keys read fails", 1, 2, 503, 0),
            ("the re-send gets the same answer", 1, 2, 200, 1),
        ]
        for row in failing {
            VaultCustody.lockInMemory()
            try hold(row.held)
            TnoStubURLProtocol.reset()
            VaultUnlockPrompt.shared.clear()
            TnoStubURLProtocol.handler = { request in
                if request.url?.path.hasSuffix("/auth/vault-keys") == true {
                    return (row.keysStatus, "application/json", row.keysStatus == 200 ? vaultKeys(row.offered) : Data(#"{"detail":"down"}"#.utf8))
                }
                return (428, "application/json", mismatch)
            }
            do {
                _ = try await api.members(fid)
                XCTFail("expected VAULT_KEYS_CHANGED (\(row.name))")
            } catch {
                XCTAssertTrue(error is VaultKeysChangedError, "\(row.name): \(error)")
                XCTAssertEqual(error.localizedDescription, VAULT_KEYS_CHANGED, row.name)
                XCTAssertEqual(friendlyWriteError(error, "fallback"), VAULT_KEYS_CHANGED, row.name)
                XCTAssertFalse(OfflinePolicy.isApiRejection(error), row.name)
                XCTAssertFalse(OfflinePolicy.isSessionRejected(error), row.name)
                XCTAssertFalse(OfflinePolicy.isUnreachable(error), row.name)
            }
            XCTAssertEqual(captured("/auth/vault-keys").count, 1, "\(row.name): one refresh")
            XCTAssertEqual(captured("/members").count, 1 + row.resends, "\(row.name): never a loop")
            XCTAssertGreaterThanOrEqual(try XCTUnwrap(VaultCustody.heldKeyEpoch(fid)), row.held, "\(row.name): never backwards")
            assertSessionAndOtherFamilyKept(row.name)
            // Only the password helps now, unless the server refuses the very epoch it asked for.
            XCTAssertEqual(VaultUnlockPrompt.shared.familyId, row.resends == 0 ? fid : nil, row.name)
        }
        VaultUnlockPrompt.shared.clear()

        // A bundle at a LOWER epoch than the one held is never taken, and an equal one is no refresh.
        VaultCustody.lockInMemory()
        try hold(3)
        for offered in [2, 3] {
            let keys = try JSONDecoder().decode(VaultKeysOut.self, from: vaultKeys(offered))
            XCTAssertFalse(VaultCustody.refreshFamilyBundle(keys, familyId: fid, appLockEnabled: true, baseURL: baseUrl))
            XCTAssertEqual(VaultCustody.heldKeyEpoch(fid), 3)
            XCTAssertEqual(VaultCustody.heldKeyEpoch(other), 5)
        }

        // 3. Another request already brought the newer bundle: re-send at once, no second fetch.
        VaultCustody.lockInMemory()
        try hold(2)
        TnoStubURLProtocol.reset()
        memberCalls = 0
        TnoStubURLProtocol.handler = { request in
            if request.url?.path.hasSuffix("/auth/vault-keys") == true { return (200, "application/json", vaultKeys(2)) }
            memberCalls += 1
            return memberCalls == 1 ? (428, "application/json", mismatch) : (200, "application/json", Data("[]".utf8))
        }
        _ = try await api.members(fid)
        XCTAssertEqual(captured("/auth/vault-keys").count, 0, "the bundle was already refreshed")
        XCTAssertEqual(captured("/members").count, 2)

        // 4. The body names another family: no keys are fetched or re-sent for it.
        TnoStubURLProtocol.reset()
        TnoStubURLProtocol.handler = { _ in
            (428, "application/json", Data(#"{"detail":{"code":"vault_key_epoch_mismatch","family_id":"\#(other)"}}"#.utf8))
        }
        do { _ = try await api.members(fid); XCTFail("expected VAULT_KEYS_CHANGED") }
        catch { XCTAssertTrue(error is VaultKeysChangedError, "\(error)") }
        XCTAssertEqual(TnoStubURLProtocol.captured.count, 1)
    }

    /// The server-key prompt shows the fingerprint and says what to compare
    /// it against, in web's words (AuthProvider.tsx `SERVER_KEY_COMPARE_COPY`).
    @MainActor
    func testTheServerKeyPromptShowsTheFingerprintAndWhatToCompareItWith() async {
        XCTAssertEqual(
            MainViewModel.serverKeyCompareCopy,
            "Ask the person who runs the server for its security key fingerprint. If you run it yourself, its server-fingerprint command prints it. It must match the one below exactly. If it doesn't, or you can't check it, choose Cancel."
        )
        XCTAssertEqual(
            MainViewModel.serverKeyPromptMessage(origin: "https://health.example.org", fingerprint: "ABCD-EF01-2345"),
            "This device hasn't checked https://health.example.org yet. " +
                "Before it sends your encryption keys, make sure this really is your server.\n\n" +
                "Ask the person who runs the server for its security key fingerprint. If you run it yourself, " +
                "its server-fingerprint command prints it. It must match the one below exactly. " +
                "If it doesn't, or you can't check it, choose Cancel.\n\nABCD-EF01-2345"
        )
    }

    /// "Create account" opens the sign-up form; nothing is sent until the person submits it.
    /// TWIN: Android AuthRedesignTest `createAccountOpensTheFormWithTheLiveTerms`.
    @MainActor
    func testCreateAccountOpensTheSignUpForm() async throws {
        defer { TnoStubURLProtocol.reset() }
        TnoStubURLProtocol.reset()
        let baseUrl = URL(string: "http://tno-signup-open.localhost/")!
        let tokens = TokenStore(apiBase: { baseUrl.absoluteString })
        tokens.clear()
        defer { tokens.clear() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [TnoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { baseUrl })
        let repo = DossierMDRepository(api: api, tokens: tokens)
        TnoStubURLProtocol.handler = { _ in (500, "application/json", Data(#"{"detail":"unexpected"}"#.utf8)) }
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        vm.openSignup()
        XCTAssertTrue(vm.signupOpen)
        XCTAssertNil(vm.loginError)
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertFalse(TnoStubURLProtocol.captured.contains { $0.path.hasPrefix("/auth/opaque/register") })
    }

    /// Each sign-up refusal reads by `detail.code`. TWIN: Android AuthRedesignTest `signUpRefusalsMapByCode`.
    func testSignUpRefusalsMapByCode() {
        func refusal(_ status: Int, _ body: String) -> ApiError { .http(status: status, body: body, contentType: "application/json") }
        let wrongCode = signUpFailure(refusal(400, #"{"detail":{"code":"code_invalid","message":"x"}}"#), atCodeStep: true)
        XCTAssertFalse(wrongCode.restart)
        XCTAssertNotNil(wrongCode.message)
        let spent = signUpFailure(refusal(400, #"{"detail":{"code":"signup_unavailable","message":"Start again."}}"#), atCodeStep: true)
        XCTAssertEqual(spent.message, "Start again.")
        XCTAssertTrue(spent.restart)
        let changed = signUpFailure(refusal(400, #"{"detail":{"code":"account_policy_changed","message":"Terms changed."}}"#), atCodeStep: false)
        XCTAssertTrue(changed.reloadPolicy)
        XCTAssertEqual(signUpFailure(refusal(409, "{}"), atCodeStep: false).message, SIGNUP_FAILED)
    }
}

/// The (person, day) pairs a `sealDictatedNotes` read was asked for.
private final class DayReads {
    var asked: [String] = []
}

private final class TnoStubURLProtocol: URLProtocol {
    struct Captured {
        let path: String
        let headers: [String: String]
        let bodyText: String
    }

    private static let lock = NSLock()
    static var captured: [Captured] = []
    static var handler: ((URLRequest) -> (Int, String, Data))?

    static func reset() {
        lock.lock()
        captured.removeAll()
        handler = nil
        lock.unlock()
    }

    static func readBody(_ req: URLRequest) -> Data {
        if let d = req.httpBody { return d }
        guard let stream = req.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var out = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let n = stream.read(&buf, maxLength: buf.count)
            if n <= 0 { break }
            out.append(buf, count: n)
        }
        return out
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let body = Self.readBody(request)
        let entry = Captured(
            path: request.url?.path ?? "",
            headers: request.allHTTPHeaderFields ?? [:],
            bodyText: String(data: body, encoding: .utf8) ?? ""
        )
        Self.lock.lock()
        Self.captured.append(entry)
        let h = Self.handler
        Self.lock.unlock()

        let (status, contentType, data) = h?(request) ?? (500, "application/json", Data(#"{"detail":"no handler"}"#.utf8))
        let resp = HTTPURLResponse(
            url: request.url ?? URL(string: "http://localhost/")!,
            statusCode: status,
            httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": contentType]
        )!
        client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
