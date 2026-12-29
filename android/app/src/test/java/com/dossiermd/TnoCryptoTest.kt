package com.dossiermd

import com.dossiermd.data.FamilyMemberKeyOut
import com.dossiermd.data.VaultKeysOut
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File
import java.io.InputStreamReader
import java.math.BigInteger
import java.util.Base64

/**
 * Verifies Android Kotlin `TnoCrypto` & `VaultCustody` against
 * `../tests/fixtures/tno_crypto_vectors_v1.json` plus boundary invariants.
 */
class TnoCryptoTest {
    @After
    fun tearDown() {
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
    }

    private fun loadVectors(): JsonObject {
        val file = sequenceOf(
            File("../tests/fixtures/tno_crypto_vectors_v1.json"),
            File("../../tests/fixtures/tno_crypto_vectors_v1.json"),
            File("tests/fixtures/tno_crypto_vectors_v1.json"),
        ).firstOrNull { it.isFile }
        if (file != null) {
            return JsonParser.parseString(file.readText(Charsets.UTF_8)).asJsonObject
        }
        val stream = requireNotNull(javaClass.classLoader?.getResourceAsStream("tno_crypto_vectors_v1.json")) {
            "Missing tno_crypto_vectors_v1.json fixture"
        }
        return JsonParser.parseReader(InputStreamReader(stream, Charsets.UTF_8)).asJsonObject
    }

