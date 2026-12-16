package com.dossiermd.security

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import com.dossiermd.data.ApiService
import com.dossiermd.data.OpaqueResetOut
import com.dossiermd.data.RecoveryEscrowReleaseIn
import com.dossiermd.data.RecoveryEscrowReleaseOut
import com.dossiermd.data.RecoveryEscrowStartIn
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.peekErrorDetail
import com.dossiermd.ui.RECOVERY_DEVICE_SEED_BYTES
import com.dossiermd.ui.RecoveryEscrowCopy
import com.dossiermd.ui.RecoveryEscrowOutcome
import com.dossiermd.ui.RecoveryEscrowRefusal
import com.dossiermd.ui.pendingReleaseAt
import com.dossiermd.ui.recoveryEscrowRefusal
import com.google.gson.JsonElement
import java.security.KeyStore
import java.security.SecureRandom
import java.util.Base64
import java.util.Locale
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlin.coroutines.cancellation.CancellationException
import org.json.JSONObject

/*
 * The device half of the 72-hour recovery escrow (rules and copy: `ui/RecoveryEscrow.kt`).
 * TWIN: web `lib/recoveryEscrowDevice.ts` ↔ iOS `UI/RecoveryEscrow.swift` + its Keychain record.
 *
 * The device that STARTS a hold keeps, for the whole wait, exactly five fields: the X-Wing key
 * seed whose public key went to `POST /auth/recovery-escrow/start` (sealed under a non-exportable
 * Android Keystore AES-GCM key, never stored in the clear), the email, the login's id, the hold id
 * and the release time. No password, reset token or family key is stored. The record lives in its
 * own preferences file, NOT the session store, so it survives a sign-out (this phone may be
 * signed in to another account while it waits). It is removed when the recovery finishes, when
 * the server says the request has ended, or when the person forgets it here.
 */

/** What the screens may read: everything but the seed. */
data class RecoveryRequest(
    val email: String,
    val userId: String,
    val holdId: String,
    /** Epoch seconds, from the recovery service. */
    val releaseAt: Long,
    /** Epoch milliseconds, this device's clock. */
    val startedAt: Long,
)

/** The stored record: the public part plus the sealed seed. */
data class StoredRecoveryRecord(val request: RecoveryRequest, val sealedSeed: String)

/** The two records: [ACTIVE], a request the server confirmed (it has a hold id), and [DRAFT], the
 *  device key of a start whose answer has not come back. A start never writes over [ACTIVE] until
 *  the server confirms the new hold, so a request already waiting survives a start that fails.
 *  TWIN: web `RecoveryRecordSlot` ↔ iOS `RecoveryRecordSlot`. */
enum class RecoveryRecordSlot(val key: String) { ACTIVE("active"), DRAFT("draft") }

/** Where the record lives (a preferences file on a device; tests inject a memory store). */
interface RecoveryRequestStore {
    fun read(slot: RecoveryRecordSlot = RecoveryRecordSlot.ACTIVE): StoredRecoveryRecord?
    /** Throws when the record cannot be kept. */
    fun write(record: StoredRecoveryRecord, slot: RecoveryRecordSlot = RecoveryRecordSlot.ACTIVE)
    fun remove(slot: RecoveryRecordSlot = RecoveryRecordSlot.ACTIVE)
}

/** Seals the seed so only this device can open it (the Keystore on a device). */
interface RecoverySeedSealer {
    /** Throws when the seed cannot be sealed. */
    fun seal(seed: ByteArray): String
    /** Null when the key is gone or the blob does not open. */
    fun open(blob: String): ByteArray?
}

/** A start whose outcome is unknown (no answer, a timeout, or anything but DossierMD's own JSON 4xx
 *  refusal): the server may have opened a hold. Its device key stays as the draft, so a retry
 *  (with this link or a new one) starts with the same key. TWIN: web/iOS `RecoveryStartUnconfirmed`. */
class RecoveryStartUnconfirmed(cause: Throwable) : IllegalStateException(RecoveryEscrowCopy.start_unconfirmed, cause)

/** Storage this device can't offer: nothing is started. */
class RecoveryStorageUnavailable : IllegalStateException(RecoveryEscrowCopy.error_storage)

/** This device's copy of the request can't be read, or the release didn't open with it. */
class RecoveryDeviceKeyException : SecurityException(RecoveryEscrowCopy.error_device_key)

/** No request is kept on this device. */
class RecoveryNotWaitingException : IllegalStateException(RecoveryEscrowCopy.none_title)

