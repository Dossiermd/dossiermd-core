package com.dossiermd.security

import java.nio.ByteBuffer
import java.security.SecureRandom
import java.util.UUID

/**
 * Device-sealed outward sharing: the envelope, its keys and the password layer (ADR-0061;
 * the flags byte is part of the content-key `info`).
 *
 * The device seals every outward copy (doctor link, document link, scheduled run, emergency
 * snapshot). The link key and the password never leave this object except as the URL fragment
 * the person copies or shares themselves; nothing here logs, persists or sends them.
 *
 * Reuses [TnoCrypto]'s HKDF, AES-GCM and Argon2id; no new crypto dependency.
 *
 * TWINS: web `web/src/lib/outwardSeal.ts` ↔ iOS `Security/OutwardSeal.swift` ↔ Python reference
 * `app/security/outward_seal.py`. All read `tests/fixtures/outward_sharing_v1.json`
 * (`OutwardSealTest.kt` here).
 */
object OutwardSeal {
    private val rng = SecureRandom()

    val MAGIC: ByteArray = "DMOS".toByteArray(Charsets.US_ASCII)
    const val VERSION = 0x01
    const val HEADER_LEN = 40
    const val NONCE_LEN = 12
    const val TAG_LEN = 16
    const val MIN_ENVELOPE_LEN = HEADER_LEN + NONCE_LEN + TAG_LEN
    const val KEY_LEN = 32
    const val SALT_LEN = 16
    private val AAD_PREFIX = "dm-outward-v1".toByteArray(Charsets.US_ASCII)

    const val FLAG_LINK_KEY = 0x01
    const val FLAG_PASSWORD = 0x02

    const val SLOT_STANDARD = 0x01
    const val SLOT_PRIVATE = 0x02

    const val PASSWORD_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    const val PASSWORD_LENGTH = 12
    const val KDF_PARAMS = "argon2id-19456-2-1"

    /** Purpose name → envelope code. */
    val PURPOSE_CODES: Map<String, Int> = linkedMapOf(
        "report" to 0x01,
        "document" to 0x02,
        "schedule" to 0x03,
        "emergency" to 0x04,
    )
    private val PURPOSE_NAMES: Map<Int, String> = PURPOSE_CODES.entries.associate { it.value to it.key }

    /** The key mixes each purpose may use: a schedule is password-only, an emergency snapshot
     *  link-key-only, a report or document always has a link key and maybe a password. */
    val ALLOWED_FLAGS: Map<String, Set<Int>> = mapOf(
        "report" to setOf(FLAG_LINK_KEY, FLAG_LINK_KEY or FLAG_PASSWORD),
        "document" to setOf(FLAG_LINK_KEY, FLAG_LINK_KEY or FLAG_PASSWORD),
        "schedule" to setOf(FLAG_PASSWORD),
        "emergency" to setOf(FLAG_LINK_KEY),
    )

    /** An envelope header or body that must not be stored or opened. */
    class EnvelopeException(message: String) : SecurityException(message)

    data class Header(val purpose: String, val flags: Int, val blobId: String, val blobSalt: ByteArray)

    // --- helpers -------------------------------------------------------------------------------

    /** Lowercase 32-hex form of a UUID, no hyphens (the `info` uses it). */
    fun blobIdHex(blobId: String): String = UUID.fromString(blobId).toString().replace("-", "")

    private fun uuidBytes(id: String): ByteArray = TnoCrypto.hexToBytes(blobIdHex(id))

    private fun uuidFromBytes(b: ByteArray): String {
        val buf = ByteBuffer.wrap(b)
        return UUID(buf.long, buf.long).toString()
    }

    fun random(n: Int): ByteArray = ByteArray(n).also { rng.nextBytes(it) }

    // --- password layer ---------------------------------------------------------

