package com.dossiermd

import com.dossiermd.security.OutwardSeal
import com.dossiermd.security.TnoCrypto
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.AfterClass
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File

/**
 * `security/OutwardSeal.kt` against EVERY block of `tests/fixtures/outward_sharing_v1.json`
 * (ADR-0061). TWINS: `tests/test_outward_seal.py` ↔ web `outwardSeal.test.ts` ↔ iOS
 * `OutwardSealTests.swift`. The `copy` block is read by `ui/OutwardSharingTest.kt`.
 */
class OutwardSealTest {
    companion object {
        private val raw: JsonObject by lazy {
            val file = sequenceOf(
                File("../tests/fixtures/outward_sharing_v1.json"),
                File("../../tests/fixtures/outward_sharing_v1.json"),
            ).first { it.exists() }
            JsonParser.parseString(file.readText()).asJsonObject
        }
        private val consumed = java.util.concurrent.ConcurrentHashMap.newKeySet<String>().apply { addAll(listOf("version", "copy")) }

        private fun table(key: String): JsonElement {
            consumed += key
            return raw.get(key) ?: error("fixture has no table $key")
        }

        /** Every block of the fixture (bar `copy`, which `OutwardSharingTest` reads) is consumed. */
        @AfterClass
        @JvmStatic
        fun everyBlockRead() {
            val missing = raw.keySet() - consumed
            assertTrue("fixture blocks never read: $missing", missing.isEmpty())
        }

        private fun hex(s: String) = TnoCrypto.hexToBytes(s)
        private fun JsonObject.str(k: String): String? = get(k)?.takeUnless { it.isJsonNull }?.asString
        private fun JsonObject.bytes(k: String): ByteArray? = str(k)?.let(::hex)
    }

    @Test
    fun constants_match() {
        val c = table("constants").asJsonObject
        assertEquals(String(OutwardSeal.MAGIC), c.str("magic"))
        assertEquals(OutwardSeal.VERSION, c.get("envelope_version").asInt)
        assertEquals(OutwardSeal.HEADER_LEN, c.get("header_len").asInt)
        val purposes = c.getAsJsonObject("purposes")
        assertEquals(purposes.keySet(), OutwardSeal.PURPOSE_CODES.keys)
        for ((k, v) in OutwardSeal.PURPOSE_CODES) assertEquals(purposes.get(k).asInt, v)
        assertEquals(OutwardSeal.FLAG_LINK_KEY, c.getAsJsonObject("flags").get("link_key").asInt)
        assertEquals(OutwardSeal.FLAG_PASSWORD, c.getAsJsonObject("flags").get("password").asInt)
        val allowed = c.getAsJsonObject("allowed_flags")
        assertEquals(allowed.keySet(), OutwardSeal.ALLOWED_FLAGS.keys)
        for ((k, v) in OutwardSeal.ALLOWED_FLAGS) assertEquals(allowed.getAsJsonArray(k).map { it.asInt }.toSet(), v)
        assertEquals("dm-outward-v1", c.str("aad_prefix"))
        assertEquals(OutwardSeal.PASSWORD_ALPHABET, c.str("password_alphabet"))
        assertEquals(OutwardSeal.PASSWORD_LENGTH, c.get("password_length").asInt)
        assertEquals(OutwardSeal.KDF_PARAMS, c.str("kdf_params"))
        val a = c.getAsJsonObject("argon2")
        assertEquals(TnoCrypto.ARGON2_MEMORY_KIB, a.get("memory_kib").asInt)
        assertEquals(TnoCrypto.ARGON2_TIME, a.get("time_cost").asInt)
        assertEquals(TnoCrypto.ARGON2_PARALLELISM, a.get("parallelism").asInt)
        assertEquals(TnoCrypto.ARGON2_HASH_LEN, a.get("hash_len").asInt)
        assertEquals(OutwardSeal.SALT_LEN, a.get("salt_len").asInt)
        val k = ByteArray(32) { it.toByte() }
        val url = OutwardSeal.recipientUrl("https://app.example/", OutwardSeal.LANDING_REPORT, "abc_-1", k)
        assertEquals("https://app.example/report#token=abc_-1&k=${TnoCrypto.b64uEncode(k)}", url)
        assertEquals(
            "https://app.example/share#token=t&k=${TnoCrypto.b64uEncode(k)}",
            OutwardSeal.recipientUrl("https://app.example", OutwardSeal.LANDING_DOCUMENT, "t", k),
        )
        assertEquals("#token={token}&k={k_link_b64u}", c.str("url_fragment"))
        // The token is escaped as every capability link is (RFC 3986 unreserved kept), so the
        // URL is byte-identical with the server's capability_link.
        assertEquals(
            "https://app.example/report#token=a%20b%2Bc%2F%3D%26%23~%2A%27%28%29%21._-%C3%A9&k=${TnoCrypto.b64uEncode(k)}",
            OutwardSeal.recipientUrl("https://app.example", OutwardSeal.LANDING_REPORT, "a b+c/=&#~*'()!._-é", k),
        )
        assertEquals(
            "https://app.example/report#token=a%2Bb%3D&k=${TnoCrypto.b64uEncode(k)}",
            OutwardSeal.recipientUrl("https://app.example", OutwardSeal.LANDING_REPORT, "a+b=", k),
        )
    }