/** A DossierMD JSON refusal of a recovery-escrow call, with its detail. */
fun recoveryEscrowRefusalOf(error: Throwable): Pair<RecoveryEscrowRefusal, JsonElement?>? {
    val http = error as? retrofit2.HttpException ?: return null
    val response = http.response() ?: return null
    val contentType = response.raw().header("Content-Type") ?: response.errorBody()?.contentType()?.toString()
    if (contentType?.contains("json", ignoreCase = true) != true) return null
    val detail = peekErrorDetail(http)
    return recoveryEscrowRefusal(http.code(), detail)?.let { it to detail }
}

/** The answer of asking whether the request can be released yet. */
sealed interface RecoveryCheck {
    data class Waiting(val releaseAt: Long) : RecoveryCheck
    data object Ready : RecoveryCheck
    data object Closed : RecoveryCheck
}

class RecoveryEscrowDevice(
    private val store: RecoveryRequestStore,
    private val sealer: RecoverySeedSealer,
    private val nowMs: () -> Long = System::currentTimeMillis,
) {
    private val rng = SecureRandom()

    /** The request waiting on this device, if any. Never throws. */
    fun load(): RecoveryRequest? = runCatching { store.read() }.getOrNull()
        ?.request?.takeIf { it.holdId.isNotEmpty() }

    /** Whether a start's answer never came back (its device key is kept as the draft). Never throws. */
    fun hasUnconfirmedStart(): Boolean = runCatching { store.read(RecoveryRecordSlot.DRAFT) }.getOrNull() != null

    /** Remove the request from this device. It does NOT cancel it on the server. */
    fun forget() {
        runCatching { store.remove() }
    }

    /**
     * Start a 72-hour recovery from an opened reset link: make a device key (or reuse the draft's,
     * when an earlier start for this address got no answer), keep it here as the DRAFT, and ask the
     * server to open a hold for its public half. The draft is written BEFORE the request (a device
     * that can't keep it starts nothing); a request already waiting here is replaced only once the
     * server confirms the new hold (201), as the server replaces the earlier hold then too.
     * DossierMD's own refusal (a JSON 4xx) drops the draft; any other failure keeps it and throws
     * [RecoveryStartUnconfirmed]. A successful start spends the reset link.
     */
    suspend fun start(api: ApiService, email: String, resetToken: String): RecoveryRequest {
        val identity = email.trim().lowercase(Locale.ROOT)
        val kept = runCatching { store.read(RecoveryRecordSlot.DRAFT) }.getOrNull()?.takeIf { it.request.email == identity }
        val reused = kept?.let { sealer.open(it.sealedSeed)?.takeIf { s -> s.size == RECOVERY_DEVICE_SEED_BYTES } }
        val seed = reused ?: ByteArray(RECOVERY_DEVICE_SEED_BYTES).also(rng::nextBytes)
        val keypair = TnoCrypto.xwingKeygenDerand(seed)
        try {
            val draft = if (reused != null && kept != null) kept else {
                val sealed = try { sealer.seal(seed) } catch (_: Exception) { throw RecoveryStorageUnavailable() }
                StoredRecoveryRecord(RecoveryRequest(identity, "", "", 0, nowMs()), sealed).also {
                    try { store.write(it, RecoveryRecordSlot.DRAFT) } catch (_: Exception) { throw RecoveryStorageUnavailable() }
                }
            }
            val out = try {
                api.recoveryEscrowStart(
                    RecoveryEscrowStartIn(
                        email = identity,
                        pub_client_rec = TnoCrypto.b64uEncode(keypair.publicKey),
                        reset_token = resetToken,
                    ),
                )
            } catch (e: CancellationException) {
                throw e // the request may have gone: the draft stays
            } catch (e: Exception) {
                if (OfflinePolicy.isApiRejection(e, (400..499).toSet())) {
                    runCatching { store.remove(RecoveryRecordSlot.DRAFT) }
                    throw e
                }
                throw RecoveryStartUnconfirmed(e)
            }
            val record = draft.copy(
                request = draft.request.copy(userId = out.user_id, holdId = out.hold_id, releaseAt = out.release_at, startedAt = nowMs()),
            )
            // The hold exists but this device can't keep its key: it can never finish here.
            try { store.write(record) } catch (_: Exception) { throw RecoveryStorageUnavailable() }
            runCatching { store.remove(RecoveryRecordSlot.DRAFT) }
            return record.request
        } finally {
            seed.fill(0)
            keypair.zeroize()
        }
    }

    /**
     * Ask the server about the request without finishing it. Before the release time this answers
     * 425 and changes nothing; a request that ended answers [RecoveryCheck.Closed] and is forgotten
     * here. Called only by "Check again" while this device's clock says the wait is running: a
     * release starts the grant's one-hour clock. Other failures throw.
     */
    suspend fun check(api: ApiService, request: RecoveryRequest): RecoveryCheck {
        try {
            api.recoveryEscrowRelease(RecoveryEscrowReleaseIn(email = request.email, hold_id = request.holdId))
            // Released already (this device's clock was behind). Its grant now runs for an hour.
            return RecoveryCheck.Ready
        } catch (e: Exception) {
            val refusal = recoveryEscrowRefusalOf(e) ?: throw e
            when (refusal.first.outcome) {
                RecoveryEscrowOutcome.WAIT -> {
                    val at = pendingReleaseAt(refusal.second) ?: request.releaseAt
                    if (at != request.releaseAt) updateReleaseAt(at)
                    return RecoveryCheck.Waiting(at)
                }
                RecoveryEscrowOutcome.CLOSED -> {
                    forget()
                    return RecoveryCheck.Closed
                }
                else -> throw e
            }
        }
    }

    /** Keep the release time the server named (a 425 can move it). */
    fun updateReleaseAt(releaseAt: Long) {
        val record = runCatching { store.read() }.getOrNull() ?: return
        runCatching { store.write(record.copy(request = record.request.copy(releaseAt = releaseAt))) }
    }

    /**
     * Finish: confirm this server's keys ([verifyServer], before the release, as a release starts the
     * grant's one-hour clock), ask for the release, open the grant and each family's keys with this device's key,
     * build a new credential for [newPassword] here ([startOpaqueReset], which sends no password)
     * and install it with the released keys. The new password applies at once: every device is
     * signed out and passkeys are removed. On success the request is forgotten here; on a refusal
     * that ends the request too. Anything else keeps it, so a retry within the grant's hour gets
     * the same grant back.
     */
    suspend fun finish(api: ApiService, newPassword: String, verifyServer: suspend () -> Unit): OpaqueResetOut {
        val record = runCatching { store.read() }.getOrNull()
        if (record == null || record.request.holdId.isEmpty()) throw RecoveryNotWaitingException()
        val request = record.request
        val seed = sealer.open(record.sealedSeed)?.takeIf { it.size == RECOVERY_DEVICE_SEED_BYTES }
            ?: throw RecoveryDeviceKeyException()
        val keypair = TnoCrypto.xwingKeygenDerand(seed)
        val bundles = LinkedHashMap<String, ByteArray>()
        try {
            verifyServer()
            val released: RecoveryEscrowReleaseOut = try {
                api.recoveryEscrowRelease(RecoveryEscrowReleaseIn(email = request.email, hold_id = request.holdId))
            } catch (e: Exception) {
                forgetIfClosed(e)
                throw e
            }
            val grant = try {
                val grant = TnoCrypto.unsealRecoveryGrant(
                    keypair, request.userId, request.holdId, TnoCrypto.b64uDecode(released.sealed_recovery_grant),
                )
                for (family in released.families) {
                    val (dk, pv) = TnoCrypto.unsealTier1FromRecoveryRelease(
                        keypair, family.family_id, request.holdId, TnoCrypto.b64uDecode(family.sealed_bundle),
                    )
                    bundles[family.family_id] = TnoCrypto.concat(dk, pv)
                    dk.fill(0)
                    pv.fill(0)
                }
                grant
            } catch (_: Exception) {
                throw RecoveryDeviceKeyException()
            }
            val ceremony = try {
                startOpaqueReset(api, request.email, newPassword, recoveryGrant = grant, verifyServer = verifyServer)
            } catch (e: Exception) {
                forgetIfClosed(e)
                throw e
            }
            try {
                val out = ceremony.finish(bundles)
                forget()
                return out
            } catch (e: Exception) {
                ceremony.discard()
                forgetIfClosed(e)
                throw e
            }
        } finally {
            seed.fill(0)
            keypair.zeroize()
            bundles.values.forEach { it.fill(0) }
        }
    }

    private fun forgetIfClosed(error: Throwable) {
        if (recoveryEscrowRefusalOf(error)?.first?.outcome == RecoveryEscrowOutcome.CLOSED) forget()
    }

    companion object {
        @Volatile private var shared: RecoveryEscrowDevice? = null

        /** The device's one instance: its own preferences file and its own Keystore key. */
        fun of(context: Context): RecoveryEscrowDevice = shared ?: synchronized(this) {
            shared ?: RecoveryEscrowDevice(
                PrefsRecoveryRequestStore(context.applicationContext),
                KeystoreRecoverySeedSealer,
            ).also { shared = it }
        }

        /** Tests only: replace (or with null restore) the device instance. */
        fun setForTests(device: RecoveryEscrowDevice?) {
            shared = device
        }
    }
}