    /** Drop ASCII spaces and hyphens, uppercase ASCII letters; null for any other character or
     *  an empty result. The length is not checked (a wrong length is just a wrong password). */
    fun normPassword(pw: String): String? {
        val out = StringBuilder()
        for (ch in pw) {
            if (ch == ' ' || ch == '-') continue
            val up = if (ch in 'a'..'z') ch - 32 else ch
            if (up !in PASSWORD_ALPHABET) return null
            out.append(up)
        }
        return out.toString().ifEmpty { null }
    }

    /** 12 symbols from the alphabet, shown as three groups of four (`ABCD-EFGH-JKMN`). */
    fun generatePassword(): String {
        val raw = CharArray(PASSWORD_LENGTH) { PASSWORD_ALPHABET[rng.nextInt(PASSWORD_ALPHABET.length)] }
        return (0 until PASSWORD_LENGTH step 4).joinToString("-") { String(raw, it, 4) }
    }

    class PasswordKeys(val pwMaster: ByteArray, val pwRoot: ByteArray, val auth: ByteArray, val verifier: ByteArray) {
        fun zeroize() {
            TnoCrypto.zeroize(pwMaster); TnoCrypto.zeroize(pwRoot); TnoCrypto.zeroize(auth)
        }
    }

    fun passwordKeys(password: String, salt: ByteArray): PasswordKeys {
        val normed = normPassword(password) ?: throw IllegalArgumentException("password has characters outside the share alphabet")
        require(salt.size == SALT_LEN) { "salt must be 16 bytes" }
        val pwBytes = normed.toByteArray(Charsets.UTF_8)
        val pwMaster = try {
            TnoCrypto.argon2id(pwBytes, salt)
        } finally {
            TnoCrypto.zeroize(pwBytes)
        }
        val pwRoot = TnoCrypto.hkdfSha256(pwMaster, null, "dm-outward-pw-root-v1".toByteArray(Charsets.US_ASCII), KEY_LEN)
        val auth = TnoCrypto.hkdfSha256(pwMaster, null, "dm-outward-pw-auth-v1".toByteArray(Charsets.US_ASCII), KEY_LEN)
        return PasswordKeys(pwMaster, pwRoot, auth, TnoCrypto.sha256(auth))
    }

    // --- content key and envelope ------------------------------------------------

    fun flagsFor(linkKey: Boolean, password: Boolean): Int =
        (if (linkKey) FLAG_LINK_KEY else 0) or (if (password) FLAG_PASSWORD else 0)

    fun cekInfo(purpose: String, flags: Int, blobId: String): String =
        "dm-outward-cek-v1|$purpose|${"%02x".format(flags)}|${blobIdHex(blobId)}"

    fun deriveCek(purpose: String, blobId: String, blobSalt: ByteArray, kLink: ByteArray?, pwRoot: ByteArray?): ByteArray {
        val flags = flagsFor(kLink != null, pwRoot != null)
        val allowed = ALLOWED_FLAGS[purpose] ?: throw EnvelopeException("unknown purpose")
        if (flags !in allowed) throw EnvelopeException("key mix not allowed for this purpose")
        if ((kLink != null && kLink.size != KEY_LEN) || (pwRoot != null && pwRoot.size != KEY_LEN)) {
            throw EnvelopeException("keys are 32 bytes")
        }
        if (blobSalt.size != SALT_LEN) throw EnvelopeException("blob salt must be 16 bytes")
        val ikm = TnoCrypto.concat(kLink ?: ByteArray(0), pwRoot ?: ByteArray(0))
        return try {
            TnoCrypto.hkdfSha256(ikm, blobSalt, cekInfo(purpose, flags, blobId).toByteArray(Charsets.US_ASCII), KEY_LEN)
        } finally {
            TnoCrypto.zeroize(ikm)
        }
    }

    fun buildHeader(purpose: String, flags: Int, blobId: String, blobSalt: ByteArray): ByteArray {
        val code = PURPOSE_CODES[purpose] ?: throw EnvelopeException("unknown purpose")
        return TnoCrypto.concat(MAGIC, byteArrayOf(VERSION.toByte(), code.toByte(), flags.toByte(), 0), uuidBytes(blobId), blobSalt)
    }

