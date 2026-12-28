package com.dossiermd

import com.dossiermd.security.TnoCrypto
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.InputStreamReader
import java.math.BigInteger

/**
 * Verifies Android Kotlin `TnoCrypto` byte-for-byte parity against
 * `tests/fixtures/tno_crypto_vectors_v1.json` (shared with Python `test_tno_crypto.py`,
 * Web `tnoCrypto.test.ts`, and iOS `TnoCryptoTwinTests.swift`).
 */
class TnoCryptoTwinTest {
    @Test
    fun tnoCryptoVectorsMatchByteForByte() {
        val stream = requireNotNull(javaClass.classLoader?.getResourceAsStream("tno_crypto_vectors_v1.json"))
        val root = JsonParser.parseReader(InputStreamReader(stream, Charsets.UTF_8)).asJsonObject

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
            assertEquals("[$variantName] ke3", op.get("ke3").asString, TnoCrypto.bytesToHex(finish.ke3))
            assertEquals("[$variantName] login muk", op.get("muk").asString, TnoCrypto.bytesToHex(finish.muk))
            assertEquals("[$variantName] session_key", op.get("session_key").asString, TnoCrypto.bytesToHex(finish.sessionKey))

            if (op.has("nfkc_equivalent_password")) {
                val eqState = TnoCrypto.opaqueClientStartLogin(
                    password = op.get("nfkc_equivalent_password").asString,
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
        }
        val legacyJournalMuk = TnoCrypto.hexToBytes(root.getAsJsonObject("opaque").get("muk").asString)

        // 3. Vault Grant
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
            timestamp = vg.get("timestamp").asLong,
            detEseed = TnoCrypto.hexToBytes(vg.get("grant_eseed").asString),
            detNonce = TnoCrypto.hexToBytes(vg.get("grant_nonce").asString),
        )
        assertEquals(vg.get("header_value").asString, sealed)

        // A device that holds no private key says so (flags & 0x08).
        val withoutPrivateKey = TnoCrypto.sealVaultGrant(
            epoch = epoch,
            bundle = TnoCrypto.VaultKeyBundle(
                familyId = vg.get("family_id").asString,
                keyEpoch = vg.get("key_epoch").asInt,
                dkStandard = TnoCrypto.hexToBytes(vg.get("dk_standard").asString),
                privVaultSeed = TnoCrypto.hexToBytes(vg.get("priv_vault_seed").asString),
                noPrivateKey = true,
            ),
            bearerToken = vg.get("bearer_token").asString,
            method = vg.get("method").asString,
            path = vg.get("path").asString,
            timestamp = vg.get("timestamp").asLong,
            detEseed = TnoCrypto.hexToBytes(vg.get("grant_eseed").asString),
            detNonce = TnoCrypto.hexToBytes(vg.get("grant_nonce").asString),
        )
        assertEquals(vg.get("no_private_key_header_value").asString, withoutPrivateKey)

        // 4. Envelope v2.1, v3 & blind index
        val env = root.getAsJsonObject("envelope")
        val ptStd = TnoCrypto.decryptEnvelopeV21(
            familyId = env.get("family_id").asString,
            slotKey = TnoCrypto.hexToBytes(env.get("dk_standard").asString),
            blob = TnoCrypto.hexToBytes(env.get("v21_std_ciphertext").asString),
            context = env.get("v21_std_context").asString,
        )
        assertEquals(env.get("v21_std_plaintext").asString, String(ptStd, Charsets.UTF_8))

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
        // ADR-0067: the context names the column, so a sibling column of the same row fails.
        val fieldCtx = root.getAsJsonObject("field_context")
        for (v in fieldCtx.getAsJsonArray("vectors")) {
            val o = v.asJsonObject
            assertEquals(
                o.get("context").asString,
                TnoCrypto.fieldContext(o.get("label").asString, o.get("row_id").asString, o.get("column").asString),
            )
        }
        assertThrows(IllegalArgumentException::class.java) { TnoCrypto.fieldContext("record", "a|b", "title_ciphertext") }
        assertThrows(IllegalArgumentException::class.java) { TnoCrypto.fieldContext("record", "abc", "Title") }
        for (v in fieldCtx.getAsJsonArray("swapped")) {
            val o = v.asJsonObject
            val name = o.get("ciphertext").asString
            val blob = TnoCrypto.hexToBytes(env.get(name).asString)
            val ctx = o.get("context").asString
            val failed = runCatching {
                if (name == "v3_row_ciphertext") {
                    TnoCrypto.decryptEnvelopeV3(env.get("family_id").asString, bdek, blob, ctx)
                } else {
                    val key = if (name == "v21_priv_ciphertext") "dk_private" else "dk_standard"
                    TnoCrypto.decryptEnvelopeV21(env.get("family_id").asString, TnoCrypto.hexToBytes(env.get(key).asString), blob, ctx)
                }
            }.isFailure
            assertTrue("$name must not open under $ctx", failed)
        }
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
        assertEquals(jv4.get("vk_journal").asString, TnoCrypto.bytesToHex(TnoCrypto.unwrapVkJournal(legacyJournalMuk, wrappedVkJ, jv4.get("user_id").asString)))
        assertEquals(
            jv4.get("fallback_vk_journal").asString,
            TnoCrypto.bytesToHex(TnoCrypto.deriveFallbackVkJournal(TnoCrypto.hexToBytes(xw.get("seed").asString), jv4.get("user_id").asString)),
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
        // Words sealed before the place was written: it is unknown, whatever family the server names.
        assertEquals(
            TnoCrypto.OpenedJournal(jv4.get("plaintext").asString, null, null),
            TnoCrypto.decryptJournalProse(vkJ, jv4.get("sealed_without_place").asString, jv4.get("user_id").asString,
                jv4.get("entry_date").asString, familyId = jv4.get("family_id").asString, entryId = "e1"),
        )
        // The words can't claim a place, and an id can't leave it out or break it.
        fun seal(family: String, member: String) = TnoCrypto.encryptJournalProse(vkJ, "family:x|member:y\nmine", "u1", "2026-11-30", family, member)
        assertEquals(TnoCrypto.OpenedJournal("family:x|member:y\nmine", "f1", "p1"), TnoCrypto.decryptJournalProse(vkJ, seal("f1", "p1"), "u1", "2026-11-30"))
        listOf("" to "p1", "f1" to " ", "f1|member:p2\n" to "p1", "f1|member:p2\nx" to "p1").forEach { (family, member) ->
            org.junit.Assert.assertThrows(IllegalArgumentException::class.java) { seal(family, member) }
        }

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
        assertEquals(
            fpVec.get("fingerprint").asString,
            TnoCrypto.serverKeyFingerprint(
                TnoCrypto.hexToBytes(fpVec.get("issuer_public_key_hex").asString),
                TnoCrypto.hexToBytes(fpVec.get("pub_recovery_hex").asString),
            ),
        )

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
        assertEquals(rw4.get("wrapped_hex").asString, TnoCrypto.bytesToHex(rwBlob))
        assertEquals(
            rw4.get("raw_128").asString,
            TnoCrypto.bytesToHex(
                TnoCrypto.unwrapRecoveryV4(
                    recoveryKey = rw4.get("recovery_key").asString,
                    familyId = rw4.get("family_id").asString,
                    blob = rwBlob,
                ),
            ),
        )
    }
}