    @Test
    fun recipient_urls_match_the_server_byte_for_byte() {
        val u = table("url").asJsonObject
        val base = u.get("web_base").asString
        val landings = u.getAsJsonObject("landings")
        assertEquals(OutwardSeal.LANDING_REPORT, landings.get("report").asString)
        assertEquals(OutwardSeal.LANDING_DOCUMENT, landings.get("document").asString)
        assertEquals(OutwardSeal.LANDING_REPORT, landings.get("emergency").asString)
        val cases = u.getAsJsonArray("cases")
        assertTrue(cases.size() >= 6)
        for (c in cases.map { it.asJsonObject }) {
            val landing = landings.get(c.str("purpose")).asString
            val k = TnoCrypto.b64uDecode(c.str("k")!!)
            val token = c.str("token")!!
            // Built on this device's origin; the server's page URL is only checked against it.
            assertEquals(c.str("url_with_key"), OutwardSeal.recipientUrl(base, landing, token, k))
            assertEquals(c.str("url_with_key"), com.dossiermd.data.OutwardShares.keyedUrl(c.str("url"), token, landing, k, base))
        }
    }

    @Test
    fun password_normalisation() {
        for (e in table("password_norm").asJsonArray) {
            val o = e.asJsonObject
            assertEquals(o.str("input"), o.str("normalised"), OutwardSeal.normPassword(o.str("input")!!))
        }
    }

    @Test
    fun generated_passwords_are_three_groups_of_four_from_the_alphabet() {
        repeat(50) {
            val pw = OutwardSeal.generatePassword()
            assertTrue(pw, Regex("^[${OutwardSeal.PASSWORD_ALPHABET}]{4}(-[${OutwardSeal.PASSWORD_ALPHABET}]{4}){2}$").matches(pw))
        }
    }

    @Test
    fun password_kdf() {
        for (e in table("password_kdf").asJsonArray) {
            val o = e.asJsonObject
            assertEquals(OutwardSeal.KDF_PARAMS, o.str("kdf_params"))
            assertEquals(o.str("normalised"), OutwardSeal.normPassword(o.str("password")!!))
            val keys = OutwardSeal.passwordKeys(o.str("password")!!, o.bytes("salt")!!)
            assertArrayEquals(o.bytes("pw_master"), keys.pwMaster)
            assertArrayEquals(o.bytes("pw_root"), keys.pwRoot)
            assertArrayEquals(o.bytes("auth"), keys.auth)
            assertEquals(o.str("auth_b64u"), TnoCrypto.b64uEncode(keys.auth))
            assertArrayEquals(o.bytes("verifier"), keys.verifier)
        }
    }

    @Test
    fun content_keys() {
        for (e in table("cek").asJsonArray) {
            val o = e.asJsonObject
            val purpose = o.str("purpose")!!
            val blobId = o.str("blob_id")!!
            assertEquals(o.str("info"), OutwardSeal.cekInfo(purpose, o.get("flags").asInt, blobId))
            val cek = OutwardSeal.deriveCek(purpose, blobId, o.bytes("blob_salt")!!, o.bytes("k_link"), o.bytes("pw_root"))
            assertArrayEquals(o.bytes("cek"), cek)
        }
    }