    /** Bytes 0–39 of an envelope, checked exactly as the server checks them. */
    fun parseHeader(envelope: ByteArray): Header {
        if (envelope.size < MIN_ENVELOPE_LEN) throw EnvelopeException("envelope too short")
        if (!envelope.copyOfRange(0, 4).contentEquals(MAGIC)) throw EnvelopeException("bad magic")
        if (envelope[4].toInt() and 0xff != VERSION) throw EnvelopeException("unknown version")
        val purpose = PURPOSE_NAMES[envelope[5].toInt() and 0xff] ?: throw EnvelopeException("unknown purpose")
        val flags = envelope[6].toInt() and 0xff
        if (flags !in ALLOWED_FLAGS.getValue(purpose)) throw EnvelopeException("flags not allowed for this purpose")
        if (envelope[7].toInt() != 0) throw EnvelopeException("reserved byte set")
        return Header(purpose, flags, uuidFromBytes(envelope.copyOfRange(8, 24)), envelope.copyOfRange(24, 40))
    }

    /** The frame's meta, serialised the one way every client does (Python
     *  `json.dumps(…, separators=(",", ":"), ensure_ascii=False)`): these keys in this order. */
    fun metaJson(asOf: String, contentType: String, filename: String?, subjectLabel: String?): ByteArray {
        val s = "{\"v\":1,\"as_of\":${jsonString(asOf)},\"content_type\":${jsonString(contentType)}," +
            "\"filename\":${filename?.let(::jsonString) ?: "null"}," +
            "\"subject_label\":${subjectLabel?.let(::jsonString) ?: "null"}}"
        return s.toByteArray(Charsets.UTF_8)
    }

    private fun jsonString(v: String): String = buildString {
        append('"')
        for (c in v) {
            when (c) {
                '"' -> append("\\\"")
                '\\' -> append("\\\\")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                '\b' -> append("\\b")
                '\u000c' -> append("\\f")
                else -> if (c < ' ') append("\\u%04x".format(c.code)) else append(c)
            }
        }
        append('"')
    }

    fun frame(meta: ByteArray, body: ByteArray): ByteArray =
        TnoCrypto.concat(ByteBuffer.allocate(4).putInt(meta.size).array(), meta, body)

    class Unframed(val meta: com.google.gson.JsonObject, val body: ByteArray)

    fun unframe(plaintext: ByteArray): Unframed {
        if (plaintext.size < 4) throw EnvelopeException("frame too short")
        val metaLen = ByteBuffer.wrap(plaintext, 0, 4).int.toLong() and 0xffffffffL
        if (4 + metaLen > plaintext.size) throw EnvelopeException("frame meta overruns")
        val metaText = String(plaintext, 4, metaLen.toInt(), Charsets.UTF_8)
        val meta = runCatching { com.google.gson.JsonParser.parseString(metaText) }.getOrNull()
            ?.takeIf { it.isJsonObject }?.asJsonObject
            ?: throw EnvelopeException("unknown frame meta")
        val v = meta.get("v")
        if (v == null || !v.isJsonPrimitive || !v.asJsonPrimitive.isNumber || v.asInt != 1) {
            throw EnvelopeException("unknown frame meta")
        }
        return Unframed(meta, plaintext.copyOfRange(4 + metaLen.toInt(), plaintext.size))
    }

    /** Seal [plaintext] (a frame) for [blobId]. Fixed [blobSalt]/[nonce] exist for the
     *  fixture tests only; production passes neither. */
    fun seal(
        purpose: String,
        blobId: String,
        plaintext: ByteArray,
        kLink: ByteArray?,
        pwRoot: ByteArray?,
        blobSalt: ByteArray? = null,
        nonce: ByteArray? = null,
    ): ByteArray {
        val salt = blobSalt ?: random(SALT_LEN)
        val iv = nonce ?: random(NONCE_LEN)
        val flags = flagsFor(kLink != null, pwRoot != null)
        val cek = deriveCek(purpose, blobId, salt, kLink, pwRoot)
        val header = buildHeader(purpose, flags, blobId, salt)
        return try {
            TnoCrypto.concat(header, iv, TnoCrypto.aesGcmEncrypt(cek, iv, plaintext, TnoCrypto.concat(AAD_PREFIX, header)))
        } finally {
            TnoCrypto.zeroize(cek)
        }
    }

