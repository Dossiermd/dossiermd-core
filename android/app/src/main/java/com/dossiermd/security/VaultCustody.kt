package com.dossiermd.security

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import com.dossiermd.data.AppGson
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.OpaqueRegisterFinishIn
import com.dossiermd.data.OpaqueRegisterStartOut
import com.dossiermd.data.StrictTnoIn
import com.dossiermd.data.VaultKeysOut
import com.google.gson.JsonParser
import java.io.InputStreamReader
import java.net.URI
import java.security.KeyStore
import java.security.SecureRandom
import java.util.Locale
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * TNO v3 Mobile Vault Custody (Android Keystore + Two-Mode AppLock + X-Vault-Grant).
 *
 * Twins:
 * - Web: `web/src/lib/vaultCustody.ts`
 * - iOS: `ios/DossierMD/Security/VaultCustody.swift`
 *
 * Custody modes:
 * - Mode A (Biometric App Lock OFF, default): wraps active [TnoCrypto.VaultKeyBundle]s under
 *   hardware-backed Keystore key `mm_tno_vault_hw_v1` (`userAuthenticationRequired = false`)
 *   so headless `CgmSyncWorker` / `ReminderWorker` / widgets continue operating after reboot.
 * - Mode B (Biometric App Lock ON): deletes `mm_tno_vault_hw_v1`, seals bundles exclusively
 *   through [com.dossiermd.data.AppLock], and [lockInMemory] zeroizes all RAM keys on lock.
 */
/**
 * Why the "Verify server security keys" prompt is showing (ADR-0061, decision D):
 * [RECOVERY_KEY_ADDED] when a recovery key appeared for a host this device had already confirmed
 * without one. Copy: `ui/OutwardSharing.kt` `ServerKeyPromptCopy`.
 */
enum class ServerKeyPromptReason { FIRST_USE, RECOVERY_KEY_ADDED }

object VaultCustody {
    private const val HW_KEY_ALIAS = "mm_tno_vault_hw_v1"
    private const val KEYSTORE = "AndroidKeyStore"
    private const val PREFS_NAME = "dm_tno_vault_custody_v1"
    private const val PIN_PREFS_NAME = "dm_tno_server_pins_v1"
    /** Per login, the highest key epoch adopted for each family: ids and numbers only, kept
     *  across sign-out ([clearAll] leaves it). TWIN: web `KEY_EPOCH_FLOOR_PREFIX`, iOS
     *  `keyEpochFloorKey`. */
    private const val FLOOR_PREFS_NAME = "dm_tno_key_epoch_floor_v1"
    private const val PREF_HW_BLOB = "hw_sealed_bundles"
    private const val PREF_PINNED_ISSUER = "pinned_issuer_pk"
    private const val PREF_ZERO_KNOWLEDGE = "zero_knowledge_account"
    private const val PREF_ORIGIN_PIN_PREFIX = "origin_pin:"
    private const val MAX_CLOCK_SKEW_SEC = 900L
    private const val MAX_EPOCH_ROLLBACK_SEC = 3_600L
    /** How long the second-factor step may hold the unlock key in memory: 5 minutes, as web
     *  (`PENDING_TWOFA_MUK_TTL_MS`, web/src/lib/vaultCustody.ts). */
    internal const val PENDING_TWOFA_TTL_MS = 5 * 60_000L
    private const val TRANSFORMATION =
        "${KeyProperties.KEY_ALGORITHM_AES}/${KeyProperties.BLOCK_MODE_GCM}/${KeyProperties.ENCRYPTION_PADDING_NONE}"

    const val PIN_MISMATCH_MESSAGE =
        "For your safety, DossierMD stopped: it couldn't confirm that this is the right server, so it won't send your keys. " +
            "Don't try to work around this. Contact the people who run your DossierMD service."

    /** Shown when this server's keys could not be checked at all (unreachable, unreadable or
     *  invalid epoch). A failed check is a refusal, never a pass.
     *  TWIN: web lib/vaultCustody.ts `SERVER_KEYS_UNVERIFIED_MESSAGE` (identical string). */
    const val PIN_UNVERIFIED_MESSAGE = "Couldn't check that this is the right DossierMD server. Try again."

    /** Shown when a private journal note cannot be sealed because the journal key is not held.
     *  The note is never sent in plain instead. One sentence for the typed and the dictated note. */
    const val JOURNAL_KEY_LOCKED =
        "Private diary encryption key is locked — sign in again to save private notes."

    class ServerKeyPinMismatchException : SecurityException(PIN_MISMATCH_MESSAGE)

    /** Raised when keys would be stored, cached or sealed for a server whose issuer key was neither
     *  matched against a shipped pin nor confirmed by the user on first use (fail closed). */
    open class ServerKeyUnverifiedException(message: String = PIN_UNVERIFIED_MESSAGE) : SecurityException(message)

    /**
     * [issuerEd25519B64u] / [recoveryXwingSha256Hex] are the primary pins. The backups are further
     * accepted values (`issuer_ed25519_backup_b64u` / `recovery_xwing_sha256_backup_hex` in
     * `shared/tno-pins.json`), so a server key can rotate without locking out installed apps.
     * TWIN: web lib/vaultCustody.ts `HostedServerPin` ↔ iOS VaultCustody.swift `HostedPinEntry`.
     */
    data class ServerKeyPin(
        val issuerEd25519B64u: String,
        val recoveryXwingSha256Hex: String?,
        val issuerEd25519BackupB64u: List<String> = emptyList(),
        val recoveryXwingSha256BackupHex: List<String> = emptyList(),
    )

    sealed class ServerPinCheckResult {
        data class Verified(val pin: ServerKeyPin) : ServerPinCheckResult()
        data class ConfirmationRequired(
            val origin: String,
            val fingerprint: String,
            val issuerPkB64u: String,
            val pubRecoveryB64u: String?,
            /** Decision D (ADR-0061): a re-prompt because a recovery key appeared. */
            val reason: ServerKeyPromptReason = ServerKeyPromptReason.FIRST_USE,
        ) : ServerPinCheckResult()
        data class Mismatch(val message: String = PIN_MISMATCH_MESSAGE) : ServerPinCheckResult()
    }

    private val FAMILY_PATH_RE =
        Regex("^/(?:families|units)/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?:/|$|\\?)")

    private val HTTP_MONTHS = mapOf(
        "jan" to 1, "feb" to 2, "mar" to 3, "apr" to 4, "may" to 5, "jun" to 6,
        "jul" to 7, "aug" to 8, "sep" to 9, "oct" to 10, "nov" to 11, "dec" to 12,
    )

    /** Serializes all Keystore & SharedPreferences I/O. Lock order: `ioLock` -> `lock` (never `lock` -> `ioLock`). */
    private val ioLock = Any()
    private val lock = Any()
    private val bundles = LinkedHashMap<String, TnoCrypto.VaultKeyBundle>()
    /** Client-only `0x04` journal keys (`VK_Journal`), keyed by lowercase `userId`. NEVER enters `X-Vault-Grant`. */
    private val journalKeys = LinkedHashMap<String, ByteArray>()
    private var pendingTwofaMuk: ByteArray? = null
    private var pendingTwofaChallenge: String? = null
    private var pendingTwofaExpiresMs: Long = 0L
    private var currentEpoch: TnoCrypto.SignedGrantEpochWire? = null
    private var pinnedIssuerPublicKey: ByteArray? = null
    private val originPins = LinkedHashMap<String, ServerKeyPin>()
    private var activeOrigin: String? = null
    @Volatile
    private var bundledPinsCache: Map<String, ServerKeyPin?>? = null
    @Volatile
    private var bundledPinsOverrideForTest: Map<String, ServerKeyPin?>? = null
    private var clockSkewSec: Long = 0L
    @Volatile
    private var zeroKnowledgeAccount = false
    private val gson = AppGson
    private val rng = SecureRandom()

    private val RECOVERY_WORDS = arrayOf(
        "anchor", "autumn", "beacon", "birch", "breeze", "canyon", "cedar", "cipher",
        "cobalt", "coral", "crystal", "dawn", "delta", "ember", "falcon", "fjord",
        "forest", "glacier", "granite", "harbor", "horizon", "ivory", "jasper", "lantern",
        "linen", "maple", "meadow", "meridian", "mist", "nebula", "obsidian", "onyx",
        "opal", "orbit", "osprey", "pebble", "phoenix", "pine", "quartz", "raven",
        "ridge", "river", "saffron", "sage", "sequoia", "shadow", "silver", "solstice",
        "sparrow", "spruce", "summit", "timber", "topaz", "tundra", "velvet", "vermilion",
        "vertex", "violet", "voyage", "willow", "winter", "zephyr", "zenith", "zircon",
    )

    /** Strip leading `/api` reverse-proxy prefix (preserving `/api/v1/...`) so grant AAD matches FastAPI `req.url.path`. */
    fun canonicalApiPath(rawPath: String): String {
        val rawClean = rawPath.substringBefore('?')
        val clean = if (rawClean.startsWith("/")) rawClean else "/$rawClean"
        return when {
            clean == "/api" -> "/"
            clean.startsWith("/api/") && !clean.startsWith("/api/v1/") -> clean.removePrefix("/api")
            else -> clean
        }
    }

    fun familyIdFromPath(rawPath: String): String? {
        val canon = canonicalApiPath(rawPath)
        return FAMILY_PATH_RE.find(canon)?.groupValues?.getOrNull(1)?.lowercase(Locale.ROOT)
    }

    internal fun wipeBundle(b: TnoCrypto.VaultKeyBundle) {
        TnoCrypto.zeroize(b.dkStandard)
        TnoCrypto.zeroize(b.dkPrivate)
        TnoCrypto.zeroize(b.privVaultSeed)
        TnoCrypto.zeroize(b.privVaultPrivateSeed)
    }