/** A store in memory (tests and previews). */
class MemoryRecoveryRequestStore : RecoveryRequestStore {
    private val kept = java.util.concurrent.ConcurrentHashMap<RecoveryRecordSlot, StoredRecoveryRecord>()
    override fun read(slot: RecoveryRecordSlot) = kept[slot]
    override fun write(record: StoredRecoveryRecord, slot: RecoveryRecordSlot) { kept[slot] = record }
    override fun remove(slot: RecoveryRecordSlot) { kept.remove(slot) }
}

/** The record in its own preferences file, deliberately outside the session store so a
 *  sign-out's wipe does not reach it. Written with `commit()`: a start must know it was kept. */
class PrefsRecoveryRequestStore(context: Context) : RecoveryRequestStore {
    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    override fun read(slot: RecoveryRecordSlot): StoredRecoveryRecord? {
        val raw = prefs.getString(slot.key, null) ?: return null
        return runCatching {
            val json = JSONObject(raw)
            if (json.getInt("v") != 1) return null
            StoredRecoveryRecord(
                RecoveryRequest(
                    email = json.getString("email"),
                    userId = json.getString("user_id"),
                    holdId = json.getString("hold_id"),
                    releaseAt = json.getLong("release_at"),
                    startedAt = json.getLong("started_at"),
                ),
                json.getString("sealed_seed"),
            )
        }.getOrNull()
    }