    @Test
    fun vectorsMatchByteForByte() {
        val root = loadVectors()

        // 1. X-Wing ML-KEM-768 + X25519
        val xw = root.getAsJsonObject("xwing")
        val kp = TnoCrypto.xwingKeygenDerand(TnoCrypto.hexToBytes(xw.get("seed").asString))
        assertEquals(xw.get("public_key").asString, TnoCrypto.bytesToHex(kp.publicKey))
        val (ct, ss) = TnoCrypto.xwingEncapsDerand(kp.publicKey, TnoCrypto.hexToBytes(xw.get("eseed").asString))
        assertEquals(xw.get("ciphertext").asString, TnoCrypto.bytesToHex(ct))
        assertEquals(xw.get("shared_secret").asString, TnoCrypto.bytesToHex(ss))
        assertEquals(xw.get("shared_secret").asString, TnoCrypto.bytesToHex(TnoCrypto.xwingDecaps(ct, kp)))

        val tampered = ct.copyOf().also { it[0] = (it[0].toInt() xor 1).toByte() }
        assertNotEquals(xw.get("shared_secret").asString, TnoCrypto.bytesToHex(TnoCrypto.xwingDecaps(tampered, kp)))

        // 2. Published RFC 9807 OPAQUE-P256-SHA256 (identity + Argon2id + NFKC equivalence)
        val opV2 = root.getAsJsonObject("opaque_rfc9807_v2")
        for (variantName in listOf("identity", "argon2id")) {
            val op = opV2.getAsJsonObject(variantName)
            val ksf = op.get("ksf").asString
            val ctx = op.get("context").asString.toByteArray(Charsets.US_ASCII)
            val serverId = op.get("server_identity").asString.toByteArray(Charsets.US_ASCII)
            val (_, blinded) = TnoCrypto.oprfBlind(
                password = op.get("password").asString,
                secretKey = op.get("secret_key").asString,
                detBlind = BigInteger(op.get("reg_blind").asString, 16),
            )
            assertEquals("[$variantName] reg_blinded", op.get("reg_blinded").asString, TnoCrypto.bytesToHex(blinded))

            val (regRec, regMuk) = TnoCrypto.opaqueClientFinishRegistration(
                password = op.get("password").asString,
                blindScalar = BigInteger(op.get("reg_blind").asString, 16),
                evaluatedElement = TnoCrypto.hexToBytes(op.get("reg_evaluated").asString),
                serverPublicKey = TnoCrypto.hexToBytes(op.get("server_static_pub").asString),
                userIdentity = op.get("user_identity").asString,
                secretKey = op.get("secret_key").asString,
                ksf = ksf,
                detEnvNonce = TnoCrypto.hexToBytes(op.get("env_nonce").asString),
                serverIdentity = serverId,
            )
            assertEquals(TnoCrypto.OPAQUE_RECORD_LEN, regRec.size)
            assertEquals(0x02.toByte(), regRec[0])
            assertEquals("[$variantName] registration_record", op.get("registration_record").asString, TnoCrypto.bytesToHex(regRec))
            assertEquals("[$variantName] muk", op.get("muk").asString, TnoCrypto.bytesToHex(regMuk))

            val loginState = TnoCrypto.opaqueClientStartLogin(
                password = op.get("password").asString,
                userIdentity = op.get("user_identity").asString,
                secretKey = op.get("secret_key").asString,
                ksf = ksf,
                detBlind = BigInteger(op.get("login_blind").asString, 16),
                detNonce = TnoCrypto.hexToBytes(op.get("client_nonce").asString),
                detEphPriv = BigInteger(op.get("client_eph_priv").asString, 16),
                context = ctx,
                serverIdentity = serverId,
            )
            assertEquals(TnoCrypto.OPAQUE_KE1_LEN, loginState.ke1.size)
            assertEquals("[$variantName] ke1", op.get("ke1").asString, TnoCrypto.bytesToHex(loginState.ke1))

            val finish = TnoCrypto.opaqueClientFinishLogin(loginState, TnoCrypto.hexToBytes(op.get("ke2").asString))
            assertEquals(TnoCrypto.OPAQUE_KE3_LEN, finish.ke3.size)
            assertEquals("[$variantName] ke3", op.get("ke3").asString, TnoCrypto.bytesToHex(finish.ke3))
            assertEquals("[$variantName] login muk", op.get("muk").asString, TnoCrypto.bytesToHex(finish.muk))
            assertEquals("[$variantName] session_key", op.get("session_key").asString, TnoCrypto.bytesToHex(finish.sessionKey))

            // NFKC password equivalence: composed & decomposed passwords produce byte-identical outputs
            if (op.has("nfkc_equivalent_password")) {
                val eqPw = op.get("nfkc_equivalent_password").asString
                val (_, eqBlinded) = TnoCrypto.oprfBlind(
                    password = eqPw,
                    secretKey = op.get("secret_key").asString,
                    detBlind = BigInteger(op.get("reg_blind").asString, 16),
                )
                assertEquals("[$variantName] NFKC reg_blinded", op.get("reg_blinded").asString, TnoCrypto.bytesToHex(eqBlinded))
                val eqState = TnoCrypto.opaqueClientStartLogin(
                    password = eqPw,
                    userIdentity = op.get("user_identity").asString,
                    secretKey = op.get("secret_key").asString,
                    ksf = ksf,
                    detBlind = BigInteger(op.get("login_blind").asString, 16),
                    detNonce = TnoCrypto.hexToBytes(op.get("client_nonce").asString),
                    detEphPriv = BigInteger(op.get("client_eph_priv").asString, 16),
                    context = ctx,
                    serverIdentity = serverId,
                )
                val eqFinish = TnoCrypto.opaqueClientFinishLogin(eqState, TnoCrypto.hexToBytes(op.get("ke2").asString))
                assertEquals("[$variantName] NFKC ke3", op.get("ke3").asString, TnoCrypto.bytesToHex(eqFinish.ke3))
                assertEquals("[$variantName] NFKC muk", op.get("muk").asString, TnoCrypto.bytesToHex(eqFinish.muk))
            }

            val wrappedUser = TnoCrypto.wrapUserPrivateBundle(
                muk = regMuk,
                xwingSeed = TnoCrypto.hexToBytes(xw.get("seed").asString),
                ed25519Seed = TnoCrypto.hexToBytes(op.get("user_ed25519_seed").asString),
                userId = op.get("user_id").asString,
                detNonce = TnoCrypto.hexToBytes(op.get("user_wrap_nonce").asString),
            )
            assertEquals("[$variantName] wrapped_user_bundle", op.get("wrapped_user_bundle").asString, TnoCrypto.bytesToHex(wrappedUser))
            val (unwrappedXw, unwrappedEd) = TnoCrypto.unwrapUserPrivateBundle(regMuk, wrappedUser, op.get("user_id").asString)
            assertEquals(xw.get("seed").asString, TnoCrypto.bytesToHex(unwrappedXw))
            assertEquals(op.get("user_ed25519_seed").asString, TnoCrypto.bytesToHex(unwrappedEd))
        }
        val legacyJournalMuk = TnoCrypto.hexToBytes(root.getAsJsonObject("opaque").get("muk").asString)

        // 3. X-Vault-Grant & Epoch Validity Window
        val vg = root.getAsJsonObject("vault_grant")
        val eh = vg.getAsJsonObject("epoch_header")
        val epoch = TnoCrypto.SignedGrantEpochWire(
            kid = eh.get("kid").asString,
            issuedAt = eh.get("issued_at").asLong,
            expiresAt = eh.get("expires_at").asLong,
            publicKeyB64u = eh.get("public_key").asString,
            issuerPublicKeyB64u = eh.get("issuer_public_key").asString,
            signatureB64u = eh.get("signature").asString,
        )
        val grantTs = vg.get("timestamp").asLong
        val sealed = TnoCrypto.sealVaultGrant(
            epoch = epoch,
            bundle = TnoCrypto.VaultKeyBundle(
                familyId = vg.get("family_id").asString,
                keyEpoch = vg.get("key_epoch").asInt,
                dkStandard = TnoCrypto.hexToBytes(vg.get("dk_standard").asString),
                dkPrivate = TnoCrypto.hexToBytes(vg.get("dk_private").asString),
                privVaultSeed = TnoCrypto.hexToBytes(vg.get("priv_vault_seed").asString),
            ),
            bearerToken = vg.get("bearer_token").asString,
            method = vg.get("method").asString,
            path = vg.get("path").asString,
            timestamp = grantTs,
            detEseed = TnoCrypto.hexToBytes(vg.get("grant_eseed").asString),
            detNonce = TnoCrypto.hexToBytes(vg.get("grant_nonce").asString),
        )
        assertEquals(vg.get("header_value").asString, sealed)

        // Epoch window: valid within [issuedAt - 300, expiresAt + 300], rejected outside
        TnoCrypto.verifyGrantEpoch(epoch, nowSec = epoch.issuedAt - 300L)
        TnoCrypto.verifyGrantEpoch(epoch, nowSec = epoch.expiresAt + 300L)
        try {
            TnoCrypto.verifyGrantEpoch(epoch, nowSec = epoch.expiresAt + 301L)
            fail("Expected expired grant epoch to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        try {
            TnoCrypto.verifyGrantEpoch(epoch, nowSec = epoch.issuedAt - 301L)
            fail("Expected future grant epoch to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }

        // 4. Envelope v2.1, v3 & Blind Index
        val env = root.getAsJsonObject("envelope")
        val ptStd = TnoCrypto.decryptEnvelopeV21(
            familyId = env.get("family_id").asString,
            slotKey = TnoCrypto.hexToBytes(env.get("dk_standard").asString),
            blob = TnoCrypto.hexToBytes(env.get("v21_std_ciphertext").asString),
            context = env.get("v21_std_context").asString,
        )
        assertEquals(env.get("v21_std_plaintext").asString, String(ptStd, Charsets.UTF_8))

        val ptPriv = TnoCrypto.decryptEnvelopeV21(
            familyId = env.get("family_id").asString,
            slotKey = TnoCrypto.hexToBytes(env.get("dk_private").asString),
            blob = TnoCrypto.hexToBytes(env.get("v21_priv_ciphertext").asString),
            context = env.get("v21_priv_context").asString,
        )
        assertEquals(env.get("v21_priv_plaintext").asString, String(ptPriv, Charsets.UTF_8))

        val bdek = TnoCrypto.decapsulateBatchDek(
            kemCiphertext = TnoCrypto.hexToBytes(env.get("v3_kem_ciphertext").asString),
            commitTag = TnoCrypto.hexToBytes(env.get("v3_commit_tag").asString),
            keypair = kp,
            familyId = env.get("family_id").asString,
            batchId = env.get("v3_batch_id").asString,
        )
        val ptV3 = TnoCrypto.decryptEnvelopeV3(
            familyId = env.get("family_id").asString,
            batchDek = bdek,
            blob = TnoCrypto.hexToBytes(env.get("v3_row_ciphertext").asString),
            context = env.get("v3_context").asString,
        )
        assertEquals(env.get("v3_plaintext").asString, String(ptV3, Charsets.UTF_8))
        assertEquals(
            env.get("blind_index_hex").asString,
            TnoCrypto.computeBlindIndex(
                TnoCrypto.hexToBytes(env.get("dk_standard").asString),
                env.get("blind_index_domain").asString,
                env.get("blind_index_input").asString,
            ),
        )

        // 5. Slot 0x04 Client-Only VK_Journal
        val jv4 = root.getAsJsonObject("journal_v4")
        val vkJ = TnoCrypto.hexToBytes(jv4.get("vk_journal").asString)
        val wrappedVkJ = TnoCrypto.wrapVkJournal(
            muk = legacyJournalMuk,
            vkJournal = vkJ,
            userId = jv4.get("user_id").asString,
            detNonce = TnoCrypto.hexToBytes(jv4.get("wrap_nonce").asString),
        )
        assertEquals(jv4.get("wrapped_vk_journal").asString, TnoCrypto.bytesToHex(wrappedVkJ))
        assertEquals(
            jv4.get("vk_journal").asString,
            TnoCrypto.bytesToHex(TnoCrypto.unwrapVkJournal(legacyJournalMuk, wrappedVkJ, jv4.get("user_id").asString)),
        )
        assertEquals(
            jv4.get("fallback_vk_journal").asString,
            TnoCrypto.bytesToHex(
                TnoCrypto.deriveFallbackVkJournal(
                    TnoCrypto.hexToBytes(xw.get("seed").asString),
                    jv4.get("user_id").asString,
                ),
            ),
        )
        val encJ = TnoCrypto.encryptJournalProse(
            vkJournal = vkJ,
            text = jv4.get("plaintext").asString,
            authorUserId = jv4.get("user_id").asString,
            entryDateIso = jv4.get("entry_date").asString,
            familyId = jv4.get("family_id").asString.uppercase(),
            memberId = jv4.get("member_id").asString,
            detNonce = TnoCrypto.hexToBytes(jv4.get("entry_nonce").asString),
        )
        assertEquals(jv4.get("encrypted_text").asString, encJ)
        assertEquals(
            TnoCrypto.OpenedJournal(jv4.get("plaintext").asString, jv4.get("family_id").asString, jv4.get("member_id").asString),
            TnoCrypto.decryptJournalProse(vkJ, encJ, jv4.get("user_id").asString, jv4.get("entry_date").asString),
        )

        // 6. Recovery Escrow v4
        val re4 = root.getAsJsonObject("recovery_escrow_v4")
        val recKp = TnoCrypto.xwingKeygenDerand(TnoCrypto.hexToBytes(re4.get("recovery_xwing_seed").asString))
        assertEquals(re4.get("recovery_public_key").asString, TnoCrypto.bytesToHex(recKp.publicKey))
        assertEquals(
            re4.get("contact_hash").asString,
            TnoCrypto.bytesToHex(TnoCrypto.recoveryContactHash(re4.get("email").asString)),
        )
        val escrowBlob = TnoCrypto.sealTier1ToRecovery(
            pubRecovery = recKp.publicKey,
            familyId = re4.get("family_id").asString,
            ownerUserId = re4.get("owner_user_id").asString,
            email = re4.get("email").asString,
            dkStandard = TnoCrypto.hexToBytes(re4.get("dk_standard").asString),
            privVaultSeed = TnoCrypto.hexToBytes(re4.get("priv_vault_seed").asString),
            minDelaySeconds = re4.get("min_delay_seconds").asInt,
            detEseed = TnoCrypto.hexToBytes(re4.get("encaps_seed").asString),
            detNonce = TnoCrypto.hexToBytes(re4.get("nonce").asString),
        )
        assertEquals(TnoCrypto.RECOVERY_ESCROW_V4_BLOB_LEN, escrowBlob.size)
        assertEquals(re4.get("blob_hex").asString, TnoCrypto.bytesToHex(escrowBlob))

        // 7. Server-Key Fingerprint v1
        val fpVec = root.getAsJsonObject("server_key_fingerprint_v1")
        val fpIssuer = TnoCrypto.hexToBytes(fpVec.get("issuer_public_key_hex").asString)
        val fpPubRec = TnoCrypto.hexToBytes(fpVec.get("pub_recovery_hex").asString)
        assertEquals(fpVec.get("pub_recovery_sha256_hex").asString, TnoCrypto.bytesToHex(TnoCrypto.sha256(fpPubRec)))
        assertEquals(fpVec.get("fingerprint").asString, TnoCrypto.serverKeyFingerprint(fpIssuer, fpPubRec))

        // 8. Recovery Key Wrap v4 (0x04 Argon2id, 173 B)
        val rw4 = root.getAsJsonObject("recovery_wrap_v4")
        val rwBlob = TnoCrypto.wrapRecoveryV4(
            recoveryKey = rw4.get("recovery_key").asString,
            familyId = rw4.get("family_id").asString,
            plaintext128 = TnoCrypto.hexToBytes(rw4.get("raw_128").asString),
            detSalt = TnoCrypto.hexToBytes(rw4.get("salt").asString),
            detNonce = TnoCrypto.hexToBytes(rw4.get("nonce").asString),
        )
        assertEquals(TnoCrypto.RECOVERY_WRAP_V4_LEN, rwBlob.size)
        assertEquals(0x04.toByte(), rwBlob[0])
        assertEquals(rw4.get("wrapped_hex").asString, TnoCrypto.bytesToHex(rwBlob))
        assertEquals(
            rw4.get("raw_128").asString,
            TnoCrypto.bytesToHex(
                TnoCrypto.unwrapRecoveryV4(
                    recoveryKey = "  " + rw4.get("recovery_key").asString.uppercase().replace(" ", "   ") + " ",
                    familyId = rw4.get("family_id").asString,
                    blob = rwBlob,
                ),
            ),
        )
        try {
            TnoCrypto.unwrapRecoveryV4(rw4.get("recovery_key").asString, "00000000-0000-0000-0000-000000000000", rwBlob)
            fail("Expected recovery wrap v4 unwrap with wrong family_id AAD to fail")
        } catch (_: Exception) {
            // expected
        }
    }

    @Test
    fun recoveryPhraseNormalisationMatchesTheSharedVectors() {
        val block = loadVectors().getAsJsonObject("recovery_phrase_normalization")
        val cases = block.getAsJsonArray("cases")
        assertTrue(cases.size() > 0)
        for (case in cases) {
            val c = case.asJsonObject
            assertEquals(
                c.get("name").asString,
                c.get("normalized").asString,
                TnoCrypto.normalizeRecoveryKey(c.get("input").asString),
            )
        }
        // A phrase pasted from a file with a byte-order mark opens the golden wrap.
        val rw4 = loadVectors().getAsJsonObject("recovery_wrap_v4")
        val pasted = "\uFEFF" + rw4.get("recovery_key").asString.uppercase().replace(" ", "\u00A0") + "\r\n"
        assertEquals(
            rw4.get("raw_128").asString,
            TnoCrypto.bytesToHex(
                TnoCrypto.unwrapRecoveryV4(
                    recoveryKey = pasted,
                    familyId = rw4.get("family_id").asString,
                    blob = TnoCrypto.hexToBytes(rw4.get("wrapped_hex").asString),
                ),
            ),
        )
    }

    @Test
    fun base64DecodeAndSecretKeyHelpers() {
        val raw = byteArrayOf(0xfb.toByte(), 0xff.toByte(), 0xfe.toByte(), 0x01, 0x02)
        val stdB64 = Base64.getEncoder().encodeToString(raw) // "+//+AQI="
        assertTrue(stdB64.contains("+") && stdB64.contains("/") && stdB64.endsWith("="))
        assertArrayEquals(raw, TnoCrypto.b64uDecode(stdB64))
        assertArrayEquals(raw, TnoCrypto.b64uDecode(TnoCrypto.b64uEncode(raw)))

        val sk = TnoCrypto.generateClientSecretKey()
        assertEquals(31, sk.length)
        assertTrue(sk.startsWith("DM3-"))
        assertEquals(27, TnoCrypto.normalizeClientSecretKey(sk).size)
    }

    @Test
    fun vaultCustodyHttpDatePathsSignaturesAndTwofaMuk() {
        // Pure-integer RFC-1123 HTTP-date parsing
        assertEquals(784_111_777L, VaultCustody.parseHttpDateSec("Sun, 06 Nov 1994 08:49:37 GMT"))
        assertEquals(0L, VaultCustody.parseHttpDateSec("Thu, 01 Jan 1970 00:00:00 GMT"))
        assertEquals(1_709_251_199L, VaultCustody.parseHttpDateSec("Thu, 29 Feb 2024 23:59:59 GMT"))
        assertNull(VaultCustody.parseHttpDateSec("Wed, 29 Feb 2023 12:00:00 GMT"))
        assertNull(VaultCustody.parseHttpDateSec("Sun, 06 Nov 1994 08:49:37 PST"))
        assertNull(VaultCustody.parseHttpDateSec(""))

        // Canonical API paths & family/unit path extraction
        val fid = "11111111-2222-3333-4444-555555555555"
        assertEquals("/api/v1/measurements", VaultCustody.canonicalApiPath("/api/v1/measurements?limit=10"))
        assertEquals("/families/$fid/records", VaultCustody.canonicalApiPath("/api/families/$fid/records"))
        assertEquals(fid, VaultCustody.familyIdFromPath("/families/$fid/records"))
        assertEquals(fid, VaultCustody.familyIdFromPath("/units/$fid/invitations"))
        assertEquals(fid, VaultCustody.familyIdFromPath("/api/units/${fid.uppercase()}"))
        assertNull(VaultCustody.familyIdFromPath("/me/api-tokens"))

        // Pending 2FA MUK stash/consume
        val muk = ByteArray(32) { (it + 7).toByte() }
        VaultCustody.stashPendingTwofaMuk(muk, "chal-1")
        assertNull(VaultCustody.consumePendingTwofaMuk("wrong-chal"))
        VaultCustody.stashPendingTwofaMuk(muk, "chal-2")
        val consumed = VaultCustody.consumePendingTwofaMuk("chal-2")
        assertNotNull(consumed)
        assertArrayEquals(muk, consumed)
        assertNull(VaultCustody.consumePendingTwofaMuk("chal-2"))

        // FamilyMemberKeyOut Ed25519 signature verification in unlockFromVaultKeys.
        // Nothing is unwrapped or held for a server whose issuer key is unauthenticated (C3,
        // fail closed), so this server's key is confirmed first, as a person would on first use.
        val unlockOrigin = "https://unlock.example.test"
        val unlockIssuer = TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(ByteArray(32) { (it + 77).toByte() }))
        val uid = "00000000-0000-0000-0000-000000000001"
        val xwingSeed = ByteArray(32) { (it + 1).toByte() }
        val edSeed = ByteArray(32) { (it + 33).toByte() }
        val userKp = TnoCrypto.xwingKeygenDerand(xwingSeed)
        val userSignPub = TnoCrypto.ed25519PublicKeyFromSeed(edSeed)
        val wrappedUser = TnoCrypto.wrapUserPrivateBundle(muk, xwingSeed, edSeed, uid)
        val aad = "fmk:v3:$fid:$uid:1".toByteArray(Charsets.US_ASCII)
        val fullVk = ByteArray(128) { (it + 9).toByte() }
        val wrappedVk = TnoCrypto.wrapKeyToXwing(userKp.publicKey, fullVk, aad)
        val validSig = TnoCrypto.ed25519Sign(
            edSeed,
            TnoCrypto.concat("dm-fmk-sig-v3|".toByteArray(Charsets.US_ASCII), aad, "|".toByteArray(Charsets.US_ASCII), wrappedVk),
        )
        val badSig = validSig.copyOf().also { it[0] = (it[0].toInt() xor 0xff).toByte() }

        val badVkOut = VaultKeysOut(
            user_id = uid,
            has_secret_key = false,
            pub_user_kem = TnoCrypto.b64uEncode(userKp.publicKey),
            pub_user_sign = TnoCrypto.b64uEncode(userSignPub),
            wrapped_user_keys = TnoCrypto.b64uEncode(wrappedUser),
            family_keys = listOf(
                FamilyMemberKeyOut(
                    family_id = fid,
                    key_epoch = 1,
                    strict_tno = false,
                    recovery_escrow_active = true,
                    wrapped_vk = TnoCrypto.b64uEncode(wrappedVk),
                    signer_user_id = uid,
                    signer_pub_user_sign = TnoCrypto.b64uEncode(userSignPub),
                    signature = TnoCrypto.b64uEncode(badSig),
                ),
            ),
            vault_epoch = emptyMap(),
        )
        VaultCustody.resetPinsForTest()
        try {
            VaultCustody.unlockFromVaultKeys(badVkOut, muk.copyOf())
            fail("Expected an unconfirmed server to unlock nothing")
        } catch (_: VaultCustody.ServerKeyUnverifiedException) {
            assertFalse(VaultCustody.hasBundle(fid))
            assertFalse(VaultCustody.hasJournalKey(uid))
        }
        VaultCustody.confirmServerKeyPin(unlockOrigin, unlockIssuer, null)
        VaultCustody.clearAll()
        com.dossiermd.data.VaultUnlockPrompt.clear()
        assertEquals(
            0,
            VaultCustody.unlockFromVaultKeys(badVkOut, muk.copyOf()),
        )
        assertFalse(VaultCustody.hasBundle(fid))
        assertEquals(com.dossiermd.data.FamilyKeyBlock.UNREADABLE, com.dossiermd.data.VaultUnlockPrompt.blockOf(fid))

        val goodVkOut = badVkOut.copy(
            family_keys = listOf(
                badVkOut.family_keys!!.single().copy(
                    pub_vault = TnoCrypto.b64uEncode(
                        TnoCrypto.xwingKeygenDerand(fullVk.copyOfRange(32, 64)).publicKey,
                    ),
                    pub_vault_private = TnoCrypto.b64uEncode(
                        TnoCrypto.xwingKeygenDerand(fullVk.copyOfRange(96, 128)).publicKey,
                    ),
                    signature = TnoCrypto.b64uEncode(validSig),
                ),
            ),
        )
        assertEquals(1, VaultCustody.unlockFromVaultKeys(goodVkOut, muk.copyOf()))
        assertTrue(VaultCustody.hasBundle(fid))
        assertTrue(VaultCustody.hasJournalKey(uid))

        // Missing signature on FamilyMemberKeyOut must be rejected
        VaultCustody.clearAll()
        com.dossiermd.data.VaultUnlockPrompt.clear()
        assertEquals(
            0,
            VaultCustody.unlockFromVaultKeys(
                goodVkOut.copy(family_keys = listOf(goodVkOut.family_keys!!.single().copy(signature = null))),
                muk.copyOf(),
            ),
        )
        assertFalse(VaultCustody.hasBundle(fid))
        assertEquals(com.dossiermd.data.FamilyKeyBlock.UNREADABLE, com.dossiermd.data.VaultUnlockPrompt.blockOf(fid))

        // Spoofed self-signed signer_pub_user_sign must be rejected (pinned strictly to ownEdPub)
        val rogueEdSeed = ByteArray(32) { (it + 99).toByte() }
        val rogueEdPub = TnoCrypto.ed25519PublicKeyFromSeed(rogueEdSeed)
        val rogueSig = TnoCrypto.ed25519Sign(
            rogueEdSeed,
            TnoCrypto.concat("dm-fmk-sig-v3|".toByteArray(Charsets.US_ASCII), aad, "|".toByteArray(Charsets.US_ASCII), wrappedVk),
        )
        VaultCustody.clearAll()
        com.dossiermd.data.VaultUnlockPrompt.clear()
        assertEquals(
            0,
            VaultCustody.unlockFromVaultKeys(
                goodVkOut.copy(
                    family_keys = listOf(
                        goodVkOut.family_keys!!.single().copy(
                            signer_user_id = uid,
                            signer_pub_user_sign = TnoCrypto.b64uEncode(rogueEdPub),
                            signature = TnoCrypto.b64uEncode(rogueSig),
                        ),
                    ),
                ),
                muk.copyOf(),
            ),
        )
        assertFalse(VaultCustody.hasBundle(fid))
        assertEquals(com.dossiermd.data.FamilyKeyBlock.UNREADABLE, com.dossiermd.data.VaultUnlockPrompt.blockOf(fid))

        // Mismatched vaultKeys.pub_user_sign must be rejected
        try {
            VaultCustody.unlockFromVaultKeys(
                goodVkOut.copy(pub_user_sign = TnoCrypto.b64uEncode(rogueEdPub)),
                muk.copyOf(),
            )
            fail("Expected mismatched pub_user_sign to throw")
        } catch (_: IllegalArgumentException) {
            // expected
        }

        // Mismatched fk.pub_vault must be rejected
        val wrongPvPub = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x5a.toByte() }).publicKey
        VaultCustody.clearAll()
        com.dossiermd.data.VaultUnlockPrompt.clear()
        assertEquals(
            0,
            VaultCustody.unlockFromVaultKeys(
                goodVkOut.copy(
                    family_keys = listOf(
                        goodVkOut.family_keys!!.single().copy(pub_vault = TnoCrypto.b64uEncode(wrongPvPub)),
                    ),
                ),
                muk.copyOf(),
            ),
        )
        assertFalse(VaultCustody.hasBundle(fid))
        assertEquals(com.dossiermd.data.FamilyKeyBlock.UNREADABLE, com.dossiermd.data.VaultUnlockPrompt.blockOf(fid))

        com.dossiermd.data.VaultUnlockPrompt.clear()

        // Empty family_keys with MUK still unlocks VK_Journal, and Mode B export/lock/restore round-trips
        VaultCustody.clearAll()
        assertEquals(0, VaultCustody.unlockFromVaultKeys(goodVkOut.copy(family_keys = emptyList()), muk.copyOf()))
        assertTrue(VaultCustody.hasJournalKey(uid))

        assertEquals(1, VaultCustody.unlockFromVaultKeys(goodVkOut, muk.copyOf()))
        val encDiary = requireNotNull(VaultCustody.encryptJournalText(uid, "2026-11-30", "Mode B custody test", "f1", "p1"))
        val exported = requireNotNull(VaultCustody.exportForAppLock())
        VaultCustody.lockInMemory()
        assertFalse(VaultCustody.hasBundle(fid))
        assertFalse(VaultCustody.hasJournalKey(uid))
        assertTrue(VaultCustody.restoreFromAppLock(exported))
        assertTrue(VaultCustody.hasBundle(fid))
        assertTrue(VaultCustody.hasJournalKey(uid))
        assertEquals("Mode B custody test", VaultCustody.decryptJournalText(uid, "2026-11-30", encDiary))
    }