    private fun cloneBundle(b: TnoCrypto.VaultKeyBundle) = TnoCrypto.VaultKeyBundle(
        familyId = b.familyId,
        keyEpoch = b.keyEpoch,
        dkStandard = b.dkStandard.copyOf(),
        dkPrivate = b.dkPrivate?.copyOf(),
        privVaultSeed = b.privVaultSeed?.copyOf(),
        privVaultPrivateSeed = b.privVaultPrivateSeed?.copyOf(),
    )

    fun parseEpochMap(map: Map<String, Any?>?): TnoCrypto.SignedGrantEpochWire? {
        if (map == null) return null
        val kid = map["kid"] as? String ?: return null
        val issued = (map["issued_at"] as? Number)?.toLong() ?: return null
        val expires = (map["expires_at"] as? Number)?.toLong() ?: return null
        val pk = map["public_key"] as? String ?: return null
        val issuer = map["issuer_public_key"] as? String ?: return null
        val sig = map["signature"] as? String ?: return null
        return TnoCrypto.SignedGrantEpochWire(
            kid = kid,
            issuedAt = issued,
            expiresAt = expires,
            publicKeyB64u = pk,
            issuerPublicKeyB64u = issuer,
            signatureB64u = sig,
        )
    }

    fun parseEpochJson(rawJson: String?): TnoCrypto.SignedGrantEpochWire? {
        if (rawJson.isNullOrBlank()) return null
        return runCatching {
            val obj = JsonParser.parseString(rawJson).takeIf { it.isJsonObject }?.asJsonObject ?: return null
            TnoCrypto.SignedGrantEpochWire(
                kid = obj.get("kid")?.asString ?: return null,
                issuedAt = obj.get("issued_at")?.asLong ?: return null,
                expiresAt = obj.get("expires_at")?.asLong ?: return null,
                publicKeyB64u = obj.get("public_key")?.asString ?: return null,
                issuerPublicKeyB64u = obj.get("issuer_public_key")?.asString ?: return null,
                signatureB64u = obj.get("signature")?.asString ?: return null,
            )
        }.getOrNull()
    }

    /** Pure-integer RFC-1123 IMF-fixdate parser (`"Sun, 06 Nov 1994 08:49:37 GMT"` -> Unix epoch seconds). */
    internal fun parseHttpDateSec(dateHeader: String?): Long? {
        if (dateHeader.isNullOrBlank()) return null
        val parts = dateHeader.trim().split(Regex("\\s+"))
        if (parts.size != 6) return null
        val tz = parts[5]
        if (!tz.equals("GMT", ignoreCase = true) && !tz.equals("UTC", ignoreCase = true)) return null
        val day = parts[1].toIntOrNull() ?: return null
        val month = HTTP_MONTHS[parts[2].lowercase(Locale.ROOT)] ?: return null
        val year = parts[3].toIntOrNull() ?: return null
        if (year < 1970 || year > 9999) return null
        val isLeap = (year % 4 == 0 && year % 100 != 0) || (year % 400 == 0)
        val maxDay = when (month) {
            2 -> if (isLeap) 29 else 28
            4, 6, 9, 11 -> 30
            else -> 31
        }
        if (day < 1 || day > maxDay) return null
        val hms = parts[4].split(':')
        if (hms.size != 3) return null
        val hour = hms[0].toIntOrNull() ?: return null
        val minute = hms[1].toIntOrNull() ?: return null
        val second = hms[2].toIntOrNull() ?: return null
        if (hour !in 0..23 || minute !in 0..59 || second !in 0..60) return null
        // Howard Hinnant days-from-civil (1970-01-01 -> 0).
        val yAdj = if (month <= 2) year - 1L else year.toLong()
        val era = if (yAdj >= 0L) yAdj / 400L else (yAdj - 399L) / 400L
        val yoe = yAdj - era * 400L
        val doy = (153L * (month + (if (month > 2) -3 else 9)) + 2L) / 5L + day - 1L
        val doe = yoe * 365L + yoe / 4L - yoe / 100L + doy
        val days = era * 146097L + doe - 719468L
        return days * 86_400L + hour * 3_600L + minute * 60L + second
    }

    /** Normalize a URL to its `scheme://host[:port]` origin (omitting default ports). */
    fun originOf(rawUrl: String): String {
        val uri = runCatching { URI(rawUrl.trim()) }.getOrNull() ?: return rawUrl.trim().lowercase(Locale.ROOT)
        val scheme = (uri.scheme ?: "https").lowercase(Locale.ROOT)
        val host = (uri.host ?: return rawUrl.trim().lowercase(Locale.ROOT)).lowercase(Locale.ROOT)
        val port = uri.port
        val defaultPort = (scheme == "https" && port == 443) || (scheme == "http" && port == 80) || port < 0
        return if (defaultPort) "$scheme://$host" else "$scheme://$host:$port"
    }

    /** Extract lowercase host from a URL. */
    fun hostOf(rawUrl: String): String {
        val uri = runCatching { URI(rawUrl.trim()) }.getOrNull()
        return (uri?.host ?: rawUrl.trim()).lowercase(Locale.ROOT)
    }

    /**
     * Parse `shared/tno-pins.json`. A host is pinned when it names ANY issuer key (primary or
     * backup); a host that names none maps to null and keeps the first-use confirmation flow.
     */
    internal fun parseBundledPins(json: String): Map<String, ServerKeyPin?> {
        val root = JsonParser.parseString(json).asJsonObject
        val hosts = root.getAsJsonObject("hosts") ?: return emptyMap()
        val map = LinkedHashMap<String, ServerKeyPin?>()
        for ((hostKey, elem) in hosts.entrySet()) {
            if (!elem.isJsonObject) continue
            val obj = elem.asJsonObject
            val issuers = pinTexts(obj.get("issuer_ed25519_b64u")) + pinTexts(obj.get("issuer_ed25519_backup_b64u"))
            val recoveryHashes = (
                pinTexts(obj.get("recovery_xwing_sha256_hex")) + pinTexts(obj.get("recovery_xwing_sha256_backup_hex"))
                ).map { it.lowercase(Locale.ROOT) }
            map[hostKey.lowercase(Locale.ROOT)] = if (issuers.isNotEmpty()) {
                ServerKeyPin(
                    issuerEd25519B64u = issuers.first(),
                    recoveryXwingSha256Hex = recoveryHashes.firstOrNull(),
                    issuerEd25519BackupB64u = issuers.drop(1),
                    recoveryXwingSha256BackupHex = recoveryHashes.drop(1),
                )
            } else {
                null
            }
        }
        return map
    }

    /** The non-blank strings of one pin field: a single string, or an array of them. */
    private fun pinTexts(elem: com.google.gson.JsonElement?): List<String> {
        if (elem == null || elem.isJsonNull) return emptyList()
        val items = if (elem.isJsonArray) elem.asJsonArray.toList() else listOf(elem)
        return items.mapNotNull { item ->
            if (item.isJsonPrimitive) item.asString.trim().takeIf { it.isNotEmpty() } else null
        }
    }

    /** Every issuer key [pin] accepts: the primary, then the backups. */
    private fun acceptedIssuerKeys(pin: ServerKeyPin): List<ByteArray> =
        (listOf(pin.issuerEd25519B64u) + pin.issuerEd25519BackupB64u).mapNotNull { b64 ->
            runCatching { TnoCrypto.b64uDecode(b64) }.getOrNull()?.takeIf { it.size == 32 }
        }

    /** The key [pin] accepts that equals [issuer], or null when it accepts none. */
    private fun matchAcceptedIssuer(pin: ServerKeyPin, issuer: ByteArray): ByteArray? =
        acceptedIssuerKeys(pin).firstOrNull { TnoCrypto.constantTimeEqual(it, issuer) }

    /** Every recovery-key hash [pin] accepts (lowercase hex): the primary, then the backups. */
    private fun acceptedRecoveryHashes(pin: ServerKeyPin): List<String> =
        (listOfNotNull(pin.recoveryXwingSha256Hex) + pin.recoveryXwingSha256BackupHex)
            .map { it.trim().lowercase(Locale.ROOT) }
            .filter { it.isNotEmpty() }

    private fun loadBundledPins(context: Context?): Map<String, ServerKeyPin?> {
        bundledPinsOverrideForTest?.let { return it }
        bundledPinsCache?.let { return it }
        val parsed = runCatching {
            val stream = runCatching { context?.assets?.open("tno-pins.json") }.getOrNull()
                ?: VaultCustody::class.java.classLoader?.getResourceAsStream("tno-pins.json")
                ?: return@runCatching emptyMap()
            stream.use { s -> parseBundledPins(InputStreamReader(s, Charsets.UTF_8).readText()) }
        }.getOrDefault(emptyMap())
        bundledPinsCache = parsed
        return parsed
    }

    private fun loadPersistedOriginPin(origin: String, context: Context?): ServerKeyPin? {
        synchronized(lock) { originPins[origin]?.let { return it } }
        if (context == null) return null
        val loaded = synchronized(ioLock) {
            runCatching {
                val raw = context.getSharedPreferences(PIN_PREFS_NAME, Context.MODE_PRIVATE)
                    .getString("$PREF_ORIGIN_PIN_PREFIX$origin", null) ?: return@runCatching null
                val obj = JsonParser.parseString(raw).asJsonObject
                val issuer = obj.get("issuer_ed25519_b64u")?.takeIf { !it.isJsonNull }?.asString ?: return@runCatching null
                val recHash = obj.get("recovery_xwing_sha256_hex")?.takeIf { !it.isJsonNull }?.asString
                ServerKeyPin(issuerEd25519B64u = issuer, recoveryXwingSha256Hex = recHash?.lowercase(Locale.ROOT))
            }.getOrNull()
        } ?: return null
        synchronized(lock) {
            originPins.putIfAbsent(origin, loaded)
        }
        return loaded
    }

    private fun persistOriginPin(origin: String, pin: ServerKeyPin, context: Context?) {
        if (context == null) return
        val json = gson.toJson(
            mapOf(
                "issuer_ed25519_b64u" to pin.issuerEd25519B64u,
                "recovery_xwing_sha256_hex" to pin.recoveryXwingSha256Hex,
            ),
        )
        synchronized(ioLock) {
            runCatching {
                context.getSharedPreferences(PIN_PREFS_NAME, Context.MODE_PRIVATE)
                    .edit().putString("$PREF_ORIGIN_PIN_PREFIX$origin", json).apply()
            }
        }
    }