    /** The plaintext frame, or an exception for any header, key-mix or tag failure. */
    fun open(envelope: ByteArray, kLink: ByteArray?, pwRoot: ByteArray?): ByteArray {
        val head = parseHeader(envelope)
        if (head.flags != flagsFor(kLink != null, pwRoot != null)) throw EnvelopeException("key mix does not match the envelope")
        val cek = deriveCek(head.purpose, head.blobId, head.blobSalt, kLink, pwRoot)
        return try {
            TnoCrypto.aesGcmDecrypt(
                cek,
                envelope.copyOfRange(HEADER_LEN, HEADER_LEN + NONCE_LEN),
                envelope.copyOfRange(HEADER_LEN + NONCE_LEN, envelope.size),
                TnoCrypto.concat(AAD_PREFIX, envelope.copyOfRange(0, HEADER_LEN)),
            )
        } finally {
            TnoCrypto.zeroize(cek)
        }
    }

    /** Refuse a sealed envelope whose header does not match what the server reserved, before
     *  it goes on the wire: a mismatch is a bug on this device, never something to send. */
    fun requireHeader(envelope: ByteArray, purpose: String, flags: Int, blobId: String) {
        val head = parseHeader(envelope)
        if (head.purpose != purpose || head.flags != flags || !head.blobId.equals(blobId, ignoreCase = true)) {
            throw EnvelopeException("envelope header does not match the reservation")
        }
    }

    // --- values sealed under a family key -----------------------------------------------

    fun scheduleKeyAad(familyId: String, scheduleId: String): String =
        "dm-outward-skey-v1|${canonUuid(familyId)}|${canonUuid(scheduleId)}"

    fun emergencyKeyAad(grantId: String, epoch: Int): String = "dm-outward-ekey-v1|${canonUuid(grantId)}|$epoch"

    private fun canonUuid(id: String): String = UUID.fromString(id).toString()

    fun wrapUnderFamilyKey(dk: ByteArray, slot: Int, secret: ByteArray, aad: String, nonce: ByteArray? = null): ByteArray {
        require(slot == SLOT_STANDARD || slot == SLOT_PRIVATE) { "bad slot" }
        val aadBytes = aad.toByteArray(Charsets.US_ASCII)
        val subkey = TnoCrypto.hkdfSha256(dk, null, TnoCrypto.concat("dm-outward-wrap-v1|".toByteArray(Charsets.US_ASCII), aadBytes), KEY_LEN)
        val iv = nonce ?: random(NONCE_LEN)
        return try {
            TnoCrypto.concat(byteArrayOf(slot.toByte()), iv, TnoCrypto.aesGcmEncrypt(subkey, iv, secret, aadBytes))
        } finally {
            TnoCrypto.zeroize(subkey)
        }
    }

    /** Returns `slot to secret`. */
    fun unwrapUnderFamilyKey(dk: ByteArray, value: ByteArray, aad: String): Pair<Int, ByteArray> {
        if (value.size < 1 + NONCE_LEN + TAG_LEN || (value[0].toInt() != SLOT_STANDARD && value[0].toInt() != SLOT_PRIVATE)) {
            throw EnvelopeException("bad wrapped value")
        }
        val aadBytes = aad.toByteArray(Charsets.US_ASCII)
        val subkey = TnoCrypto.hkdfSha256(dk, null, TnoCrypto.concat("dm-outward-wrap-v1|".toByteArray(Charsets.US_ASCII), aadBytes), KEY_LEN)
        return try {
            value[0].toInt() to TnoCrypto.aesGcmDecrypt(subkey, value.copyOfRange(1, 1 + NONCE_LEN), value.copyOfRange(1 + NONCE_LEN, value.size), aadBytes)
        } finally {
            TnoCrypto.zeroize(subkey)
        }
    }

