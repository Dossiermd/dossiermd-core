package com.dossiermd.data

import kotlinx.coroutines.flow.first
import androidx.datastore.preferences.core.stringPreferencesKey

// TWIN: ios/DossierMDTests/NativeRefreshFixtures.swift. Fictional, fixed; never clock-derived.
internal object NativeRefreshFixtures {
    const val SID = "00000000-0000-4000-8000-000000000002"
    const val OTHER_SID = "00000000-0000-4000-8000-000000000003"
    const val BASE = "https://dossiermd.example.org/"
    const val ABSOLUTE = "2027-01-16T12:00:00Z"
    const val IDLE = "2026-11-17T12:00:00Z"
    const val R0 = "dmr1.eu.user.AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    const val R1 = "dmr1.eu.user.AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAE"
    const val RID = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
    const val PIN = "246813"

    // Observe the real reserved cleanup; tests must not bypass it with the legacy callback.
    fun observeRefusal(tokens: TokenStore, observe: (RefreshRefusal) -> Unit) {
        val factory = tokens.rejectionCleanupFactory
        if (factory == null) tokens.setSessionRejectionCleanup(observe)
        else tokens.rejectionCleanupFactory = { reservation, refusal ->
            val cleanup = factory(reservation, refusal)
            val action: () -> Boolean = { observe(refusal); cleanup() }
            action
        }
    }

    // Use the production setup/unlock handover so a refresh has a real held sealer.
    suspend fun armPinSession(tokens: TokenStore, pair: TokenPair = legacyPair(), pin: String = PIN,
        duressSeal: String = PinLock.sealFillerDuress()) {
        tokens.save(pair)
        val owner = requireNotNull(tokens.refreshOwner())
        val plaintext = requireNotNull(tokens.credentialsToSeal(owner))
        tokens.enablePinLock(PinLock.seal(pin, plaintext.toByteArray()), duressSeal, realPin = pin,
            expectedOwner = owner, expectedPlaintext = plaintext)
    }

    suspend fun unlockPinSession(tokens: TokenStore, pin: String = PIN) {
        tokens.clearMemory()
        val proof = tokens.beginUnlock()
        val plaintext = String(requireNotNull(PinLock.open(pin, proof.payload)), Charsets.UTF_8)
        tokens.unlockCredentials(plaintext, proof, pin = pin)
    }

    // Model a process restart with a valid canonical refresh-only record, not a malformed login
    // response with an empty access token. Use TokenStore's existing DataStore, never a second one.
    suspend fun saveRefreshOnly(tokens: TokenStore, pair: TokenPair = legacyPair()) {
        tokens.save(pair)
        val plaintext = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.editPrefs { it[stringPreferencesKey("native_credentials_v1")] = StoredCredentials("none", plaintext).encode() }
        check(tokens.loadCredentials() is CredentialLoadState.RefreshOnly)
    }

    // The DataStore delegate may belong to an earlier Robolectric Application. Read the exact
    // canonical item through its owner, never guess its file using this test's filesDir.
    suspend fun credentialBytes(tokens: TokenStore): ByteArray = requireNotNull(
        tokens.editPrefs {}[stringPreferencesKey("native_credentials_v1")]
    ).toByteArray(Charsets.UTF_8)

    // Literal byte boundaries, independent of the production constants; identical Swift fixtures.
    const val ITEM_LIMIT = 262144
    const val FIELD_LIMIT = 131072
    val MALFORMED_TOKEN_TYPES = listOf("{}", "[]", "true", "7")

    fun paddedItem(json: String, bytes: Int) = json + " ".repeat(bytes - json.toByteArray(Charsets.UTF_8).size)

    fun storedJson(mode: String, payload: String, seal: String = "x") =
        """{"version":1,"mode":"$mode","payload":"$payload","duress_seal":"$seal"}"""

    fun tokenTypeJson(value: String?) =
        """{"access_token":"fixture-access-0","refresh_token":"$R0"${value?.let { ",\"token_type\":$it" } ?: ""}}"""

    fun pair(generation: Long = 7, sid: String = SID) = TokenPair(
        access_token = if (generation == 8L || generation == 0L) "fixture-access-1" else "fixture-access-0",
        refresh_token = if (generation == 8L || generation == 0L) R1 else R0,
        session_id = sid,
        refresh_generation = generation,
        session_expires_at = ABSOLUTE,
        idle_expires_at = IDLE,
    )

    fun legacyPair() = TokenPair("fixture-access-0", "fictional.legacy.refresh")

    fun record(pendingRequestId: String? = null) =
        CredentialRecord.fromPair(pair(), BASE).copy(pending_request_id = pendingRequestId)

    fun pairJson(generation: String = "7") = """{
        "access_token":"fixture-access-0","refresh_token":"$R0",
        "session_id":"$SID","refresh_generation":$generation,
        "session_expires_at":"$ABSOLUTE","idle_expires_at":"$IDLE"
    }"""
}

internal class ManualDeadlineScheduler : com.dossiermd.data.offline.DeadlineScheduler {
    private data class Slot(val due: Long, val fire: () -> Unit, var active: Boolean = true)
    private val lock = Any()
    private var now = 0L
    private val slots = mutableListOf<Slot>()
    private val scheduled = kotlinx.coroutines.flow.MutableStateFlow<List<Long>>(emptyList())
    override fun schedule(afterMillis: Long, fire: () -> Unit): com.dossiermd.data.offline.DeadlineCancellation {
        val slot = synchronized(lock) {
            Slot(now + afterMillis, fire).also {
                slots.add(it)
                scheduled.value = slots.map { current -> current.due }
            }
        }
        return com.dossiermd.data.offline.DeadlineCancellation { synchronized(lock) { slot.active = false } }
    }
    suspend fun awaitScheduled(due: Long) { scheduled.first { due in it } }
    fun advanceTo(value: Long) {
        val ready = synchronized(lock) {
            check(value >= now)
            now = value
            slots.filter { it.active && it.due <= now }.onEach { it.active = false }
        }
        ready.forEach { it.fire() }
    }
}