    /** Resolve the effective pin for [originUrl]: populated bundled hosted pin first, else persisted TOFU pin. */
    fun resolveServerKeyPin(originUrl: String, context: Context? = null): ServerKeyPin? {
        val host = hostOf(originUrl)
        val bundled = loadBundledPins(context)[host]
        if (bundled != null) return bundled
        return loadPersistedOriginPin(originOf(originUrl), context)
    }

    /**
     * Server-key pin verification before sending any key bundle or escrow:
     * - Populated hosted pin: hard-verifies `issuer_public_key` (primary or any backup) and, when
     *   the server offers one and the pin names any, `sha256(pub_recovery)` (primary or any backup).
     * - Unpopulated / custom host: verifies persisted TOFU pin if present, otherwise returns
     *   [ServerPinCheckResult.ConfirmationRequired] with the human-verifiable fingerprint.
     * A mismatch is final: there is no "accept anyway". Throws when the epoch itself is invalid;
     * callers treat every throw as a refusal.
     */
    fun checkServerKeyPin(
        originUrl: String,
        epoch: TnoCrypto.SignedGrantEpochWire,
        pubRecoveryB64u: String?,
        context: Context? = null,
        nowSec: Long = System.currentTimeMillis() / 1000L,
    ): ServerPinCheckResult {
        TnoCrypto.verifyGrantEpoch(epoch, nowSec = nowSec)
        val issuerBytes = TnoCrypto.b64uDecode(epoch.issuerPublicKeyB64u)
        require(issuerBytes.size == 32) { "invalid issuer_public_key length" }
        val pubRecBytes = pubRecoveryB64u?.takeIf { it.isNotBlank() }?.let { TnoCrypto.b64uDecode(it) }
        if (pubRecBytes != null) {
            require(pubRecBytes.size == TnoCrypto.XWING_PK_LEN) { "invalid pub_recovery length" }
        }
        val recHashHex = pubRecBytes?.let { TnoCrypto.bytesToHex(TnoCrypto.sha256(it)) }
        val origin = originOf(originUrl)
        val existingPin = resolveServerKeyPin(originUrl, context)
        // With no recovery key: the issuer key itself, as web and the server-fingerprint command show.
        val fp = pubRecBytes?.let { TnoCrypto.serverKeyFingerprint(issuerBytes, it) }
            ?: TnoCrypto.b64uEncode(issuerBytes)
        if (existingPin != null) {
            val matchedIssuer = matchAcceptedIssuer(existingPin, issuerBytes)
                ?: return ServerPinCheckResult.Mismatch()
            // A recovery key is compared only when the server offers one AND the pin names one
            // (web ensureServerKeysPinned ↔ iOS evaluateServerKeys). A pin that names none
            // authenticates no recovery key: [verifyRecoveryKeyAgainstPin] refuses it.
            val expectedRecHashes = acceptedRecoveryHashes(existingPin)
            if (recHashHex != null && expectedRecHashes.isNotEmpty() &&
                expectedRecHashes.none { it.equals(recHashHex, ignoreCase = true) }
            ) {
                return ServerPinCheckResult.Mismatch()
            }
            if (recHashHex != null && expectedRecHashes.isEmpty() && loadBundledPins(context)[hostOf(originUrl)] == null) {
                // A first-use pin confirmed before this server offered a recovery key: the person
                // confirms the new fingerprint (web twin). Never trusted silently.
                return ServerPinCheckResult.ConfirmationRequired(
                    origin = origin,
                    fingerprint = fp,
                    issuerPkB64u = epoch.issuerPublicKeyB64u,
                    pubRecoveryB64u = pubRecoveryB64u,
                    reason = ServerKeyPromptReason.RECOVERY_KEY_ADDED,
                )
            }
            synchronized(lock) {
                activeOrigin = origin
                pinnedIssuerPublicKey = matchedIssuer
            }
            return ServerPinCheckResult.Verified(existingPin)
        }
        return ServerPinCheckResult.ConfirmationRequired(
            origin = origin,
            fingerprint = fp,
            issuerPkB64u = epoch.issuerPublicKeyB64u,
            pubRecoveryB64u = pubRecoveryB64u,
        )
    }

    /** Persist a user-confirmed TOFU pin for a custom / unpopulated host. Survives logout.
     *  Never replaces a pin it conflicts with (iOS twin): that is a mismatch, not a confirmation. */
    fun confirmServerKeyPin(
        originUrl: String,
        issuerPkB64u: String,
        pubRecoveryB64u: String?,
        context: Context? = null,
    ): ServerKeyPin {
        val issuerBytes = TnoCrypto.b64uDecode(issuerPkB64u)
        require(issuerBytes.size == 32) { "invalid issuer_public_key length" }
        val recHashHex = pubRecoveryB64u?.takeIf { it.isNotBlank() }?.let { b64 ->
            val raw = TnoCrypto.b64uDecode(b64)
            require(raw.size == TnoCrypto.XWING_PK_LEN) { "invalid pub_recovery length" }
            TnoCrypto.bytesToHex(TnoCrypto.sha256(raw))
        }
        val origin = originOf(originUrl)
        val existing = resolveServerKeyPin(originUrl, context)
        if (existing != null) {
            if (matchAcceptedIssuer(existing, issuerBytes) == null) throw ServerKeyPinMismatchException()
            val expected = acceptedRecoveryHashes(existing)
            if (recHashHex != null && expected.isNotEmpty() && expected.none { it.equals(recHashHex, ignoreCase = true) }) {
                throw ServerKeyPinMismatchException()
            }
        }
        val pin = ServerKeyPin(
            issuerEd25519B64u = issuerPkB64u,
            recoveryXwingSha256Hex = recHashHex ?: existing?.recoveryXwingSha256Hex,
        )
        synchronized(lock) {
            originPins[origin] = pin
            activeOrigin = origin
            pinnedIssuerPublicKey = issuerBytes.copyOf()
        }
        persistOriginPin(origin, pin, context)
        persistPinnedIssuer(context, issuerBytes)
        return pin
    }

    /** Verify `pub_recovery` hash against the pinned server key before sealing any escrow blob. */
    fun verifyRecoveryKeyAgainstPin(originUrl: String, pubRecovery: ByteArray, context: Context? = null) {
        require(pubRecovery.size == TnoCrypto.XWING_PK_LEN) { "invalid Pub_Recovery length" }
        val pin = resolveServerKeyPin(originUrl, context)
            ?: throw IllegalStateException("Server security keys must be confirmed before sealing recovery escrow.")
        val actualHash = TnoCrypto.bytesToHex(TnoCrypto.sha256(pubRecovery))
        // Fail closed (iOS twin): a pin that names an issuer key but no recovery hash at all
        // authenticates no recovery key, so none is accepted for that host.
        val expectedHashes = acceptedRecoveryHashes(pin)
        if (expectedHashes.none { it.equals(actualHash, ignoreCase = true) }) {
            throw ServerKeyPinMismatchException()
        }
    }

    /**
     * True when this device holds an authenticated issuer key: one matched against a shipped pin
     * or confirmed by the user on first use (or restored from this device's own sealed custody).
     * With an [epoch], that epoch must also name an accepted issuer.
     */
    private fun issuerAuthenticated(epoch: TnoCrypto.SignedGrantEpochWire?, context: Context?): Boolean {
        ensurePinnedIssuerLoaded(context)
        val issuer = if (epoch != null) {
            runCatching { TnoCrypto.b64uDecode(epoch.issuerPublicKeyB64u) }.getOrNull() ?: return false
        } else {
            null
        }
        val originPin = synchronized(lock) { activeOrigin }?.let { resolveServerKeyPin(it, context) }
        if (originPin != null) return issuer == null || matchAcceptedIssuer(originPin, issuer) != null
        val pinned = synchronized(lock) { pinnedIssuerPublicKey?.copyOf() } ?: return false
        return issuer == null || TnoCrypto.constantTimeEqual(pinned, issuer)
    }

    private fun ensurePinnedIssuerLoaded(context: Context?) {
        if (context == null || synchronized(lock) { pinnedIssuerPublicKey != null }) return
        synchronized(ioLock) {
            val b64 = runCatching {
                context.getSharedPreferences(PIN_PREFS_NAME, Context.MODE_PRIVATE)
                    .getString(PREF_PINNED_ISSUER, null)
                    ?: context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                        .getString(PREF_PINNED_ISSUER, null)
            }.getOrNull() ?: return
            val decoded = runCatching { TnoCrypto.b64uDecode(b64) }.getOrNull()
                ?.takeIf { it.size == 32 } ?: return
            synchronized(lock) {
                if (pinnedIssuerPublicKey == null) pinnedIssuerPublicKey = decoded.copyOf()
            }
            decoded.fill(0)
        }
    }

    private fun persistPinnedIssuer(context: Context?, issuer32: ByteArray) {
        if (context == null || issuer32.size != 32) return
        synchronized(ioLock) {
            runCatching {
                context.getSharedPreferences(PIN_PREFS_NAME, Context.MODE_PRIVATE)
                    .edit().putString(PREF_PINNED_ISSUER, TnoCrypto.b64uEncode(issuer32)).apply()
            }
        }
    }

    internal fun currentClockSkewSecForTest(): Long = synchronized(lock) { clockSkewSec }
    internal fun currentEpochForTest(): TnoCrypto.SignedGrantEpochWire? = synchronized(lock) { currentEpoch }
    internal fun pinnedIssuerForTest(): ByteArray? = synchronized(lock) { pinnedIssuerPublicKey?.copyOf() }
    internal fun setBundledPinsForTest(pins: Map<String, ServerKeyPin?>?) {
        bundledPinsOverrideForTest = pins
    }
    internal fun resetPinsForTest(context: Context? = null) {
        synchronized(lock) {
            pinnedIssuerPublicKey?.let { TnoCrypto.zeroize(it) }
            pinnedIssuerPublicKey = null
            originPins.clear()
            activeOrigin = null
            currentEpoch = null
            clockSkewSec = 0L
        }
        bundledPinsOverrideForTest = null
        bundledPinsCache = null
        if (context != null) {
            synchronized(ioLock) {
                runCatching {
                    context.getSharedPreferences(PIN_PREFS_NAME, Context.MODE_PRIVATE).edit().clear().apply()
                }
            }
        }
    }