    @Test
    fun envelopes_seal_byte_for_byte_and_open() {
        for (e in table("envelope").asJsonArray) {
            val o = e.asJsonObject
            val meta = JsonParser.parseString(o.str("meta_json")!!).asJsonObject
            val metaBytes = OutwardSeal.metaJson(
                asOf = meta.str("as_of")!!,
                contentType = meta.str("content_type")!!,
                filename = meta.str("filename"),
                subjectLabel = meta.str("subject_label"),
            )
            assertEquals(o.str("name"), o.str("meta_json"), String(metaBytes, Charsets.UTF_8))
            val frame = OutwardSeal.frame(metaBytes, o.bytes("body")!!)
            assertArrayEquals(o.bytes("frame"), frame)
            val kLink = o.bytes("k_link")
            o.str("k_link_b64u")?.let { assertEquals(it, TnoCrypto.b64uEncode(kLink!!)) }
            val env = OutwardSeal.seal(
                purpose = o.str("purpose")!!,
                blobId = o.str("blob_id")!!,
                plaintext = frame,
                kLink = kLink,
                pwRoot = o.bytes("pw_root"),
                blobSalt = o.bytes("blob_salt"),
                nonce = o.bytes("nonce"),
            )
            assertArrayEquals(o.str("name"), o.bytes("envelope"), env)
            assertArrayEquals(o.bytes("header"), env.copyOfRange(0, OutwardSeal.HEADER_LEN))
            val head = OutwardSeal.parseHeader(env)
            assertEquals(o.str("purpose"), head.purpose)
            assertEquals(o.str("blob_id"), head.blobId)
            OutwardSeal.requireHeader(env, head.purpose, head.flags, o.str("blob_id")!!.uppercase())
            val opened = OutwardSeal.open(o.bytes("envelope")!!, kLink, o.bytes("pw_root"))
            assertArrayEquals(frame, opened)
            val un = OutwardSeal.unframe(opened)
            assertEquals(meta, un.meta)
            assertArrayEquals(o.bytes("body"), un.body)
        }
    }

    @Test
    fun a_header_not_matching_the_reservation_is_refused() {
        val o = table("envelope").asJsonArray[0].asJsonObject
        val env = o.bytes("envelope")!!
        val head = OutwardSeal.parseHeader(env)
        for (bad in listOf(
            Triple("document", head.flags, head.blobId),
            Triple(head.purpose, head.flags or OutwardSeal.FLAG_PASSWORD, head.blobId),
            Triple(head.purpose, head.flags, "00000000-0000-4000-8000-000000000000"),
        )) {
            try {
                OutwardSeal.requireHeader(env, bad.first, bad.second, bad.third)
                fail("accepted $bad")
            } catch (_: OutwardSeal.EnvelopeException) {
            }
        }
    }

    @Test
    fun negatives_fail_where_the_fixture_says() {
        for (e in table("negative").asJsonArray) {
            val o = e.asJsonObject
            val env = o.bytes("envelope")!!
            val failsAt = o.str("fails_at")
            val headerOk = runCatching { OutwardSeal.parseHeader(env) }.isSuccess
            if (failsAt == "header") {
                assertTrue("${o.str("name")} should fail at the header", !headerOk)
            } else {
                assertEquals("open", failsAt)
                assertTrue("${o.str("name")} should pass the header", headerOk)
            }
            val opened = runCatching { OutwardSeal.open(env, o.bytes("k_link"), o.bytes("pw_root")) }
            assertTrue("${o.str("name")} opened", opened.isFailure)
        }
    }

    @Test
    fun values_wrapped_under_a_family_key() {
        for (e in table("wrap").asJsonArray) {
            val o = e.asJsonObject
            val dk = o.bytes("dk")!!
            val aad = o.str("aad")!!
            val value = OutwardSeal.wrapUnderFamilyKey(dk, o.get("slot").asInt, o.bytes("secret")!!, aad, o.bytes("nonce"))
            assertArrayEquals(o.str("name"), o.bytes("value"), value)
            val (slot, secret) = OutwardSeal.unwrapUnderFamilyKey(dk, value, aad)
            assertEquals(o.get("slot").asInt, slot)
            assertArrayEquals(o.bytes("secret"), secret)
            assertTrue(runCatching { OutwardSeal.unwrapUnderFamilyKey(dk, value, "$aad|x") }.isFailure)
        }
        val em = raw.getAsJsonObject("emergency")
        val sched = table("wrap").asJsonArray.first { it.asJsonObject.str("name") == "schedule" }.asJsonObject
        assertEquals(sched.str("aad"), OutwardSeal.scheduleKeyAad(em.str("family_id")!!, "66666666-7777-4888-9999-aaaaaaaaaaaa"))
        assertEquals(
            "dm-outward-ekey-v1|${em.str("grant_id")}|${em.get("epoch").asInt}",
            OutwardSeal.emergencyKeyAad(em.str("grant_id")!!, em.get("epoch").asInt),
        )
    }