    // --- emergency keys -----------------------------------------------------------------

    fun emergencyKeyInfo(familyId: String, grantId: String, epoch: Int): String =
        "dm-bg-2of2|dm-bg-2of2-v4|${canonUuid(familyId)}|${canonUuid(grantId)}|$epoch"

    fun emergencyKey(shareA: ByteArray, shareB: ByteArray, familyId: String, grantId: String, epoch: Int): ByteArray {
        require(shareA.size == KEY_LEN && shareB.size == KEY_LEN) { "shares are 32 bytes" }
        val ikm = TnoCrypto.concat(shareA, shareB)
        return try {
            TnoCrypto.hkdfSha256(ikm, null, emergencyKeyInfo(familyId, grantId, epoch).toByteArray(Charsets.US_ASCII), KEY_LEN)
        } finally {
            TnoCrypto.zeroize(ikm)
        }
    }

    fun shareAAad(grantId: String, epoch: Int): String = "dm-bg-share-a-v4|${canonUuid(grantId)}|$epoch"
    fun shareBAad(grantId: String, epoch: Int): String = "dm-bg-share-b-v5|${canonUuid(grantId)}|$epoch"
    fun shareBReleaseAad(grantId: String, requestId: String, epoch: Int): String =
        "dm-bg-share-b-release-v1|${canonUuid(grantId)}|${canonUuid(requestId)}|$epoch"

    /** `"DMBG\x05\x00" || grant_id(16) || owner_id(16) || contact_hash(32) || delay(>I) || epoch(>I) || share_b(32)`. */
    fun shareBFrameV5(grantId: String, ownerId: String, contactHash: ByteArray, delaySeconds: Int, epoch: Int, shareB: ByteArray): ByteArray {
        require(contactHash.size == 32 && shareB.size == 32) { "contact hash and share are 32 bytes" }
        return TnoCrypto.concat(
            "DMBG".toByteArray(Charsets.US_ASCII), byteArrayOf(0x05, 0x00),
            uuidBytes(grantId), uuidBytes(ownerId), contactHash,
            ByteBuffer.allocate(4).putInt(delaySeconds).array(),
            ByteBuffer.allocate(4).putInt(epoch).array(),
            shareB,
        )
    }

    /**
     * Contact side of a release: unwrap Share A and the re-wrapped Share B with this
     * family's Pub_Vault keypair, derive `K_emergency`. The caller zeroizes the result once the
     * URL is built and handed to the browser.
     */
    fun contactEmergencyKey(
        vaultKeypair: TnoCrypto.XWingKeyPair,
        ownerFamilyId: String,
        grantId: String,
        requestId: String,
        epoch: Int,
        wrappedShareA: ByteArray,
        wrappedShareBRelease: ByteArray,
    ): ByteArray {
        val a = TnoCrypto.unwrapKeyFromXwing(vaultKeypair, wrappedShareA, shareAAad(grantId, epoch).toByteArray(Charsets.US_ASCII))
        val b = TnoCrypto.unwrapKeyFromXwing(vaultKeypair, wrappedShareBRelease, shareBReleaseAad(grantId, requestId, epoch).toByteArray(Charsets.US_ASCII))
        return try {
            emergencyKey(a, b, ownerFamilyId, grantId, epoch)
        } finally {
            TnoCrypto.zeroize(a); TnoCrypto.zeroize(b)
        }
    }

    // --- approved emergency settings ---------------------------------------------