    override fun write(record: StoredRecoveryRecord, slot: RecoveryRecordSlot) {
        val r = record.request
        val json = JSONObject()
            .put("v", 1).put("email", r.email).put("user_id", r.userId).put("hold_id", r.holdId)
            .put("release_at", r.releaseAt).put("started_at", r.startedAt).put("sealed_seed", record.sealedSeed)
        check(prefs.edit().putString(slot.key, json.toString()).commit()) { "recovery request not kept" }
    }

    override fun remove(slot: RecoveryRecordSlot) {
        prefs.edit().remove(slot.key).commit()
    }

    private companion object {
        const val PREFS = "dm_recovery_escrow_v1"
    }
}

/** The seed sealed under a non-exportable, hardware-backed AES-256-GCM Keystore key (StrongBox
 *  where available) with AAD `dm-recovery-device-seed-v1`, as web's non-extractable key. Not
 *  user-auth-gated: the person may have no app lock, and no session, while they wait. */
object KeystoreRecoverySeedSealer : RecoverySeedSealer {
    private const val KEY_ALIAS = "dm_recovery_escrow_seed_v1"
    private const val KEYSTORE = "AndroidKeyStore"
    private const val TRANSFORMATION = "AES/GCM/NoPadding"
    private val AAD = "dm-recovery-device-seed-v1".toByteArray(Charsets.US_ASCII)

    private fun keyStore(): KeyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }

    private fun existingKey(): SecretKey? = runCatching { keyStore().getKey(KEY_ALIAS, null) as? SecretKey }.getOrNull()

    private fun spec(strongBox: Boolean): KeyGenParameterSpec {
        val builder = KeyGenParameterSpec.Builder(KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
        if (strongBox && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) builder.setIsStrongBoxBacked(true)
        return builder.build()
    }

    private fun createKey(): SecretKey = try {
        KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run { init(spec(true)); generateKey() }
    } catch (_: Exception) {
        runCatching { keyStore().deleteEntry(KEY_ALIAS) }
        KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run { init(spec(false)); generateKey() }
    }

    override fun seal(seed: ByteArray): String {
        val key = existingKey() ?: createKey()
        val cipher = Cipher.getInstance(TRANSFORMATION).apply { init(Cipher.ENCRYPT_MODE, key); updateAAD(AAD) }
        val iv = cipher.iv
        val ct = cipher.doFinal(seed)
        val enc = Base64.getEncoder()
        return enc.encodeToString(iv) + ":" + enc.encodeToString(ct)
    }

    override fun open(blob: String): ByteArray? {
        val key = existingKey() ?: return null
        val parts = blob.split(":", limit = 2)
        if (parts.size != 2) return null
        return runCatching {
            val dec = Base64.getDecoder()
            val cipher = Cipher.getInstance(TRANSFORMATION).apply {
                // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection -- decrypt with the IV generated at seal time; no reuse.
                init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, dec.decode(parts[0])))
                updateAAD(AAD)
            }
            cipher.doFinal(dec.decode(parts[1]))
        }.getOrNull()
    }
}