    @Test
    fun emergency_keys_and_the_v5_share_b_frame() {
        val o = table("emergency").asJsonObject
        val fid = o.str("family_id")!!
        val gid = o.str("grant_id")!!
        val rid = o.str("request_id")!!
        val epoch = o.get("epoch").asInt
        assertEquals(o.str("k_emergency_info"), OutwardSeal.emergencyKeyInfo(fid, gid, epoch))
        val k = OutwardSeal.emergencyKey(o.bytes("share_a")!!, o.bytes("share_b")!!, fid, gid, epoch)
        assertArrayEquals(o.bytes("k_emergency"), k)
        assertEquals(o.str("share_a_aad"), OutwardSeal.shareAAad(gid, epoch))
        assertEquals(o.str("share_b_aad"), OutwardSeal.shareBAad(gid, epoch))
        assertEquals(o.str("share_b_release_aad"), OutwardSeal.shareBReleaseAad(gid, rid, epoch))
        val contact = TnoCrypto.recoveryContactHash(o.str("owner_email")!!)
        assertArrayEquals(o.bytes("contact_hash"), contact)
        val frame = OutwardSeal.shareBFrameV5(gid, o.str("owner_id")!!, contact, o.get("delay_seconds").asInt, epoch, o.bytes("share_b")!!)
        assertArrayEquals(o.bytes("share_b_frame_v5"), frame)

        // The contact side joins the two shares the server never holds together.
        val kp = TnoCrypto.xwingKeygen()
        val wa = TnoCrypto.wrapKeyToXwing(kp.publicKey, o.bytes("share_a")!!, OutwardSeal.shareAAad(gid, epoch).toByteArray())
        val wb = TnoCrypto.wrapKeyToXwing(kp.publicKey, o.bytes("share_b")!!, OutwardSeal.shareBReleaseAad(gid, rid, epoch).toByteArray())
        assertArrayEquals(o.bytes("k_emergency"), OutwardSeal.contactEmergencyKey(kp, fid, gid, rid, epoch, wa, wb))
        // A share wrapped for another request does not open.
        val other = OutwardSeal.shareBReleaseAad(gid, "00000000-0000-4000-8000-000000000001", epoch)
        val wrong = TnoCrypto.wrapKeyToXwing(kp.publicKey, o.bytes("share_b")!!, other.toByteArray())
        assertTrue(runCatching { OutwardSeal.contactEmergencyKey(kp, fid, gid, rid, epoch, wa, wrong) }.isFailure)
    }

    @Test
    fun safety_codes_match_the_fixture() {
        val vectors = table("safety_code").asJsonArray
        assertTrue(vectors.size() >= 3)
        for (e in vectors) {
            val o = e.asJsonObject
            val code = OutwardSeal.safetyCode(o.str("family_id")!!, o.bytes("pub_vault")!!)
            assertEquals(o.str("family_id"), o.str("code"), code)
            assertEquals(35, code.length)
            assertTrue(o.str("hash_input_prefix")!!.endsWith("|${o.str("family_id")!!.lowercase()}|"))
        }
    }