    /**
     * Cache a signed grant epoch. C3 (fail closed): only for an issuer key matched against a
     * shipped pin (primary or backup) or confirmed by the user; there is no silent first-use pin.
     * Returns whether the epoch was cached.
     */
    fun cacheEpoch(
        epoch: TnoCrypto.SignedGrantEpochWire,
        dateHeader: String? = null,
        context: Context? = null,
        originUrl: String? = null,
    ): Boolean {
        ensurePinnedIssuerLoaded(context)
        return runCatching {
            val localNow = System.currentTimeMillis() / 1000L
            val serverSec = parseHttpDateSec(dateHeader)
            val effectiveOrigin = originUrl ?: synchronized(lock) { activeOrigin }
            val originPin = effectiveOrigin?.let { resolveServerKeyPin(it, context) }
            val issuerBytes = TnoCrypto.b64uDecode(epoch.issuerPublicKeyB64u)
            if (issuerBytes.size != 32) return@runCatching false
            val (pinnedSnap, curSkew) = synchronized(lock) {
                val pinBytes = if (originPin != null) {
                    matchAcceptedIssuer(originPin, issuerBytes)
                } else {
                    pinnedIssuerPublicKey?.copyOf()
                }
                pinBytes to clockSkewSec
            }
            if (pinnedSnap == null) return@runCatching false
            try {
                val candidateSkew = if (serverSec != null) {
                    (serverSec - localNow).coerceIn(-MAX_CLOCK_SKEW_SEC, MAX_CLOCK_SKEW_SEC)
                } else {
                    curSkew
                }
                val nowSec = maxOf(0L, localNow + candidateSkew)
                TnoCrypto.verifyGrantEpoch(epoch, pinnedIssuerPublicKey = pinnedSnap, nowSec = nowSec)
                synchronized(lock) {
                    val cur = currentEpoch
                    if (cur != null && epoch.issuedAt + MAX_EPOCH_ROLLBACK_SEC < cur.issuedAt) return@runCatching false
                    if (pinnedIssuerPublicKey == null) pinnedIssuerPublicKey = issuerBytes.copyOf()
                    currentEpoch = epoch
                    if (serverSec != null) {
                        clockSkewSec = candidateSkew
                    }
                }
                true
            } finally {
                TnoCrypto.zeroize(pinnedSnap)
            }
        }.getOrDefault(false)
    }

    fun cacheEpochFromHeader(
        rawJson: String?,
        dateHeader: String? = null,
        context: Context? = null,
        originUrl: String? = null,
    ) {
        val ep = parseEpochJson(rawJson) ?: return
        cacheEpoch(ep, dateHeader, context, originUrl)
    }

    /**
     * Hold key bundles for the signed-in server. C3 (fail closed): throws
     * [ServerKeyUnverifiedException] unless its issuer key was matched against a shipped pin or
     * confirmed by the user, so no bundle is ever stored (or later sealed) for an unchecked server.
     */
    fun storeBundles(
        incoming: List<TnoCrypto.VaultKeyBundle>,
        epoch: TnoCrypto.SignedGrantEpochWire? = null,
        context: Context? = null,
        appLockEnabled: Boolean = false,
    ) {
        if (!issuerAuthenticated(epoch, context)) throw ServerKeyUnverifiedException()
        putBundles(incoming, epoch, context, appLockEnabled)
    }

    /** [storeBundles] without the gate: also restores this device's own sealed custody. */
    private fun putBundles(
        incoming: List<TnoCrypto.VaultKeyBundle>,
        epoch: TnoCrypto.SignedGrantEpochWire?,
        context: Context?,
        appLockEnabled: Boolean = false,
    ) {
        if (epoch != null) cacheEpoch(epoch, context = context)
        synchronized(lock) {
            for (b in incoming) {
                val key = b.familyId.lowercase(Locale.ROOT)
                bundles.remove(key)?.let { wipeBundle(it) }
                bundles[key] = cloneBundle(b)
            }
        }
        for (b in incoming) if (b.dkPrivate != null) com.dossiermd.ui.PrivateOmitted.keyArrived(b.familyId)
        if (context != null) {
            if (appLockEnabled) {
                deleteHardwareBackgroundWrap(context)
            } else {
                persistCurrentHardwareWrap(context)
            }
        }
        incoming.forEach { com.dossiermd.data.VaultUnlockPrompt.held(it.familyId, it.keyEpoch) }
    }

    fun hasBundle(familyId: String): Boolean = synchronized(lock) {
        bundles.containsKey(familyId.lowercase(Locale.ROOT))
    }

    fun getUnlockedTier1ForEscrow(familyId: String): Pair<ByteArray, ByteArray>? = synchronized(lock) {
        val b = bundles[familyId.lowercase(Locale.ROOT)] ?: return null
        val pv = b.privVaultSeed ?: return null
        Pair(b.dkStandard.copyOf(), pv.copyOf())
    }

    /**
     * After an email change the server marks the owner's 72-hour recovery copies out of date
     * (`recovery_escrow_stale`): the recovery service checks a hold against the address a copy
     * was sealed with. Seal each one again under the current address from the keys this device
     * holds, and [send] it (`POST /auth/strict-tno` with only `recovery_hsm_wrapped`). A family
     * this device has not unlocked, or a recovery key that is not pinned, is skipped: the
     * Security screen says the copy needs updating. Never throws (a cancellation excepted);
     * returns how many copies were sealed again.
     * TWIN: web `lib/vaultCustody.ts` `resealStaleRecoveryCopies`, iOS `VaultCustody.resealStaleRecoveryCopies`.
     */
    suspend fun resealStaleRecoveryCopies(
        vaultKeys: VaultKeysOut,
        originUrl: String?,
        email: suspend () -> String,
        pubRecovery: suspend () -> String?,
        send: suspend (StrictTnoIn) -> Unit,
        context: Context? = null,
    ): Int {
        val stale = vaultKeys.family_keys.orEmpty().filter { it.recovery_escrow_stale }
        if (stale.isEmpty()) return 0
        var resealed = 0
        try {
            val pubRecB64 = pubRecovery()?.takeIf { it.isNotBlank() } ?: return 0
            val pubRec = TnoCrypto.b64uDecode(pubRecB64)
            verifyRecoveryKeyAgainstPin(originUrl ?: return 0, pubRec, context)
            val address = email()
            for (fk in stale) {
                val (dkStd, pvSeed) = getUnlockedTier1ForEscrow(fk.family_id) ?: continue
                val sealed = try {
                    TnoCrypto.sealTier1ToRecovery(
                        pubRecovery = pubRec,
                        familyId = fk.family_id,
                        ownerUserId = vaultKeys.user_id,
                        email = address,
                        dkStandard = dkStd,
                        privVaultSeed = pvSeed,
                    )
                } finally {
                    dkStd.fill(0)
                    pvSeed.fill(0)
                }
                try {
                    send(StrictTnoIn(family_id = fk.family_id, recovery_hsm_wrapped = TnoCrypto.b64uEncode(sealed)))
                } finally {
                    sealed.fill(0)
                }
                resealed += 1
            }
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // Left out of date: the next sign-in tries again, and the Security screen says so.
        }
        return resealed
    }

    /** Copies of the family keys a device-sealed share uses (ADR-0061): DK_Standard (schedule
     *  and emergency key wraps), DK_Private (a private emergency key) and the Pub_Vault seed (a
     *  contact's release). The caller zeroizes them with [OutwardFamilyKeys.zeroize]. */
    class OutwardFamilyKeys(val dkStandard: ByteArray, val dkPrivate: ByteArray?, val vaultSeed: ByteArray?) {
        fun zeroize() {
            TnoCrypto.zeroize(dkStandard); TnoCrypto.zeroize(dkPrivate); TnoCrypto.zeroize(vaultSeed)
        }
    }

    fun outwardFamilyKeys(familyId: String): OutwardFamilyKeys? = synchronized(lock) {
        val b = bundles[familyId.lowercase(Locale.ROOT)] ?: return null
        OutwardFamilyKeys(b.dkStandard.copyOf(), b.dkPrivate?.copyOf(), b.privVaultSeed?.copyOf())
    }

    fun stashPendingTwofaMuk(muk: ByteArray, challenge: String? = null) {
        synchronized(lock) {
            pendingTwofaMuk?.let { TnoCrypto.zeroize(it) }
            pendingTwofaMuk = muk.copyOf()
            pendingTwofaChallenge = challenge
            pendingTwofaExpiresMs = System.currentTimeMillis() + PENDING_TWOFA_TTL_MS
        }
    }

    /** Whether [consumePendingTwofaMuk] would still hand over the key for [challenge]; consumes nothing. */
    fun hasPendingTwofaMuk(challenge: String? = null): Boolean = synchronized(lock) {
        val expectedChallenge = pendingTwofaChallenge
        pendingTwofaMuk != null && System.currentTimeMillis() <= pendingTwofaExpiresMs &&
            (challenge == null || expectedChallenge == null || challenge == expectedChallenge)
    }

    fun consumePendingTwofaMuk(challenge: String? = null): ByteArray? = synchronized(lock) {
        val held = pendingTwofaMuk ?: return@synchronized null
        val exp = pendingTwofaExpiresMs
        val expectedChallenge = pendingTwofaChallenge
        pendingTwofaMuk = null
        pendingTwofaChallenge = null
        pendingTwofaExpiresMs = 0L
        if (System.currentTimeMillis() > exp ||
            (challenge != null && expectedChallenge != null && challenge != expectedChallenge)
        ) {
            TnoCrypto.zeroize(held)
            null
        } else {
            held
        }
    }