    /**
     * A family's safety code: SHA-256 over `dm-vault-safety-v1|{family_id lowercase}|` then the raw
     * `pub_vault`; the first 30 bytes read as six 5-byte big-endian integers, each mod 100000,
     * zero-padded to five digits and joined by single spaces (35 characters). TWIN: web
     * `outwardSeal.ts` safetyCode ↔ iOS `OutwardSeal.safetyCode`.
     */
    fun safetyCode(familyId: String, pubVault: ByteArray): String {
        val digest = TnoCrypto.sha256(
            TnoCrypto.concat("dm-vault-safety-v1|${familyId.lowercase()}|".toByteArray(Charsets.US_ASCII), pubVault),
        )
        return (0 until 6).joinToString(" ") { i ->
            var n = 0L
            for (j in 0 until 5) n = (n shl 8) or (digest[i * 5 + j].toLong() and 0xff)
            "%05d".format(n % 100000)
        }
    }

    /** Hex SHA-256 of a contact's `pub_vault`, as an approval records it. */
    fun contactKeySha256(pubVault: ByteArray): String = TnoCrypto.bytesToHex(TnoCrypto.sha256(pubVault))

    fun emergencyApprovalAad(familyId: String, grantId: String): String =
        "dm-outward-eapproval-v1|${canonUuid(familyId)}|${canonUuid(grantId)}"

    /** The grant settings a person approved on a device, sealed so the server cannot forge them. */
    data class EmergencyApproval(
        /** 1…2^31−1; a human save writes one more than any it has seen for the grant. */
        val seq: Int,
        val grantId: String,
        val connectionId: String,
        val contactFamilyId: String,
        val contactKeySha256: String,
        val memberId: String,
        val delayHours: Int,
        val includePrivate: Boolean,
    ) {
        /** Compact JSON, keys in a fixed order. */
        fun toJson(): ByteArray = (
            "{\"v\":1,\"seq\":$seq,\"grant_id\":${jsonString(grantId)},\"connection_id\":${jsonString(connectionId)}," +
                "\"contact_family_id\":${jsonString(contactFamilyId)},\"contact_key_sha256\":${jsonString(contactKeySha256)}," +
                "\"member_id\":${jsonString(memberId)},\"delay_hours\":$delayHours,\"include_private\":$includePrivate}"
            ).toByteArray(Charsets.UTF_8)

        companion object {
            const val MAX_APPROVAL_SEQ = Int.MAX_VALUE.toLong()

            /** Null for anything but a v1 approval with every field of the right type. */
            fun parse(bytes: ByteArray): EmergencyApproval? = runCatching {
                val o = com.google.gson.JsonParser.parseString(String(bytes, Charsets.UTF_8)).asJsonObject
                fun str(k: String): String = o.get(k).asJsonPrimitive.takeIf { it.isString }!!.asString
                val v = o.get("v").asJsonPrimitive
                if (!v.isNumber || v.asInt != 1) return null
                val delay = o.get("delay_hours").asJsonPrimitive.takeIf { it.isNumber }!!
                val priv = o.get("include_private").asJsonPrimitive.takeIf { it.isBoolean }!!
                val seq = o.get("seq").asJsonPrimitive.takeIf { it.isNumber }!!
                if (seq.asDouble != seq.asLong.toDouble() || seq.asLong !in 1L..MAX_APPROVAL_SEQ) return null
                EmergencyApproval(
                    seq.asInt,
                    str("grant_id"), str("connection_id"), str("contact_family_id"), str("contact_key_sha256"),
                    str("member_id"), delay.asInt.also { if (it.toDouble() != delay.asDouble) return null }, priv.asBoolean,
                )
            }.getOrNull()
        }
    }

    /** Seal [approval] under the family key that wraps the grant's `K_emergency` ([slot] names it). */
    fun sealEmergencyApproval(dk: ByteArray, slot: Int, familyId: String, approval: EmergencyApproval, nonce: ByteArray? = null): ByteArray {
        val plaintext = approval.toJson()
        return try {
            wrapUnderFamilyKey(dk, slot, plaintext, emergencyApprovalAad(familyId, approval.grantId), nonce)
        } finally {
            TnoCrypto.zeroize(plaintext)
        }
    }