    @Test
    fun ed25519SmallOrderAndEpochTofuSkewAndRollbackGuards() {
        val msg = "dossiermd-small-order-test".toByteArray(Charsets.UTF_8)
        // Neutral element O = (0, 1) -> [1, 0, ..., 0]
        val identityPt = ByteArray(32).apply { this[0] = 1 }
        // Forged (R = O, s = 0) signature for O must be rejected
        val forgedZeroSig = ByteArray(64).apply { this[0] = 1 }
        assertFalse(TnoCrypto.ed25519Verify(identityPt, msg, forgedZeroSig))

        // Order-2 point (0, -1) -> ec ff...ff 7f and order-4 point (i, 0) -> 00...00
        val order2Pt = TnoCrypto.hexToBytes("ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f")
        val order4Pt = ByteArray(32)
        assertFalse(TnoCrypto.ed25519Verify(order2Pt, msg, forgedZeroSig))
        assertFalse(TnoCrypto.ed25519Verify(order4Pt, msg, forgedZeroSig))

        // SignedGrantEpoch window, TOFU issuer pinning, bounded clock skew & rollback guard
        val issuerSeed1 = ByteArray(32) { (it + 11).toByte() }
        val issuerPub1 = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed1)
        val issuerSeed2 = ByteArray(32) { (it + 22).toByte() }
        val issuerPub2 = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed2)
        val epochPk = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 3).toByte() }).publicKey

        fun signEpoch(seed: ByteArray, pub: ByteArray, kid: String, issued: Long, expires: Long): TnoCrypto.SignedGrantEpochWire {
            val issuedBe = java.nio.ByteBuffer.allocate(8).putLong(issued).array()
            val expiresBe = java.nio.ByteBuffer.allocate(8).putLong(expires).array()
            val sigMsg = TnoCrypto.concat(
                "dm-grant-epoch-v1|".toByteArray(Charsets.US_ASCII),
                kid.toByteArray(Charsets.US_ASCII),
                issuedBe,
                expiresBe,
                epochPk,
            )
            val sig = TnoCrypto.ed25519Sign(seed, sigMsg)
            return TnoCrypto.SignedGrantEpochWire(
                kid = kid,
                issuedAt = issued,
                expiresAt = expires,
                publicKeyB64u = TnoCrypto.b64uEncode(epochPk),
                issuerPublicKeyB64u = TnoCrypto.b64uEncode(pub),
                signatureB64u = TnoCrypto.b64uEncode(sig),
            )
        }

        // Over-wide (> 86400s) or zero issuedAt epoch windows must be rejected
        val nowSec = System.currentTimeMillis() / 1000L
        try {
            TnoCrypto.verifyGrantEpoch(signEpoch(issuerSeed1, issuerPub1, "wide0001", nowSec, nowSec + 86_401L), nowSec = nowSec)
            fail("Expected >86400s epoch window to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        try {
            TnoCrypto.verifyGrantEpoch(signEpoch(issuerSeed1, issuerPub1, "zero0001", 0L, 3600L), nowSec = 100L)
            fail("Expected issuedAt=0 epoch to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        // expires_at <= 1e9 must NOT bypass expiry check
        try {
            TnoCrypto.verifyGrantEpoch(signEpoch(issuerSeed1, issuerPub1, "old00001", 100L, 3700L))
            fail("Expected small-timestamp expired epoch to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }

        // Confirmed first-use pin + extreme HTTP Date clamped to [-900, 900]. The pin is the
        // person's confirmation: an epoch alone never pins its own issuer (fail closed).
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
        val ep1 = signEpoch(issuerSeed1, issuerPub1, "ep000001", nowSec - 1000L, nowSec + 2600L)
        VaultCustody.cacheEpoch(ep1, dateHeader = "Sun, 06 Nov 1994 08:49:37 GMT")
        assertNull("an epoch pinned its own issuer with no confirmation", VaultCustody.currentEpochForTest())
        assertNull(VaultCustody.pinnedIssuerForTest())
        VaultCustody.confirmServerKeyPin("https://epoch.example.test", TnoCrypto.b64uEncode(issuerPub1), null)
        VaultCustody.cacheEpoch(ep1, dateHeader = "Sun, 06 Nov 1994 08:49:37 GMT")
        assertEquals(ep1, VaultCustody.currentEpochForTest())
        assertEquals(-900L, VaultCustody.currentClockSkewSecForTest())
        assertArrayEquals(issuerPub1, VaultCustody.pinnedIssuerForTest())

        // Rogue issuer key must be rejected by TOFU pin
        val epRogue = signEpoch(issuerSeed2, issuerPub2, "ep000002", nowSec - 1000L, nowSec + 2600L)
        VaultCustody.cacheEpoch(epRogue)
        assertEquals(ep1, VaultCustody.currentEpochForTest())

        // Epoch rollback > 3600s must be rejected
        val epAdvance = signEpoch(issuerSeed1, issuerPub1, "ep000003", nowSec - 800L, nowSec + 2800L)
        VaultCustody.cacheEpoch(epAdvance)
        assertEquals(epAdvance, VaultCustody.currentEpochForTest())
        val epRollback = signEpoch(issuerSeed1, issuerPub1, "ep000000", nowSec - 4500L, nowSec - 900L)
        VaultCustody.cacheEpoch(epRollback)
        assertEquals(epAdvance, VaultCustody.currentEpochForTest())

        // clearAll() (logout) MUST preserve server-key pin; rogue epoch still rejected
        VaultCustody.clearAll()
        assertArrayEquals(issuerPub1, VaultCustody.pinnedIssuerForTest())
        VaultCustody.cacheEpoch(epRogue)
        assertNull(VaultCustody.currentEpochForTest())

        // Test-only reset clears pins; with none left, no issuer is taken on trust again.
        VaultCustody.resetPinsForTest()
        assertNull(VaultCustody.pinnedIssuerForTest())
        VaultCustody.cacheEpoch(epRogue)
        assertNull(VaultCustody.currentEpochForTest())
    }
}