    fun clearPendingTwofaMuk() {
        synchronized(lock) {
            pendingTwofaMuk?.let { TnoCrypto.zeroize(it) }
            pendingTwofaMuk = null
            pendingTwofaChallenge = null
            pendingTwofaExpiresMs = 0L
        }
    }

    fun buildSecretKeyRebind(
        familyId: String,
        strictTno: Boolean,
        oldMuk: ByteArray,
        password: String,
        email: String,
        newSecretKey: String,
        blindScalar: java.math.BigInteger,
        evaluatedElementB64: String,
        serverPublicKeyB64: String,
        credVersion: Int,
        vaultKeys: VaultKeysOut,
        rebindCeremonyId: String? = null,
        rebindKe3: String? = null,
    ): com.dossiermd.data.StrictTnoIn {
        // The server cannot see it: an empty password would silently become the account's password.
        require(password.isNotEmpty()) { "No password" }
        val wrappedUk = requireNotNull(vaultKeys.wrapped_user_keys) { "No TNO v3 user key bundle" }
        val (xwingSeed, edSeed) = TnoCrypto.unwrapUserPrivateBundle(
            oldMuk,
            TnoCrypto.b64uDecode(wrappedUk),
            vaultKeys.user_id,
        )
        val vkJournal = if (!vaultKeys.wrapped_vk_journal.isNullOrBlank()) {
            TnoCrypto.unwrapVkJournal(oldMuk, TnoCrypto.b64uDecode(vaultKeys.wrapped_vk_journal), vaultKeys.user_id)
        } else {
            TnoCrypto.deriveFallbackVkJournal(xwingSeed, vaultKeys.user_id)
        }
        var newMuk: ByteArray? = null
        try {
            val (regRecord, muk) = TnoCrypto.opaqueClientFinishRegistration(
                password = password,
                blindScalar = blindScalar,
                evaluatedElement = TnoCrypto.b64uDecode(evaluatedElementB64),
                serverPublicKey = TnoCrypto.b64uDecode(serverPublicKeyB64),
                userIdentity = email.trim().lowercase(Locale.ROOT),
                secretKey = newSecretKey.trim(),
            )
            newMuk = muk
            val rewrappedUk = TnoCrypto.wrapUserPrivateBundle(muk, xwingSeed, edSeed, vaultKeys.user_id)
            val rewrappedJk = TnoCrypto.wrapVkJournal(muk, vkJournal, vaultKeys.user_id)
            return com.dossiermd.data.StrictTnoIn(
                family_id = familyId,
                strict_tno = strictTno,
                rebind_ceremony_id = rebindCeremonyId,
                rebind_ke3 = rebindKe3,
                opaque_record = TnoCrypto.b64uEncode(regRecord),
                cred_version = credVersion,
                wrapped_user_keys = TnoCrypto.b64uEncode(rewrappedUk),
                wrapped_vk_journal = TnoCrypto.b64uEncode(rewrappedJk),
                has_secret_key = true,
            )
        } finally {
            TnoCrypto.zeroize(oldMuk)
            TnoCrypto.zeroize(newMuk)
            TnoCrypto.zeroize(xwingSeed)
            TnoCrypto.zeroize(edSeed)
            TnoCrypto.zeroize(vkJournal)
        }
    }

    /**
     * Build a request-bound `X-Vault-Grant` header for [familyId], the family the request addresses.
     *
     * Default grants carry ONLY `dk_standard` (`flags = 0x00`, or `0x08` from a phone that holds no
     * private key, so lists leave private entries out instead of asking for it). Private keys (`0x01`) and
     * blind-ingest seeds (`0x02`) are attached only on a re-send of the same request after a matching
     * `428` (`vault_private_key_required` / `vault_pending_batches`), added up when one request gets both.
     */
    fun grantHeaderForRequest(
        rawPath: String,
        method: String,
        bearerToken: String,
        originUrl: String? = null,
        context: Context? = null,
        includePrivate: Boolean = false,
        includeBlindSeeds: Boolean = false,
        familyId: String? = familyIdFromPath(rawPath),
    ): String? {
        if (bearerToken.isBlank()) return null
        val fid = familyId ?: return null
        val bundle = synchronized(lock) { bundles[fid]?.let { cloneBundle(it) } } ?: return null
        return try {
            if ((includePrivate && bundle.dkPrivate == null) || (includeBlindSeeds && bundle.privVaultSeed == null)) {
                null
            } else {
                sealForServer(
                    TnoCrypto.VaultKeyBundle(
                        familyId = bundle.familyId,
                        keyEpoch = bundle.keyEpoch,
                        dkStandard = bundle.dkStandard,
                        dkPrivate = if (includePrivate) bundle.dkPrivate else null,
                        privVaultSeed = if (includeBlindSeeds) bundle.privVaultSeed else null,
                        privVaultPrivateSeed = if (includePrivate && includeBlindSeeds) bundle.privVaultPrivateSeed else null,
                        noPrivateKey = bundle.dkPrivate == null,
                    ),
                    rawPath, method, bearerToken, originUrl, context,
                )
            }
        } finally {
            wipeBundle(bundle)
        }
    }

    /**
     * Seal [bundle] to the server's current grant key for ONE request ([method], [rawPath],
     * [bearerToken]); null when no accepted issuer signed the key held. The family's current keys
     * ([grantHeaderForRequest]) and the new ones an owner sends in a key change both go this way.
     */
    fun sealForServer(
        bundle: TnoCrypto.VaultKeyBundle,
        rawPath: String,
        method: String,
        bearerToken: String,
        originUrl: String? = null,
        context: Context? = null,
    ): String? {
        val effectiveOrigin = originUrl ?: synchronized(lock) { activeOrigin }
        val originPin = effectiveOrigin?.let { resolveServerKeyPin(it, context) }
        val (epoch, skew, pinned) = synchronized(lock) {
            val ep = currentEpoch ?: return null
            // The accepted key (primary or backup) that signed the cached epoch; none, no grant.
            val pinBytes = if (originPin != null) {
                runCatching { TnoCrypto.b64uDecode(ep.issuerPublicKeyB64u) }.getOrNull()
                    ?.let { matchAcceptedIssuer(originPin, it) }
            } else {
                pinnedIssuerPublicKey?.copyOf()
            }
            Triple(ep, clockSkewSec, pinBytes)
        }
        if (pinned == null) return null
        return try {
            val ts = maxOf(0L, (System.currentTimeMillis() / 1000L) + skew)
            TnoCrypto.sealVaultGrant(
                epoch = epoch,
                bundle = bundle,
                bearerToken = bearerToken,
                method = method,
                path = canonicalApiPath(rawPath),
                timestamp = ts,
                pinnedIssuerPublicKey = pinned,
            )
        } catch (_: Exception) {
            null
        } finally {
            TnoCrypto.zeroize(pinned)
        }
    }

    fun prepareRequestHeaders(
        rawPath: String,
        method: String,
        bearerToken: String,
        originUrl: String? = null,
        context: Context? = null,
        includePrivate: Boolean = false,
        includeBlindSeeds: Boolean = false,
    ): Map<String, String> {
        val grant = grantHeaderForRequest(
            rawPath = rawPath,
            method = method,
            bearerToken = bearerToken,
            originUrl = originUrl,
            context = context,
            includePrivate = includePrivate,
            includeBlindSeeds = includeBlindSeeds,
        ) ?: return emptyMap()
        return mapOf("X-Vault-Grant" to grant)
    }

    fun storeJournalKey(
        userId: String,
        vkJournal: ByteArray,
        context: Context? = null,
        appLockEnabled: Boolean = false,
    ) {
        if (vkJournal.size != 32 || userId.isBlank()) return
        synchronized(lock) {
            val k = userId.lowercase(Locale.ROOT)
            journalKeys.remove(k)?.let { TnoCrypto.zeroize(it) }
            journalKeys[k] = vkJournal.copyOf()
        }
        if (context != null) {
            if (appLockEnabled) {
                deleteHardwareBackgroundWrap(context)
            } else {
                persistCurrentHardwareWrap(context)
            }
        }
    }

    fun hasJournalKey(userId: String): Boolean = synchronized(lock) {
        journalKeys.containsKey(userId.lowercase(Locale.ROOT))
    }

    fun encryptJournalText(
        authorUserId: String,
        entryDateIso: String,
        plaintext: String,
        familyId: String? = null,
        entryId: String? = null,
    ): String? {
        if (authorUserId.isBlank() || plaintext.isEmpty()) return null
        val vk = synchronized(lock) { journalKeys[authorUserId.lowercase(Locale.ROOT)]?.copyOf() } ?: return null
        return try {
            TnoCrypto.encryptJournalProse(vk, plaintext, authorUserId, entryDateIso, familyId = familyId, entryId = entryId)
        } catch (_: Exception) {
            null
        } finally {
            TnoCrypto.zeroize(vk)
        }
    }

    fun decryptJournalText(
        authorUserId: String,
        entryDateIso: String,
        encryptedTextB64: String,
        familyId: String? = null,
        entryId: String? = null,
    ): String? {
        if (authorUserId.isBlank() || encryptedTextB64.isBlank()) return null
        val vk = synchronized(lock) { journalKeys[authorUserId.lowercase(Locale.ROOT)]?.copyOf() } ?: return null
        return try {
            TnoCrypto.decryptJournalProse(vk, encryptedTextB64, authorUserId, entryDateIso, familyId = familyId, entryId = entryId)
        } catch (_: Exception) {
            null
        } finally {
            TnoCrypto.zeroize(vk)
        }
    }