    /** Open a stored approval for [grantId]; null when it does not open or is not a v1 approval.
     *  [keyFor] answers the family key for the value's slot byte (null when not held here). */
    fun openEmergencyApproval(value: ByteArray, familyId: String, grantId: String, keyFor: (slot: Int) -> ByteArray?): EmergencyApproval? {
        val slot = value.firstOrNull()?.toInt() ?: return null
        val dk = runCatching { keyFor(slot) }.getOrNull() ?: return null
        val plaintext = runCatching { unwrapUnderFamilyKey(dk, value, emergencyApprovalAad(familyId, grantId)).second }.getOrNull() ?: return null
        return try {
            EmergencyApproval.parse(plaintext)
        } finally {
            TnoCrypto.zeroize(plaintext)
        }
    }

    /** A grant's current settings as the server states them. */
    data class GrantSettings(
        val grantId: String,
        val connectionId: String,
        val memberId: String,
        val delayHours: Int,
        val includePrivate: Boolean,
    )

    /**
     * Whether emergency keys may be made (TWIN web/iOS `checkEmergencyApproval`):
     * the contact key answer's [contactFamilyId] is the connection's other family as this device
     * knows it ([knownContactFamilyId]) and never [familyId]; the [approval] (sealed by a person on
     * a device, or built from what a person just submitted) names this grant, its connection,
     * person, delay and private setting exactly as [grant] states them now, and the fetched
     * contact family and key; and its `seq` is not lower than [minSeq] (the highest this device
     * has sealed or accepted for the grant). Anything missing or different is false:
     * make no keys.
     */
    fun checkEmergencyApproval(
        familyId: String,
        knownContactFamilyId: String?,
        contactFamilyId: String,
        contactPubVault: ByteArray,
        grant: GrantSettings,
        approval: EmergencyApproval?,
        minSeq: Int = 0,
    ): Boolean {
        fun same(a: String, b: String) = a.equals(b, ignoreCase = true)
        if (approval == null || knownContactFamilyId == null) return false
        if (approval.seq < 1 || approval.seq < minSeq) return false
        if (same(contactFamilyId, familyId) || !same(contactFamilyId, knownContactFamilyId)) return false
        return same(approval.grantId, grant.grantId) &&
            same(approval.connectionId, grant.connectionId) &&
            same(approval.memberId, grant.memberId) &&
            approval.delayHours == grant.delayHours &&
            approval.includePrivate == grant.includePrivate &&
            same(approval.contactFamilyId, contactFamilyId) &&
            same(approval.contactKeySha256, contactKeySha256(contactPubVault))
    }

    // --- the recipient URL --------------------------------------------------------------

    /** The SPA landings a capability opens on — the server's `CAPABILITY_LANDINGS`
     *  (`app/services/email.py`): a report or emergency copy on `/report`, a document on `/share`. */
    const val LANDING_REPORT = "/report"
    const val LANDING_DOCUMENT = "/share"

    /** `{origin}{landing}#token={token}&k={b64u(k)}` — the key is only ever in the fragment, which
     *  never reaches a server. Twin of web `sealedLinkUrl`. */
    fun recipientUrl(webOrigin: String, landing: String, token: String, kLink: ByteArray): String {
        require(kLink.size == KEY_LEN) { "link key is 32 bytes" }
        val base = webOrigin.trimEnd('/')
        return "$base$landing${linkFragment(token, kLink)}"
    }

    /** `#token={token}&k={b64u(k_link)}`, the key only ever in the fragment. The token is
     *  escaped by the one capability-link twin (`ui/Invites.kt` `capabilityFragment`, pinned by
     *  `capability_links_v1.json`), byte-identical with the server's `capability_link`. */
    fun linkFragment(token: String, kLink: ByteArray): String {
        require(kLink.size == KEY_LEN) { "link key is 32 bytes" }
        return "#${com.dossiermd.ui.capabilityFragment(token)}&k=${TnoCrypto.b64uEncode(kLink)}"
    }
}