    @Test
    fun the_emergency_approval_seals_and_opens_like_the_fixture() {
        val o = table("approval").asJsonObject
        val dk = o.bytes("dk")!!
        val fid = o.str("family_id")!!
        val gid = o.str("grant_id")!!
        val approval = OutwardSeal.EmergencyApproval(
            o.get("seq").asInt, gid, o.str("connection_id")!!, o.str("contact_family_id")!!,
            OutwardSeal.contactKeySha256(o.bytes("contact_pub_vault")!!), o.str("member_id")!!,
            o.get("delay_hours").asInt, o.get("include_private").asBoolean,
        )
        assertEquals(o.str("aad"), OutwardSeal.emergencyApprovalAad(fid, gid))
        assertEquals(o.str("plaintext"), String(approval.toJson(), Charsets.UTF_8))
        val sealed = OutwardSeal.sealEmergencyApproval(dk, o.get("slot").asInt, fid, approval, o.bytes("nonce"))
        assertArrayEquals(o.bytes("value"), sealed)
        assertEquals(o.str("value_b64u"), TnoCrypto.b64uEncode(sealed))
        assertTrue(o.str("value_b64u")!!.length <= o.get("max_len").asInt)
        // Opened from the fixture's ciphertext, under the slot's key only.
        assertEquals(approval, OutwardSeal.openEmergencyApproval(o.bytes("value")!!, fid, gid) { if (it == o.get("slot").asInt) dk else null })
        assertNull(OutwardSeal.openEmergencyApproval(o.bytes("value")!!, fid, "00000000-0000-4000-8000-000000000000") { dk })
        assertNull(OutwardSeal.openEmergencyApproval(o.bytes("value")!!, fid, gid) { ByteArray(32) })
        assertNull(OutwardSeal.openEmergencyApproval(o.bytes("value")!!, fid, gid) { null })
        assertNull(OutwardSeal.EmergencyApproval.parse("{\"v\":2}".toByteArray()))
        for (badSeq in listOf("0", "-1", "2147483648", "1.5", "\"3\"")) {
            assertNull(badSeq, OutwardSeal.EmergencyApproval.parse(o.str("plaintext")!!.replace("\"seq\":3", "\"seq\":$badSeq").toByteArray()))
        }
        assertNull(OutwardSeal.EmergencyApproval.parse(o.str("plaintext")!!.replace("\"seq\":3,", "").toByteArray()))
        assertNull(OutwardSeal.EmergencyApproval.parse(o.str("plaintext")!!.replace("\"delay_hours\":24", "\"delay_hours\":\"24\"").toByteArray()))
    }

    @Test
    fun the_approval_check_refuses_every_difference() {
        val o = raw.getAsJsonObject("approval")
        val fid = o.str("family_id")!!
        val contactFamily = o.str("contact_family_id")!!
        val pub = o.bytes("contact_pub_vault")!!
        val approval = OutwardSeal.EmergencyApproval(3, o.str("grant_id")!!, o.str("connection_id")!!, contactFamily,
            OutwardSeal.contactKeySha256(pub), o.str("member_id")!!, 24, false)
        val grant = OutwardSeal.GrantSettings(approval.grantId, approval.connectionId, approval.memberId, 24, false)
        fun check(
            g: OutwardSeal.GrantSettings = grant,
            a: OutwardSeal.EmergencyApproval? = approval,
            known: String? = contactFamily,
            contact: String = contactFamily,
            key: ByteArray = pub,
            minSeq: Int = 0,
        ) = OutwardSeal.checkEmergencyApproval(fid, known, contact, key, g, a, minSeq)
        assertTrue(check())
        assertTrue(check(minSeq = 3))
        assertTrue(!check(minSeq = 4))
        assertTrue(!check(a = approval.copy(seq = 0)))
        assertTrue(check(g = grant.copy(grantId = grant.grantId.uppercase())))
        assertTrue(!check(a = null))
        assertTrue(!check(key = ByteArray(pub.size) { 1 }))
        assertTrue(!check(g = grant.copy(delayHours = 1)))
        assertTrue(!check(g = grant.copy(includePrivate = true)))
        assertTrue(!check(g = grant.copy(memberId = fid)))
        assertTrue(!check(g = grant.copy(connectionId = fid)))
        assertTrue(!check(g = grant.copy(grantId = fid)))
        assertTrue(!check(known = null))
        assertTrue(!check(known = fid, contact = fid, a = approval.copy(contactFamilyId = fid)))
        assertTrue(!check(known = "00000000-0000-4000-8000-000000000000"))
    }

    @Test
    fun a_link_key_only_and_a_password_only_copy_never_share_a_key() {
        val salt = ByteArray(16) { it.toByte() }
        val key = ByteArray(32) { 7 }
        val id = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
        val a = OutwardSeal.deriveCek("report", id, salt, key, null)
        assertTrue(runCatching { OutwardSeal.deriveCek("report", id, salt, null, key) }.isFailure)
        val b = OutwardSeal.deriveCek("schedule", id, salt, null, key)
        assertTrue(!a.contentEquals(b))
        assertNull(OutwardSeal.normPassword("  "))
    }
}