    fun decryptJournalEntry(entry: JournalEntryOut, familyId: String? = null): JournalEntryOut {
        if (entry.text.isNotEmpty() || entry.encrypted_text.isNullOrBlank() || entry.author_user_id.isNullOrBlank()) {
            return entry
        }
        val plain = (
            if (!familyId.isNullOrBlank() && entry.id.isNotBlank()) {
                decryptJournalText(entry.author_user_id, entry.entry_date, entry.encrypted_text, familyId = familyId, entryId = entry.id)
            } else {
                null
            }
            ) ?: decryptJournalText(entry.author_user_id, entry.entry_date, entry.encrypted_text)
            ?: return entry
        return entry.copy(text = plain)
    }

    /**
     * Record that the signed-in account is a password-never-sent one: its session came from the OPAQUE
     * sign-in or sign-up this app performs, so its password must never be sent to the server.
     * Kept with the custody prefs: it survives an app lock and is cleared on sign-out ([clearAll]).
     */
    fun markZeroKnowledgeAccount(context: Context? = null) {
        zeroKnowledgeAccount = true
        if (context == null) return
        synchronized(ioLock) {
            runCatching {
                context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .edit().putBoolean(PREF_ZERO_KNOWLEDGE, true).apply()
            }
        }
    }

    /** Whether the signed-in account is a password-never-sent one ([markZeroKnowledgeAccount]). */
    fun isZeroKnowledgeAccount(context: Context? = null): Boolean {
        if (zeroKnowledgeAccount) return true
        if (context == null) return false
        val stored = synchronized(ioLock) {
            runCatching {
                context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE).getBoolean(PREF_ZERO_KNOWLEDGE, false)
            }.getOrDefault(false)
        }
        if (stored) zeroKnowledgeAccount = true
        return stored
    }

    /** Zeroize RAM keys when Biometric App Lock engages (leaves no standing keys in heap). */
    fun lockInMemory() {
        synchronized(lock) {
            bundles.values.forEach { wipeBundle(it) }
            bundles.clear()
            journalKeys.values.forEach { TnoCrypto.zeroize(it) }
            journalKeys.clear()
            pendingTwofaMuk?.let { TnoCrypto.zeroize(it) }
            pendingTwofaMuk = null
            pendingTwofaChallenge = null
            pendingTwofaExpiresMs = 0L
        }
    }

    /** Full sign-out wipe: zeroize RAM + delete Keystore key + clear vault custody prefs. Server-key pins survive logout.
     *  A new sign-in sets [newSignIn]. It keeps the server's epoch and clock offset, just checked:
     *  storing the new keys needs the offset on a phone with a wrong clock. It keeps the
     *  password-never-sent mark too: every sign-in sets it, and if this one's credential can't be
     *  written, the account still on the phone needs it. */
    fun clearAll(context: Context? = null, newSignIn: Boolean = false) {
        synchronized(lock) {
            bundles.values.forEach { wipeBundle(it) }
            bundles.clear()
            journalKeys.values.forEach { TnoCrypto.zeroize(it) }
            journalKeys.clear()
            pendingTwofaMuk?.let { TnoCrypto.zeroize(it) }
            pendingTwofaMuk = null
            pendingTwofaChallenge = null
            pendingTwofaExpiresMs = 0L
            if (!newSignIn) {
                currentEpoch = null
                clockSkewSec = 0L
            }
        }
        com.dossiermd.ui.PrivateOmitted.clear()
        if (!newSignIn) zeroKnowledgeAccount = false
        if (context != null) {
            synchronized(ioLock) {
                runCatching {
                    KeyStore.getInstance(KEYSTORE).apply { load(null) }.deleteEntry(HW_KEY_ALIAS)
                }
                runCatching {
                    context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE).edit().clear()
                        .apply { if (newSignIn && zeroKnowledgeAccount) putBoolean(PREF_ZERO_KNOWLEDGE, true) }
                        .apply()
                }
            }
        }
    }

    // --- Hardware Keystore Background Custody (Mode A) & Mode B Envelope -----
    private data class StoredBundleDto(
        val familyId: String,
        val keyEpoch: Int,
        val dkStandard: String,
        val dkPrivate: String?,
        val privVaultSeed: String?,
        val privVaultPrivateSeed: String?,
    )

    private data class StoredCustodyDto(
        val epoch: TnoCrypto.SignedGrantEpochWire?,
        val bundles: List<StoredBundleDto>,
        val journalKeys: Map<String, String>? = null,
        val pinnedIssuerPublicKey: String? = null,
    )

    private fun snapshotDtoLocked(): StoredCustodyDto? {
        if (bundles.isEmpty() && journalKeys.isEmpty()) return null
        return StoredCustodyDto(
            epoch = currentEpoch,
            bundles = bundles.values.map {
                StoredBundleDto(
                    familyId = it.familyId,
                    keyEpoch = it.keyEpoch,
                    dkStandard = TnoCrypto.b64uEncode(it.dkStandard),
                    dkPrivate = it.dkPrivate?.let(TnoCrypto::b64uEncode),
                    privVaultSeed = it.privVaultSeed?.let(TnoCrypto::b64uEncode),
                    privVaultPrivateSeed = it.privVaultPrivateSeed?.let(TnoCrypto::b64uEncode),
                )
            },
            journalKeys = journalKeys.mapValues { TnoCrypto.b64uEncode(it.value) },
            pinnedIssuerPublicKey = pinnedIssuerPublicKey?.let(TnoCrypto::b64uEncode),
        )
    }

    /** Mode B: export active vault keys + `VK_Journal` into the `AppLock` / `PinLock` credential envelope. */
    fun exportForAppLock(): String? {
        val dto = synchronized(lock) { snapshotDtoLocked() } ?: return null
        val jsonBytes = gson.toJson(dto).toByteArray(Charsets.UTF_8)
        return try {
            TnoCrypto.b64uEncode(jsonBytes)
        } finally {
            jsonBytes.fill(0)
        }
    }

    /** Mode B: restore active vault keys + `VK_Journal` from the unlocked `AppLock` / `PinLock` credential envelope. */
    fun restoreFromAppLock(encoded: String?, context: Context? = null): Boolean {
        if (encoded.isNullOrBlank()) return false
        ensurePinnedIssuerLoaded(context)
        return runCatching {
            val pt = TnoCrypto.b64uDecode(encoded)
            val dto = gson.fromJson(String(pt, Charsets.UTF_8), StoredCustodyDto::class.java)
            pt.fill(0)
            restoreDtoIntoMemory(dto, context = context)
            true
        }.getOrDefault(false)
    }

    private fun restoreDtoIntoMemory(dto: StoredCustodyDto, context: Context?) {
        if (!dto.pinnedIssuerPublicKey.isNullOrBlank()) {
            val rawPin = runCatching { TnoCrypto.b64uDecode(dto.pinnedIssuerPublicKey) }.getOrNull()
            if (rawPin != null && rawPin.size == 32) {
                var newlyPinned = false
                synchronized(lock) {
                    if (pinnedIssuerPublicKey == null) {
                        pinnedIssuerPublicKey = rawPin.copyOf()
                        newlyPinned = true
                    }
                }
                if (newlyPinned) persistPinnedIssuer(context, rawPin)
                rawPin.fill(0)
            }
        }
        val restored = dto.bundles.map {
            TnoCrypto.VaultKeyBundle(
                familyId = it.familyId,
                keyEpoch = it.keyEpoch,
                dkStandard = TnoCrypto.b64uDecode(it.dkStandard),
                dkPrivate = it.dkPrivate?.let(TnoCrypto::b64uDecode),
                privVaultSeed = it.privVaultSeed?.let(TnoCrypto::b64uDecode),
                privVaultPrivateSeed = it.privVaultPrivateSeed?.let(TnoCrypto::b64uDecode),
            )
        }
        dto.journalKeys.orEmpty().forEach { (uid, b64) ->
            val raw = TnoCrypto.b64uDecode(b64)
            storeJournalKey(uid, raw, context = null)
            raw.fill(0)
        }
        putBundles(restored, dto.epoch, context = null)
        restored.forEach { wipeBundle(it) }
    }

    private fun getOrCreateHwKey(): SecretKey {
        val ks = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (ks.getKey(HW_KEY_ALIAS, null) as? SecretKey)?.let { return it }
        val spec = { strongBox: Boolean ->
            KeyGenParameterSpec.Builder(
                HW_KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setUserAuthenticationRequired(false)
                .apply {
                    if (strongBox && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                        setIsStrongBoxBacked(true)
                    }
                }
                .build()
        }
        return try {
            KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run {
                init(spec(true)); generateKey()
            }
        } catch (_: Exception) {
            runCatching { ks.deleteEntry(HW_KEY_ALIAS) }
            KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run {
                init(spec(false)); generateKey()
            }
        }
    }

    fun persistCurrentHardwareWrap(context: Context) {
        synchronized(ioLock) {
            val dto = synchronized(lock) { snapshotDtoLocked() } ?: return
            runCatching {
                val cipher = Cipher.getInstance(TRANSFORMATION).apply {
                    init(Cipher.ENCRYPT_MODE, getOrCreateHwKey())
                }
                val jsonBytes = gson.toJson(dto).toByteArray(Charsets.UTF_8)
                val ct = try {
                    cipher.doFinal(jsonBytes)
                } finally {
                    jsonBytes.fill(0)
                }
                val blob = Base64.encodeToString(cipher.iv, Base64.NO_WRAP) + ":" +
                    Base64.encodeToString(ct, Base64.NO_WRAP)
                context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .edit().putString(PREF_HW_BLOB, blob).apply()
            }
        }
    }

    fun restoreHardwareBackgroundWrap(context: Context): Boolean {
        ensurePinnedIssuerLoaded(context)
        if (synchronized(lock) { bundles.isNotEmpty() || journalKeys.isNotEmpty() }) return true
        synchronized(ioLock) {
            if (synchronized(lock) { bundles.isNotEmpty() || journalKeys.isNotEmpty() }) return true
            return runCatching {
                val raw = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .getString(PREF_HW_BLOB, null) ?: return false
                val parts = raw.split(":", limit = 2)
                if (parts.size != 2) return false
                val ks = KeyStore.getInstance(KEYSTORE).apply { load(null) }
                val key = ks.getKey(HW_KEY_ALIAS, null) as? SecretKey ?: return false
                val iv = Base64.decode(parts[0], Base64.NO_WRAP)
                val ct = Base64.decode(parts[1], Base64.NO_WRAP)
                val cipher = Cipher.getInstance(TRANSFORMATION).apply {
                    // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection -- decrypts Keystore-minted random IV
                    init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, iv))
                }
                val pt = cipher.doFinal(ct)
                val dto = gson.fromJson(String(pt, Charsets.UTF_8), StoredCustodyDto::class.java)
                pt.fill(0)
                restoreDtoIntoMemory(dto, context = context)
                true
            }.getOrDefault(false)
        }
    }

    fun deleteHardwareBackgroundWrap(context: Context) {
        synchronized(ioLock) {
            runCatching {
                KeyStore.getInstance(KEYSTORE).apply { load(null) }.deleteEntry(HW_KEY_ALIAS)
            }
            runCatching {
                context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .edit().remove(PREF_HW_BLOB).apply()
            }
        }
    }

    // --- OPAQUE v3 Unlock & Registration Helpers -----------------------------
    /** The key epoch of the bundle held for [familyId], or null when none is held. */
    fun heldKeyEpoch(familyId: String): Int? = synchronized(lock) {
        bundles[familyId.lowercase(Locale.ROOT)]?.keyEpoch
    }

    /**
     * After DossierMD's 428 `vault_key_epoch_mismatch`: take ONE family's newer bundle out of a
     * fresh `auth/vault-keys` answer, through the unlock path itself (same pin gate, same AAD and
     * signature checks). Returns the epoch now held when a NEWER bundle was stored, else null.
     * Never accepts a bundle at or below the held epoch and never touches another family's.
     *
     * This device keeps no user private key after unlock (the unlock key and the user keypair
     * are zeroed there), so only a bundle that needs none, a demo bundle in a demo session
     * ([acceptDemoBundles]), can be refreshed. For a real family the app asks for the password
     * ([com.dossiermd.data.VaultUnlockPrompt]).
     * TWIN: iOS Security/VaultCustody.swift `refreshFamilyBundle`.
     */
    fun refreshFamilyBundle(
        vaultKeys: VaultKeysOut,
        familyId: String,
        context: Context? = null,
        appLockEnabled: Boolean = false,
    ): Int? {
        val stored = unlockFromVaultKeys(vaultKeys, null, context, appLockEnabled, onlyFamilyId = familyId)
        return if (stored > 0) heldKeyEpoch(familyId) else null
    }

    fun unlockFromVaultKeys(
        vaultKeys: VaultKeysOut,
        muk: ByteArray? = null,
        context: Context? = null,
        appLockEnabled: Boolean = false,
        onlyFamilyId: String? = null,
    ): Int {
        try {
            val epoch = parseEpochMap(vaultKeys.vault_epoch)
            // (fail closed): nothing is unwrapped or held before the server's issuer key is
            // authenticated ([storeBundles] checks again when the bundles land).
            if (!issuerAuthenticated(epoch, context)) throw ServerKeyUnverifiedException()
            val unlocked = mutableListOf<TnoCrypto.VaultKeyBundle>()

            // Unwrapped demo keys are taken only in a demo session ([acceptDemoBundles]), and
            // never for a family this answer also wraps to the login: a server must not swap a
            // real family's keys for ones it knows.
            val wrapped = vaultKeys.family_keys.orEmpty().map { it.family_id.lowercase(Locale.ROOT) }.toSet()
            vaultKeys.demo_bundles.orEmpty().filter {
                acceptDemoBundles && it.family_id.lowercase(Locale.ROOT) !in wrapped
            }.forEach { d ->
                unlocked.add(
                    TnoCrypto.VaultKeyBundle(
                        familyId = d.family_id,
                        keyEpoch = d.key_epoch,
                        dkStandard = TnoCrypto.b64uDecode(d.dk_standard),
                        dkPrivate = d.dk_private?.let(TnoCrypto::b64uDecode),
                        privVaultSeed = d.priv_vault_seed?.let(TnoCrypto::b64uDecode),
                        privVaultPrivateSeed = d.priv_vault_private_seed?.let(TnoCrypto::b64uDecode),
                    ),
                )
            }

            if (muk != null && !vaultKeys.wrapped_user_keys.isNullOrBlank()) {
                val (xwingSeed, edSeed) = TnoCrypto.unwrapUserPrivateBundle(
                    muk,
                    TnoCrypto.b64uDecode(vaultKeys.wrapped_user_keys),
                    vaultKeys.user_id,
                )
                val ownEdPub: ByteArray
                val userKp: TnoCrypto.XWingKeyPair
                try {
                    ownEdPub = TnoCrypto.ed25519PublicKeyFromSeed(edSeed)
                    userKp = TnoCrypto.xwingKeygenDerand(xwingSeed)
                    val vkJournal = if (!vaultKeys.wrapped_vk_journal.isNullOrBlank()) {
                        TnoCrypto.unwrapVkJournal(muk, TnoCrypto.b64uDecode(vaultKeys.wrapped_vk_journal), vaultKeys.user_id)
                    } else {
                        TnoCrypto.deriveFallbackVkJournal(xwingSeed, vaultKeys.user_id)
                    }
                    storeJournalKey(vaultKeys.user_id, vkJournal, context = null)
                    vkJournal.fill(0)
                } finally {
                    xwingSeed.fill(0)
                    edSeed.fill(0)
                }
                try {
                    if (!vaultKeys.pub_user_sign.isNullOrBlank()) {
                        val serverPubSign = TnoCrypto.b64uDecode(vaultKeys.pub_user_sign)
                        require(TnoCrypto.constantTimeEqual(serverPubSign, ownEdPub)) {
                            "vaultKeys.pub_user_sign mismatch with MUK-unwrapped Ed25519 key"
                        }
                    }
                    for (fk in vaultKeys.family_keys.orEmpty()) {
                        val aad = "fmk:v3:${fk.family_id}:${vaultKeys.user_id}:${fk.key_epoch}"
                            .toByteArray(Charsets.US_ASCII)
                        val wrappedBytes = TnoCrypto.b64uDecode(fk.wrapped_vk)
                        val sigB64 = fk.signature?.takeIf { it.isNotBlank() }
                            ?: throw IllegalArgumentException("Missing FamilyMemberKey signature for ${fk.family_id}")
                        val sigBytes = TnoCrypto.b64uDecode(sigB64)
                        require(sigBytes.size == 64) { "Invalid FamilyMemberKey signature length for ${fk.family_id}" }
                        val isSelfSigned = fk.signer_user_id.isNullOrBlank() ||
                            fk.signer_user_id.equals(vaultKeys.user_id, ignoreCase = true)
                        val signerPubBytes = if (isSelfSigned) {
                            if (!fk.signer_pub_user_sign.isNullOrBlank()) {
                                require(
                                    TnoCrypto.constantTimeEqual(
                                        TnoCrypto.b64uDecode(fk.signer_pub_user_sign),
                                        ownEdPub,
                                    ),
                                ) { "Self-signed FamilyMemberKey signer key mismatch for ${fk.family_id}" }
                            }
                            ownEdPub
                        } else {
                            val sp = fk.signer_pub_user_sign?.takeIf { it.isNotBlank() }
                                ?: throw IllegalArgumentException("Missing signer key for ${fk.family_id}")
                            TnoCrypto.b64uDecode(sp)
                        }
                        val sigMsg = TnoCrypto.concat(
                            "dm-fmk-sig-v3|".toByteArray(Charsets.US_ASCII),
                            aad,
                            "|".toByteArray(Charsets.US_ASCII),
                            wrappedBytes,
                        )
                        require(TnoCrypto.ed25519Verify(signerPubBytes, sigMsg, sigBytes)) {
                            "Invalid FamilyMemberKey signature for ${fk.family_id}"
                        }
                        val raw = TnoCrypto.unwrapKeyFromXwing(userKp, wrappedBytes, aad)
                        try {
                            require(raw.size == 128 || raw.size == 64) {
                                "Invalid unwrapped FamilyMemberKey length for ${fk.family_id}"
                            }
                            val privVaultSeed = raw.copyOfRange(32, 64)
                            if (!fk.pub_vault.isNullOrBlank()) {
                                val pvKp = TnoCrypto.xwingKeygenDerand(privVaultSeed)
                                try {
                                    require(
                                        TnoCrypto.constantTimeEqual(
                                            pvKp.publicKey,
                                            TnoCrypto.b64uDecode(fk.pub_vault),
                                        ),
                                    ) { "pub_vault mismatch for ${fk.family_id}" }
                                } finally {
                                    pvKp.zeroize()
                                }
                            }
                            if (raw.size == 128) {
                                val privVaultPrivateSeed = raw.copyOfRange(96, 128)
                                if (!fk.pub_vault_private.isNullOrBlank()) {
                                    val pvpKp = TnoCrypto.xwingKeygenDerand(privVaultPrivateSeed)
                                    try {
                                        require(
                                            TnoCrypto.constantTimeEqual(
                                                pvpKp.publicKey,
                                                TnoCrypto.b64uDecode(fk.pub_vault_private),
                                            ),
                                        ) { "pub_vault_private mismatch for ${fk.family_id}" }
                                    } finally {
                                        pvpKp.zeroize()
                                    }
                                }
                                unlocked.add(
                                    TnoCrypto.VaultKeyBundle(
                                        familyId = fk.family_id,
                                        keyEpoch = fk.key_epoch,
                                        dkStandard = raw.copyOfRange(0, 32),
                                        privVaultSeed = privVaultSeed,
                                        dkPrivate = raw.copyOfRange(64, 96),
                                        privVaultPrivateSeed = privVaultPrivateSeed,
                                    ),
                                )
                            } else {
                                unlocked.add(
                                    TnoCrypto.VaultKeyBundle(
                                        familyId = fk.family_id,
                                        keyEpoch = fk.key_epoch,
                                        dkStandard = raw.copyOfRange(0, 32),
                                        privVaultSeed = privVaultSeed,
                                        dkPrivate = null,
                                        privVaultPrivateSeed = null,
                                    ),
                                )
                            }
                        } finally {
                            raw.fill(0)
                        }
                    }
                } finally {
                    userKp.zeroize()
                    TnoCrypto.zeroize(ownEdPub)
                }
            }

            // No rollback: never a bundle older than the one held, or than the highest epoch this
            // login adopted for the family on this device (kept across sign-out). A refresh
            // ([refreshFamilyBundle]) keeps that family's bundle only, and only a newer one.
            val accepted = unlocked.filter {
                val held = heldKeyEpoch(it.familyId)
                val floor = maxOf(held ?: 0, keyEpochFloor(vaultKeys.user_id, it.familyId, context) ?: 0)
                if (onlyFamilyId == null) {
                    it.keyEpoch >= floor
                } else {
                    it.familyId.equals(onlyFamilyId, ignoreCase = true) && it.keyEpoch >= floor &&
                        (held == null || it.keyEpoch > held)
                }
            }
            if (accepted.isNotEmpty() || (muk != null && onlyFamilyId == null)) {
                storeBundles(accepted, epoch, context = context, appLockEnabled = appLockEnabled)
                raiseKeyEpochFloors(vaultKeys.user_id, accepted, context)
            } else if (epoch != null) {
                cacheEpoch(epoch, context = context)
            }
            unlocked.forEach { wipeBundle(it) }
            return accepted.size
        } finally {
            TnoCrypto.zeroize(muk)
        }
    }

    /**
     * Set only by a demo sign-in. The phones have none (the public demo is web-only), so in the
     * app this stays false and `demo_bundles` are never read. TWIN: web `isDemoSession`.
     */
    @Volatile
    internal var acceptDemoBundles = false

    /** The highest key epoch [userId] adopted for [familyId] on this device, or null. Needs a
     *  context (the floor lives in its own preferences file); none means no floor. */
    internal fun keyEpochFloor(userId: String, familyId: String, context: Context?): Int? {
        context ?: return null
        val v = context.getSharedPreferences(FLOOR_PREFS_NAME, Context.MODE_PRIVATE)
            .getInt(floorKey(userId, familyId), -1)
        return v.takeIf { it >= 0 }
    }

    private fun raiseKeyEpochFloors(userId: String, accepted: List<TnoCrypto.VaultKeyBundle>, context: Context?) {
        context ?: return
        val prefs = context.getSharedPreferences(FLOOR_PREFS_NAME, Context.MODE_PRIVATE)
        val edit = prefs.edit()
        for (b in accepted) {
            val key = floorKey(userId, b.familyId)
            if (b.keyEpoch > prefs.getInt(key, -1)) edit.putInt(key, b.keyEpoch)
        }
        edit.apply()
    }

    /** Hold the keys this device itself made, now that the server says the family uses them.
     *  TWIN: web lib/vaultCustody.ts `adoptChangedFamilyKeys`. */
    fun adoptChangedFamilyKeys(
        userId: String,
        bundle: TnoCrypto.VaultKeyBundle,
        context: Context?,
        appLockEnabled: Boolean,
    ) {
        val held = heldKeyEpoch(bundle.familyId)
        if (held != null && held >= bundle.keyEpoch) return
        storeBundles(listOf(bundle), context = context, appLockEnabled = appLockEnabled)
        raiseKeyEpochFloors(userId, listOf(bundle), context)
    }

    private fun floorKey(userId: String, familyId: String) =
        "${userId.lowercase(Locale.ROOT)}|${familyId.lowercase(Locale.ROOT)}"

    fun generateRecoveryPhrase24(): String {
        val rnd = ByteArray(24).also { rng.nextBytes(it) }
        return rnd.joinToString(" ") { b -> RECOVERY_WORDS[b.toInt() and 63] }
    }

    fun buildOpaqueRegistrationFinish(
        password: String,
        secretKey: String?,
        email: String,
        blindScalar: java.math.BigInteger,
        startOut: OpaqueRegisterStartOut,
        strictTno: Boolean = false,
        originUrl: String? = null,
        context: Context? = null,
        minDelaySeconds: Int = TnoCrypto.DEFAULT_RECOVERY_DELAY_SEC,
    ): Triple<OpaqueRegisterFinishIn, TnoCrypto.VaultKeyBundle, String> {
        val (regRecord, muk) = TnoCrypto.opaqueClientFinishRegistration(
            password = password,
            blindScalar = blindScalar,
            evaluatedElement = TnoCrypto.b64uDecode(startOut.evaluated_element),
            serverPublicKey = TnoCrypto.b64uDecode(startOut.server_public_key),
            userIdentity = email.trim().lowercase(Locale.ROOT),
            secretKey = secretKey,
        )
        try {
            val userXwingSeed = ByteArray(32).also { rng.nextBytes(it) }
            val userEdSeed = ByteArray(32).also { rng.nextBytes(it) }
            val vkJournal = ByteArray(32).also { rng.nextBytes(it) }
            val userXwingKp = TnoCrypto.xwingKeygenDerand(userXwingSeed)
            val userEdPub = TnoCrypto.ed25519PublicKeyFromSeed(userEdSeed)
            val wrappedUser = TnoCrypto.wrapUserPrivateBundle(muk, userXwingSeed, userEdSeed, startOut.user_id)
            val wrappedVkJournal = TnoCrypto.wrapVkJournal(muk, vkJournal, startOut.user_id)
            storeJournalKey(startOut.user_id, vkJournal, context = null)
            vkJournal.fill(0)

            val dkStd = ByteArray(32).also { rng.nextBytes(it) }
            val dkPriv = ByteArray(32).also { rng.nextBytes(it) }
            val pvSeed = ByteArray(32).also { rng.nextBytes(it) }
            val pvpSeed = ByteArray(32).also { rng.nextBytes(it) }
            val pvKp = TnoCrypto.xwingKeygenDerand(pvSeed)
            val pvpKp = TnoCrypto.xwingKeygenDerand(pvpSeed)

            val fid = startOut.family_id
            val uid = startOut.user_id
            val vkAad = "fmk:v3:$fid:$uid:1".toByteArray(Charsets.US_ASCII)
            val fullVk = ByteArray(128).apply {
                System.arraycopy(dkStd, 0, this, 0, 32)
                System.arraycopy(pvSeed, 0, this, 32, 32)
                System.arraycopy(dkPriv, 0, this, 64, 32)
                System.arraycopy(pvpSeed, 0, this, 96, 32)
            }
            val wrappedVk = TnoCrypto.wrapKeyToXwing(userXwingKp.publicKey, fullVk, vkAad)
            val wrappedVkSig = TnoCrypto.ed25519Sign(
                userEdSeed,
                "dm-fmk-sig-v3|".toByteArray() + vkAad + "|".toByteArray() + wrappedVk,
            )
            val pvSig = TnoCrypto.ed25519Sign(userEdSeed, "dm-pv-sig-v3|$fid|1|1|".toByteArray() + pvKp.publicKey)
            val pvpSig = TnoCrypto.ed25519Sign(userEdSeed, "dm-pv-sig-v3|$fid|1|2|".toByteArray() + pvpKp.publicKey)

            val escrowB64 = if (!strictTno && !startOut.pub_recovery.isNullOrBlank()) {
                val pubRecBytes = TnoCrypto.b64uDecode(startOut.pub_recovery)
                // Fail closed: escrow is sealed only to a recovery key checked against the pin.
                verifyRecoveryKeyAgainstPin(originUrl ?: throw ServerKeyUnverifiedException(), pubRecBytes, context)
                TnoCrypto.b64uEncode(
                    TnoCrypto.sealTier1ToRecovery(
                        pubRecovery = pubRecBytes,
                        familyId = fid,
                        ownerUserId = uid,
                        email = email,
                        dkStandard = dkStd,
                        privVaultSeed = pvSeed,
                        minDelaySeconds = minDelaySeconds,
                    ),
                )
            } else {
                null
            }

            val phrase = generateRecoveryPhrase24()
            val recWrapped = TnoCrypto.b64uEncode(TnoCrypto.wrapRecoveryV4(phrase, fid, fullVk))
            fullVk.fill(0)
            userXwingSeed.fill(0)
            userEdSeed.fill(0)

            val finishIn = OpaqueRegisterFinishIn(
                ceremony_id = startOut.ceremony_id,
                opaque_record = TnoCrypto.b64uEncode(regRecord),
                has_secret_key = !secretKey.isNullOrBlank(),
                pub_user_kem = TnoCrypto.b64uEncode(userXwingKp.publicKey),
                pub_user_sign = TnoCrypto.b64uEncode(userEdPub),
                wrapped_user_keys = TnoCrypto.b64uEncode(wrappedUser),
                wrapped_vk_journal = TnoCrypto.b64uEncode(wrappedVkJournal),
                pub_vault = TnoCrypto.b64uEncode(pvKp.publicKey),
                pub_vault_owner_sig = TnoCrypto.b64uEncode(pvSig),
                pub_vault_private = TnoCrypto.b64uEncode(pvpKp.publicKey),
                pub_vault_private_owner_sig = TnoCrypto.b64uEncode(pvpSig),
                wrapped_vk = TnoCrypto.b64uEncode(wrappedVk),
                wrapped_vk_sig = TnoCrypto.b64uEncode(wrappedVkSig),
                recovery_wrapped = recWrapped,
                strict_tno = strictTno,
                recovery_hsm_wrapped = escrowB64,
                // The family's keys are made here at epoch 1: commit to both for the server.
                kc_std = TnoCrypto.b64uEncode(KeyCommitment.commitStandard(dkStd, fid, 1)),
                kc_priv = TnoCrypto.b64uEncode(KeyCommitment.commitPrivate(dkPriv, fid, 1)),
            )
            val bundle = TnoCrypto.VaultKeyBundle(fid, 1, dkStd, dkPriv, pvSeed, pvpSeed)
            return Triple(finishIn, bundle, phrase)
        } finally {
            muk.fill(0)
        }
    }
}
