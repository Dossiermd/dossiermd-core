package com.dossiermd.data.offline

import com.dossiermd.data.AppGson
import com.google.gson.JsonParser
import com.google.gson.reflect.TypeToken
import java.io.File
import javax.crypto.SecretKey
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.io.IOException

/** The one line shown wherever the queue is read while it cannot be opened. TWIN: iOS, byte-identical. */
const val QUEUE_CANNOT_OPEN_MESSAGE = "Entries waiting to be sent can't be opened on this device right now. They are kept."

/** What a form says when nothing can be saved here, because `vault.key` will never open again
 *  ([QueueOpen.KeyDamaged]). The shell's notice offers the way out. Android only. */
const val VAULT_KEY_DAMAGED_MESSAGE =
    "This entry can't be saved, because the offline copy on this device can't be opened any more. " +
        "Use the notice at the top to discard that copy, then save again. Your details are still here."

/**
 * What opening the persisted queue found. "Cannot open" is never "empty": the file is there and
 * this build cannot read it (it fails its authentication check, its JSON does not parse, an entry
 * is not a captured write, its schema is newer than [OfflineQueue.QUEUE_SCHEMA_VERSION], or the key
 * cannot be had right now). TWIN: iOS Data/Offline/OfflineQueue.swift `QueueOpen`.
 */
sealed interface QueueOpen {
    /** [unreadable] are the entries of the file this build cannot read. They are waiting too, so a
     *  file holding only those is still [Entries], with no [entries]. */
    data class Entries(
        val entries: List<OfflineQueue.PendingWrite>,
        val unreadable: List<UnreadableEntry> = emptyList(),
    ) : QueueOpen
    data object Empty : QueueOpen
    /** Nothing is waiting, but `vault.key` will never open again, so no new entry can be saved until
     *  the person discards it. Android only: on iOS the Keychain item is the vault key itself. */
    data object KeyDamaged : QueueOpen
    /** [damage] is null when the file may open later: the key cannot be had right now, or a newer
     *  build wrote it. Nothing may offer to discard it then. */
    data class CannotOpen(val damage: QueueDamage? = null) : QueueOpen
}

/** What can never be read again, and so what [OfflineQueue.discardUnreadable] may delete.
 *  TWIN: iOS `QueueDamage`, which has no [KEY]: there the Keychain item is the vault key itself. */
enum class QueueDamage {
    /** Some entries of a file that opens. */
    ENTRIES,

    /** The whole file: it fails its check under the right key, or is not a queue. */
    FILE,

    /** `vault.key` does not open under this device's key, and the file is sealed under it. */
    KEY,

    /** `vault.key` alone, with nothing waiting to be sent ([QueueOpen.KeyDamaged]). */
    KEY_ONLY,
}

/** What an entry this build cannot read still says about itself; null for what it does not.
 *  TWIN: iOS `UnreadableEntry`. */
data class UnreadableEntry(val kind: String?, val capturedAtEpochMs: Long?)

/** The sign-out confirm's line for the same state: there "They are kept." would be false. TWIN: iOS. */
const val QUEUE_CANNOT_OPEN_SIGN_OUT = "Entries waiting to be sent can't be opened on this device right now. Signing out deletes them."

/** A new entry was refused in the state [QueueOpen.KeyDamaged], which the shell's notice shows. */
class VaultKeyDamagedException(cause: Throwable) : IOException(VAULT_KEY_DAMAGED_MESSAGE, cause)

/** `queue.bin` is present and cannot be read. The file stays byte-for-byte where it is and
 *  nothing is written over it: every queue operation throws this, and each access reads again. Not a
 *  transport failure ([OfflinePolicy.isTransportFailure] is false), so nothing reads it as offline.
 *  [damage]: see [QueueOpen.CannotOpen]. */
class QueueCannotOpenException(cause: Throwable? = null, val damage: QueueDamage? = null) : IOException(QUEUE_CANNOT_OPEN_MESSAGE, cause)

/**
 * Durable FIFO of quick-log writes captured offline, stored as ONE
 * encrypted file per user (`<baseDir>/<userId>/queue.bin`) sealed via [VaultCodec] with the
 * user-scoped AAD `"offline:<userId>::queue"` — a queued write is evidence of the entry it
 * describes, so it's encrypted exactly like the snapshot and wiped with it.
 *
 * Thread-safe: one monitor guards the in-memory list + the persist, and [OfflineVault.queue]
 * hands out one shared instance per user so app-thread enqueues and the replay worker never
 * race. Every mutation persists atomically (temp + rename); an empty queue deletes the file.
 * [baseDir]/[key] are injected so `OfflineQueueTest` runs with a temp dir + software key.
 *
 * [key] is the Keystore (wrapping) key and opens only a pre-F1 v1 `queue.bin`; every persist seals
 * v2 under [dataKey], the vault data key. [OfflineVault.queue] passes its own, so the vault and its
 * queues share one VDK; a queue built standalone (tests) gets its own holder over the same
 * `vault.key`, which unwraps the same VDK ([VaultDataKey] serialises holders per directory).
 */
class OfflineQueue(
    private val baseDir: File,
    private val key: () -> SecretKey,
    private val userId: String,
    internal val dataKey: VaultDataKey = VaultDataKey(baseDir, key),
    val retryClock: RetryClock = RetryClock.SYSTEM,
) {
    /** One captured write, replayed verbatim: [method] `families/<familyId>/<pathSuffix>` with
     *  header `Idempotency-Key: <idempotencyKey>` and [bodyJson] as the JSON body. The body
     *  already carries its capture-time timestamps (measured_at/taken_at/night_of/logged_on),
     *  so a dose logged offline at 09:00 replays as 09:00, not at replay time. */
    data class PendingWrite(
        val idempotencyKey: String, // fresh UUID; matches the backend's ^[A-Za-z0-9_-]{8,64}$
        // measurement | dose | sleep | supplement_intake | workout | intimacy | food_entry |
        // meal_preset_log | checkin | stand_test | episode | journal_entry | cycle_log |
        // newborn_log | pregnancy_log
        val kind: String,
        val familyId: String,
        val pathSuffix: String, // the Retrofit path after families/<id>/, e.g. measurements | supplements/<id>/log
        val bodyJson: String,
        val capturedAtEpochMs: Long,
        val failureStatus: Int? = null,
        // POST for every create; PUT for the per-day journal upsert. Entries persisted before the
        // field existed are read back as POST by [ensureLoaded] — Gson never runs this default.
        val method: String = "POST",
        // How many drains this entry failed in while DossierMD answered another request — an
        // error its own body causes, not an outage ([recordServerFailure]). Reset by a retry. Gson
        // leaves an entry persisted before the field existed at 0, which is the right reading.
        val serverFailures: Int = 0,
        val confirmedId: String? = null,
        val acknowledgedAtEpochMs: Long? = null,
        val failureBody: String? = null,
        val notificationId: String? = null,
        val sourceDocumentId: String? = null, // encrypted local review routing; never sent to the API
        val retryBlockedReason: String? = null,
        val lastObservedAtEpochMs: Long? = null,
        // A reading whose time is this phone's clock, not one typed in. [timePutRight] is that time
        // corrected after DossierMD refused it as future ([readingTimePutRight]).
        val takenNow: Boolean = false,
        val timePutRight: String? = null,
        // The monotonic clock at the capture of a [takenNow] reading, so its age never rests on the wall clock.
        val capturedMonoMs: Long? = null,
        // Set on a log that belongs to a day rather than a moment: when that day began ([dayTimePutRight]).
        val dayStartMs: Long? = null,
    ) {
        /** What is sent: [bodyJson], with the time put right once it was. Every send uses this one. */
        val sentBodyJson: String get() = if (timePutRight == null) bodyJson
            else JsonParser.parseString(bodyJson).asJsonObject.apply { addProperty("measured_at", timePutRight) }.toString()

        /**
         * Whether this row is still in the drain and WILL be sent. The queue's own definition of
         * the rule, so a caller never has to infer it from [failureStatus].
         *
         * Readers OUTSIDE the queue depend on this meaning — notably the journal and cycle day
         * editors, which hold a second save of a day while an earlier one will still be sent. A
         * row that will never send must not hold the day for ever, so a new
         * non-replaying state (an expiry sweep, a max-retry park) MUST be expressed here rather
         * than left to `failureStatus == null` by accident. Refusals, acknowledgements and
         * clock/age parks all stop replay. TWIN: iOS Data/Offline/OfflineQueue.swift.
         */
        val willReplay: Boolean get() = failureStatus == null && confirmedId == null && retryBlockedReason == null
    }

    companion object {
        /** How far two clocks may differ and still tell the same story. TWIN: iOS CLOCK_AGREEMENT_MS. */
        internal const val CLOCK_AGREEMENT_MS = 60_000L
        /** The year 10000: a later stamp is not a time anyone captured something. TWIN: iOS UnreadableEntry. */
        private const val LATEST_SHOWN_MS = 253_402_300_800_000L

        /** The persisted shape `{"schema_version": 1, "entries": [...]}`. A bare array is the unversioned shape
         *  written before this existed and still reads. A version above this one is a newer
         *  build's queue: cannot open, never rewritten. Bump it when the shape changes and migrate
         *  the older versions in [decode]. */
        const val QUEUE_SCHEMA_VERSION = 1

        /** Far longer than the Undo window: a hold nobody ended is over after this, so none lasts for ever. */
        private const val HOLD_MS = 60_000L
        private val REQUIRED_FIELDS = listOf("idempotencyKey", "kind", "familyId", "pathSuffix", "bodyJson")
    }

    private val gson = AppGson
    private val lock = Any()
    internal val sendMutex = kotlinx.coroutines.sync.Mutex()
    private var valid = true
    private val changes = MutableStateFlow(0L)
    /** Invalidates read-only queue projections after a durable enqueue or replay removal. */
    val revision = changes.asStateFlow()
    private var loaded = false
    /** Entries of the file that are not captured writes this build can read. Kept raw and written
     *  back after the readable ones at every persist: one bad entry never discards the others, and
     *  is never discarded itself. Guarded by [lock]. */
    private val undecodable = mutableListOf<com.google.gson.JsonElement>()
    private val entries = mutableListOf<PendingWrite>()
    // Confirmation handoff for mounted projections. Disk is retired only after the vault has
    // the row; memory survives conflated revision ticks until the normal plaintext-cache forget.
    private data class AgeAnchor(val age: Long, val wall: Long, val mono: Long)
    private val ageAnchors = mutableMapOf<String, AgeAnchor>()
    /** Readings this process stamped, so its monotonic clock has run ever since. TWIN: iOS stampedHere. */
    private val stampedHere = mutableSetOf<String>()
    private val receipts = LinkedHashMap<String, PendingWrite>()
    /** Ticked doses whose Undo window is still open ([holdNow]): key to when the hold ends by itself,
     *  on the monotonic clock. In memory only, so after the process dies nothing is held and the next
     *  drain sends the dose. Survives [forget]: a lock does not close the window. */
    private val holds = HashMap<String, Long>()
    @Volatile private var unreconciledKeys: Set<String> = emptySet()
    @Volatile private var opened: List<PendingWrite>? = null

    private val file: File get() = File(File(baseDir, safeSegment(userId)), "queue.bin")

    private fun aad(): ByteArray = VaultCodec.aad(userId, "", "queue")

    // Load-once under the monitor. Three outcomes, never fewer (audit: "cannot open" used to read
    // as "empty", and the next enqueue sealed `[new]` over the unsent entries):
    //  - no file: empty.
    //  - a file this build cannot read (a malformed frame, an unknown framing version, a failed GCM
    //    check, JSON that is not a queue, a schema newer than this build), or a key that cannot be
    //    had (a `vault.key` that does not open, a device key that cannot be read):
    //    [QueueCannotOpenException]. The file is kept as it is; nothing here writes or deletes it,
    //    and the NEXT call reads again. It names the damage only when no later read can succeed.
    //  - any other Keystore, cipher or read error propagates as itself; the next call reads again.
    // One bad ENTRY does not fail the file: see [undecodable].
    private fun ensureLoaded() {
        if (loaded) { retireAcknowledged(); return }
        val target = file
        if (!target.exists()) { loaded = true; publishMemory(); return }
        val blob = target.readBytes()
        // A v1 file (written before F1) opens under the Keystore key and is re-sealed v2 at the next
        // mutation. A read never mints the vault data key: none minted now could open this file.
        val plain = try {
            VaultCodec.open(blob, aad(), key) { dataKey.get(mintIfAbsent = false) }
        } catch (error: VaultKeyCannotOpenException) {
            throw QueueCannotOpenException(error, if (error.newer) null else QueueDamage.KEY)
        } catch (error: VaultKeyAbsentException) {
            throw QueueCannotOpenException(error, QueueDamage.FILE)
        } catch (error: DeviceKeyUnavailableException) {
            throw QueueCannotOpenException(error)
        }
        if (plain == null) {
            throw QueueCannotOpenException(damage = if (VaultCodec.isNewer(blob, VaultCodec.VERSION)) null else QueueDamage.FILE)
        }
        val (read, raw) = try {
            decode(String(plain, Charsets.UTF_8))
        } catch (newer: NewerQueueSchemaException) {
            throw QueueCannotOpenException(newer)
        } catch (error: Exception) {
            throw QueueCannotOpenException(error, QueueDamage.FILE)
        }
        loaded = true
        entries.addAll(read)
        undecodable.addAll(raw)
        entries.forEach(::observeAge)
        publishMemory()
        retireAcknowledged()
    }

    /** The entries of one decrypted queue file, and those of its elements that are not captured
     *  writes (kept raw). Throws when the document itself is not a queue this build knows. */
    private fun decode(text: String): Pair<List<PendingWrite>, List<com.google.gson.JsonElement>> {
        val root = JsonParser.parseString(text)
        val array = if (root.isJsonArray) root.asJsonArray else {
            val version = root.asJsonObject["schema_version"].asJsonPrimitive.takeIf { it.isNumber }?.asDouble
            if (version != null && version > QUEUE_SCHEMA_VERSION) throw NewerQueueSchemaException()
            check(version != null && version >= 1) { "queue schema $version" }
            root.asJsonObject.getAsJsonArray("entries")
        }
        val read = mutableListOf<PendingWrite>()
        val raw = mutableListOf<com.google.gson.JsonElement>()
        for (element in array) {
            val entry = runCatching {
                val obj = element.deepCopy().asJsonObject
                for (name in REQUIRED_FIELDS) check(obj[name].asJsonPrimitive.isString) { "queue entry without $name" }
                // Normalize only age metadata. One old/malformed age must not erase the queue.
                fun validAge(name: String): Boolean {
                    val value = obj[name] ?: return false
                    return value.isJsonPrimitive && value.asJsonPrimitive.isNumber && value.asString.toLongOrNull() != null
                }
                if (!validAge("capturedAtEpochMs")) obj.addProperty("capturedAtEpochMs", 0L)
                if (obj.has("lastObservedAtEpochMs") && !obj["lastObservedAtEpochMs"].isJsonNull && !validAge("lastObservedAtEpochMs"))
                    obj.addProperty("lastObservedAtEpochMs", 0L)
                // Gson builds data classes without running their constructors, so a key the file
                // predates stays null despite the Kotlin default. Supply `method` for legacy entries
                // here, at the one place they are read, so a replay never dispatches on null.
                if (!obj.has("method") || obj["method"].isJsonNull) obj.addProperty("method", "POST")
                gson.fromJson(obj, PendingWrite::class.java)
            }.getOrNull()
            if (entry != null) read += entry else raw += element
        }
        return read to raw
    }

    private class NewerQueueSchemaException : IllegalStateException("a newer build wrote this queue")

    private fun describe(element: com.google.gson.JsonElement): UnreadableEntry {
        val obj = element as? com.google.gson.JsonObject ?: return UnreadableEntry(null, null)
        fun primitive(name: String) = obj[name] as? com.google.gson.JsonPrimitive
        return UnreadableEntry(
            kind = primitive("kind")?.takeIf { it.isString }?.asString?.takeIf { it.isNotBlank() },
            capturedAtEpochMs = primitive("capturedAtEpochMs")?.takeIf { it.isNumber }?.asString?.toLongOrNull()?.takeIf { it in 1 until LATEST_SHOWN_MS },
        )
    }

    private fun persist(next: List<PendingWrite>) {
        if (!valid) throw IOException("This offline queue is no longer active")
        if (next.isEmpty() && undecodable.isEmpty()) {
            if (file.exists() && !file.delete()) throw IOException("Could not remove saved offline entry")
            return
        }
        val document = com.google.gson.JsonObject().apply {
            addProperty("schema_version", QUEUE_SCHEMA_VERSION)
            add("entries", gson.toJsonTree(next).asJsonArray.also { all -> undecodable.forEach(all::add) })
        }
        val blob = VaultCodec.seal(dataKey.get(), document.toString().toByteArray(Charsets.UTF_8), aad())
        file.parentFile?.mkdirs()
        val tmp = File(file.parentFile, file.name + ".tmp")
        java.io.FileOutputStream(tmp).use { it.write(blob); it.fd.sync() }
        if (!tmp.renameTo(file)) throw IOException("Could not replace saved offline queue")
    }

    /** TWIN: iOS retireAcknowledged. Lazy expiry on queue access/open, never on a render. */
    private fun retireAcknowledged() {
        val cutoff = retryClock.wallMs() - 30L * 86_400_000
        fun expired(write: PendingWrite) = write.confirmedId != null &&
            (write.acknowledgedAtEpochMs ?: write.capturedAtEpochMs) <= cutoff
        val next = entries.filterNot(::expired)
        if (next.size != entries.size) publish(next)
        if (receipts.values.any(::expired)) {
            receipts.entries.removeAll { expired(it.value) }
            publishMemory()
        }
    }

    private fun publishMemory() {
        val shown = entries.filterNot(::isHeld)
        unreconciledKeys = shown.map { it.idempotencyKey }.toSet()
        opened = (receipts + shown.associateBy { it.idempotencyKey }).values.toList()
    }

    private fun isHeld(write: PendingWrite): Boolean {
        val until = holds[write.idempotencyKey] ?: return false
        return retryClock.monotonicMs() in 0 until until
    }

    private fun publish(next: List<PendingWrite>, confirmed: List<PendingWrite> = emptyList()) {
        persist(next)
        entries.clear(); entries.addAll(next)
        holds.keys.retainAll(next.map { it.idempotencyKey }.toSet())
        confirmed.forEach { receipts[it.idempotencyKey] = it }
        publishMemory()
        changes.value++
    }

    /** Called synchronously before vault wipe/scope change; stale writers cannot recreate files. */
    fun invalidate() = synchronized(lock) {
        valid = false; undecodable.clear(); entries.clear(); receipts.clear(); ageAnchors.clear(); holds.clear(); loaded = true; publishMemory(); changes.value++
    }

    /** Drop the decrypted pending writes held in memory, leaving the encrypted file untouched.
     *
     *  A queued body IS the medical entry — a reading, a dose, a journal day — so it belongs to
     *  the same memory-only-until-lock rule as the vault's read cache
     *  ([OfflineVault.forgetOpened]) and the tokens ([com.dossiermd.data.TokenStore.clearMemory]):
     *  once the app locks, nothing decrypted may still be resident. Unlike [invalidate] the queue
     *  stays usable — `loaded` goes back to false, so the next call re-reads the file under the
     *  device key. No revision bump: nothing about the queue's CONTENT changed. The VDK goes too
     *  (the vault's own when it handed this queue out — [OfflineVault.forgetOpened] drops it anyway),
     *  so the re-read really does go back to the device key. */
    fun forget() = synchronized(lock) {
        // An invalidated queue must not be able to re-read a file it has already disowned.
        if (valid) { entries.clear(); receipts.clear(); ageAnchors.clear(); undecodable.clear(); loaded = false; opened = null; unreconciledKeys = emptySet() }
        dataKey.drop()
    }

    /** Durably capture [entry], or re-arm the one already under its key.
     *
     *  Blocking — it re-seals the whole queue and fsyncs it — so never call it on the main thread.
     *  **Do not make it hop itself.** `DossierMDRepository.quickLog` reaches it from coroutines that
     *  are ALREADY CANCELLED (the composition that launched the write was disposed mid-flight), and
     *  a `withContext` in here would throw on entry and lose exactly the write that call exists to
     *  save. Wrap the CALL SITE instead: `withContext(Dispatchers.IO)` as the Compose screens do, or
     *  `withContext(NonCancellable + Dispatchers.IO)` where the caller may already be cancelled, as
     *  `quickLog` does. */
    suspend fun enqueue(entry: PendingWrite) = enqueueNow(entry)

    /** Synchronous core so the vault publication boundary covers the entire durable enqueue.
     *  [replaceRefused]: a keyed form runner corrects a capture the server REFUSED under the same
     *  key. A refusal commits no server receipt for the key (the reservation rolls back with the
     *  refused request), so the corrected body replaces the parked one and sends once. Only an
     *  unconfirmed, unblocked refusal of the same route is replaced; anything else still throws.
     *  [replaces]: the key of an unsent entry this one takes the place of, in one write. The caller
     *  holds [sendMutex], so that entry is not on its way; [UnsentEntryGone] when it no longer waits.
     *  TWIN: iOS OfflineQueue.enqueueNow(replaceRefused:replaces:). */
    internal fun enqueueNow(write: PendingWrite, replaceRefused: Boolean = false, replaces: String? = null) = synchronized(lock) {
        if (!valid) throw IOException("This offline queue is no longer active")
        ensureLoaded()
        val entry = stampCapture(write)
        val refused = if (replaceRefused) entries.firstOrNull { it.idempotencyKey == entry.idempotencyKey } else null
        if (refused != null && refused.failureStatus != null && refused.confirmedId == null && refused.retryBlockedReason == null &&
            refused.familyId == entry.familyId && refused.kind == entry.kind && refused.pathSuffix == entry.pathSuffix &&
            refused.method == entry.method && refused.bodyJson != entry.bodyJson) {
            // Corrected later, the reading was still captured when the refused one was.
            publish(entries.map { if (it.idempotencyKey == entry.idempotencyKey) entry.copy(capturedMonoMs = it.capturedMonoMs) else it })
            ageAnchors.remove(entry.idempotencyKey)
            observeAge(entry)
            return@synchronized
        }
        val existing = entries.firstOrNull { it.idempotencyKey == entry.idempotencyKey } ?: receipts[entry.idempotencyKey]
        if (existing != null) {
            require(existing.copy(retryBlockedReason = null, lastObservedAtEpochMs = null, failureStatus = null, failureBody = null, serverFailures = 0, confirmedId = null, acknowledgedAtEpochMs = null, capturedAtEpochMs = entry.capturedAtEpochMs, takenNow = entry.takenNow, timePutRight = null, capturedMonoMs = entry.capturedMonoMs, dayStartMs = entry.dayStartMs) == entry.copy(retryBlockedReason = null, lastObservedAtEpochMs = null, failureStatus = null, failureBody = null, serverFailures = 0, confirmedId = null, acknowledgedAtEpochMs = null)) { "Retry key belongs to a different captured write" }
            // Re-enqueueing a key that is already here is the "save it again" path: the workout
            // editor keeps ONE submissionKey for the life of a capture, so a REFUSED entry comes
            // back through here. Clearing `failureStatus` is what makes the receipt the caller is
            // about to show ("it will send when you're back online") true — `peek` skips a failed
            // entry, so a plain no-op left the row parked as "Needs review" for ever while the UI
            // promised a send that nothing would ever attempt. The capture stamp is deliberately
            // NOT refreshed: it is provenance (see [PendingWrite]), and re-saving the same body
            // under the same key does not move when it was captured.
            if (existing.failureStatus != null && existing.retryBlockedReason == null && existing.confirmedId == null) {
                publish(entries.map { if (it.idempotencyKey == entry.idempotencyKey) it.copy(failureStatus = null, failureBody = null, serverFailures = 0) else it })
            }
            // The Undo window closed and the dose is being saved for good: it may be sent now.
            if (holds.remove(entry.idempotencyKey) != null) { publishMemory(); changes.value++ }
        } else if (replaces != null) {
            if (entries.none { it.idempotencyKey == replaces && it.willReplay }) throw UnsentEntryGone()
            publish(entries.map { if (it.idempotencyKey == replaces) entry else it })
            ageAnchors.remove(replaces)
            observeAge(entry)
        } else {
            try { publish(entries + entry) } catch (error: VaultKeyCannotOpenException) {
                if (!onlyKeyDamaged()) throw error
                changes.value++ // The shell reads again and offers the way out ([QueueOpen.KeyDamaged]).
                throw VaultKeyDamagedException(error)
            }
            observeAge(entry)
        }
    }

    /**
     * Put [ticked] doses on disk while their Undo window is open, in one write. Until [enqueueNow]
     * saves the same key for good, [discardHeld] undoes it, or [HOLD_MS] passes, they are not sent and
     * no reader sees them but [open], which sign-out asks what it would delete. A key that is already
     * here is left as it is. Blocking, like [enqueue]. TWIN: iOS OfflineQueue.holdNow.
     */
    internal fun holdNow(ticked: List<PendingWrite>) = synchronized(lock) {
        if (!valid) throw IOException("This offline queue is no longer active")
        ensureLoaded()
        val now = retryClock.monotonicMs()
        if (now < 0) throw IOException("No clock to hold an entry by")
        val fresh = ticked.filter { new -> new.idempotencyKey !in receipts && entries.none { it.idempotencyKey == new.idempotencyKey } }
        fresh.forEach { holds[it.idempotencyKey] = now + HOLD_MS }
        try { publish(entries + fresh) } catch (error: Exception) {
            fresh.forEach { holds.remove(it.idempotencyKey) }
            throw error
        }
        fresh.forEach(::observeAge)
    }

    /** Undo: remove held entries. False when one may still be sent: it is no longer held, or the file
     *  could not be rewritten. Blocking, like [enqueue]. TWIN: iOS OfflineQueue.discardHeld. */
    internal fun discardHeld(keys: Set<String>): Boolean = synchronized(lock) {
        ensureLoaded()
        if (entries.any { it.idempotencyKey in keys && !isHeld(it) }) return@synchronized false
        val next = entries.filterNot { it.idempotencyKey in keys }
        try { publish(next); true } catch (_: Exception) {
            // Gone from memory all the same, and the next save drops it from the file. Until then a
            // reopened queue reads it back, which is why the person is told it may still be saved.
            entries.clear(); entries.addAll(next); publishMemory(); changes.value++
            false
        }
    }

    /** The held dose's own save never reached this queue: end the hold, so a drain sends it like any
     *  other entry. False when none of [keys] was held. TWIN: iOS OfflineQueue.releaseHeld. */
    internal fun releaseHeld(keys: Set<String>): Boolean = synchronized(lock) {
        val released = holds.keys.removeAll(keys)
        if (released) { if (loaded) publishMemory(); changes.value++ }
        released
    }

    /** Note the monotonic time of a [PendingWrite.takenNow] reading captured just now. TWIN: iOS stampCapture. */
    private fun stampCapture(entry: PendingWrite): PendingWrite {
        val age = retryClock.wallMs() - entry.capturedAtEpochMs
        val mono = retryClock.monotonicMs()
        if (!entry.takenNow || mono < 0 || age !in 0..CLOCK_AGREEMENT_MS) return entry
        if (entries.none { it.idempotencyKey == entry.idempotencyKey }) stampedHere.add(entry.idempotencyKey)
        return entry.copy(capturedMonoMs = mono - age)
    }

    /** How old [entry] was when it was sent ([prepareForSend]), or null when that can't be shown. The
     *  monotonic clock starts again when the phone does, so after an app restart it counts only while
     *  the wall clock agrees. An answer read long after the send (the app was suspended) shows nothing:
     *  its `Date` may be from either end of the wait. TWIN: iOS provenAge. */
    private fun provenAge(entry: PendingWrite): Long? {
        val mono = retryClock.monotonicMs()
        val captured = entry.capturedMonoMs ?: return null
        val sent = ageAnchors[entry.idempotencyKey]?.mono ?: return null
        val age = sent - captured
        if (sent < 0 || age < 0 || mono - sent !in 0..CLOCK_AGREEMENT_MS) return null
        val agrees = kotlin.math.abs(retryClock.wallMs() - entry.capturedAtEpochMs - (mono - captured)) <= CLOCK_AGREEMENT_MS
        return age.takeIf { agrees || entry.idempotencyKey in stampedHere }
    }

    // TWIN: iOS observeAge. Count the first lease/offline wait, never renew an existing origin.
    private fun observeAge(entry: PendingWrite) {
        if (ageAnchors.containsKey(entry.idempotencyKey) || entry.confirmedId != null || entry.retryBlockedReason != null) return
        val now = retryClock.wallMs()
        ageAnchors[entry.idempotencyKey] = if (OfflinePolicy.retryBlockReason(entry.capturedAtEpochMs, entry.lastObservedAtEpochMs, now) == "clock")
            AgeAnchor(0, now, -1) else AgeAnchor(maxOf(now - entry.capturedAtEpochMs, 0), now, retryClock.monotonicMs())
    }

    /** TWIN: iOS prepareForSend. Call under the sender lease immediately before HTTP.
     * Persistence failure throws before dispatch; a parked capture can never be re-armed. */
    suspend fun prepareForSend(idempotencyKey: String, nowEpochMs: Long): PendingWrite? = synchronized(lock) {
        if (!valid) throw IOException("This offline queue is no longer active")
        ensureLoaded()
        val entry = entries.firstOrNull { it.idempotencyKey == idempotencyKey && it.willReplay && !isHeld(it) }
            ?: return@synchronized null
        val mono = retryClock.monotonicMs()
        val anchor = ageAnchors[idempotencyKey]
        val elapsed = if (mono < 0 || (anchor != null && (anchor.mono < 0 || mono < anchor.mono || nowEpochMs < anchor.wall - OfflinePolicy.CLOCK_STEP_BACK_MS))) -1L
            else anchor?.let { if (mono - it.mono > Long.MAX_VALUE - it.age) -1L else it.age + (mono - it.mono) }
        val reason = OfflinePolicy.retryBlockReason(entry.capturedAtEpochMs, entry.lastObservedAtEpochMs, nowEpochMs, elapsed)
        val next = entry.copy(retryBlockedReason = reason,
            lastObservedAtEpochMs = maxOf(entry.lastObservedAtEpochMs ?: entry.capturedAtEpochMs, nowEpochMs))
        if (next != entry) publish(entries.map { if (it.idempotencyKey == idempotencyKey) next else it })
        if (reason != null) return@synchronized null
        ageAnchors[idempotencyKey] = AgeAnchor(maxOf(nowEpochMs - entry.capturedAtEpochMs, elapsed ?: 0), nowEpochMs, mono)
        next
    }

    /** DossierMD refused this reading's time as future: keep the time put right, so that every later
     *  send carries the same one. Null, and nothing changes, when it can't be ([readingTimePutRight], [dayTimePutRight]).
     *  TWIN: iOS putTimeRight. */
    internal suspend fun putTimeRight(idempotencyKey: String, serverMs: Long): PendingWrite? = synchronized(lock) {
        if (!valid) throw IOException("This offline queue is no longer active")
        ensureLoaded()
        val entry = entries.firstOrNull { it.idempotencyKey == idempotencyKey && it.willReplay } ?: return@synchronized null
        val next = entry.copy(timePutRight = dayTimePutRight(entry, serverMs) ?: readingTimePutRight(entry, provenAge(entry), serverMs) ?: return@synchronized null)
        publish(entries.map { if (it.idempotencyKey == idempotencyKey) next else it })
        next
    }

    suspend fun peek(familyId: String? = null): PendingWrite? = synchronized(lock) {
        ensureLoaded()
        entries.firstOrNull { it.willReplay && !isHeld(it) && (familyId == null || it.familyId == familyId) }
    }

    suspend fun removeFirst(): PendingWrite? = synchronized(lock) {
        ensureLoaded()
        val removed = entries.firstOrNull()
        if (removed != null) publish(entries.drop(1))
        removed
    }

    suspend fun remove(idempotencyKey: String) = synchronized(lock) {
        ensureLoaded()
        publish(entries.filterNot { it.idempotencyKey == idempotencyKey })
    }

    /** Keep the capture's identity until the matching row is in the vault. */
    suspend fun acknowledge(idempotencyKey: String, confirmedId: String) = synchronized(lock) {
        ensureLoaded()
        val confirmed = entries.firstOrNull { it.idempotencyKey == idempotencyKey }?.copy(confirmedId = confirmedId, acknowledgedAtEpochMs = retryClock.wallMs())
        if (confirmed != null && (confirmed.kind !in VAULTED_CAPTURE_KINDS)) {
            // Non-vaulted data has only a mounted read handoff. Vaulted content stays durable
            // until a published dataset represents it, even when its follow-up GET fails.
            publish(entries.filterNot { it.idempotencyKey == idempotencyKey }, listOf(confirmed))
        } else publish(entries.map { if (it.idempotencyKey == idempotencyKey) it.copy(confirmedId = confirmedId, acknowledgedAtEpochMs = it.acknowledgedAtEpochMs ?: retryClock.wallMs()) else it })
    }

    /** [readSentAtEpochMs]: when the read behind [savedIds] was sent. A capture confirmed before that,
     *  whose row the read does not hold, was deleted since or belongs to a day outside it. */
    suspend fun reconcile(kind: String, familyId: String, savedIds: Set<String>, readSentAtEpochMs: Long? = null,
        matchesRead: (PendingWrite) -> Boolean = { true }) = synchronized(lock) {
        ensureLoaded()
        fun answered(write: PendingWrite): Boolean = if (write.confirmedId in savedIds) matchesRead(write)
            else write.confirmedId != null && readSentAtEpochMs != null && (write.acknowledgedAtEpochMs ?: Long.MAX_VALUE) < readSentAtEpochMs
        val next = entries.filterNot { it.kind == kind && it.familyId == familyId && answered(it) }
        if (next.size != entries.size) {
            val confirmed = entries.filter { it !in next }
            publish(next, confirmed)
        }
    }

    /** The row [confirmedId] was deleted, so its receipt must not add it back to a saved copy.
     *  TWIN: iOS OfflineQueue.forgetDeleted. */
    suspend fun forgetDeleted(familyId: String, confirmedId: String) = synchronized(lock) {
        ensureLoaded()
        fun deleted(write: PendingWrite) = write.familyId == familyId && write.confirmedId == confirmedId
        receipts.values.removeAll(::deleted)
        if (entries.any(::deleted)) publish(entries.filterNot(::deleted)) else { publishMemory(); changes.value++ }
    }

    /** Call only after the fetched JSON is durably published under the same owner. */
    internal suspend fun reconcileSnapshot(kind: String, familyId: String, json: String) {
        if (kind == "food_entry" || kind == "meal_preset_log") {
            val food = foodSnapshot(json) ?: return
            return reconcile(kind, familyId, food.rows.map { it.id }.toSet(), food.fetched_at)
        }
        val rows = JsonParser.parseString(if (kind == "supplement_intake") intakeRowsJson(json) else json).asJsonArray
        val ids = rows.mapNotNull { it.asJsonObject["id"]?.asString }.toSet()
        val writes = projectionSnapshot()
        val journal = if (kind == "journal_entry") rows.map { gson.fromJson(it, com.dossiermd.data.JournalEntryOut::class.java) } else emptyList()
        reconcile(kind, familyId, ids) { kind != "journal_entry" || journalCaptureMatchesRead(it, journal, writes) }
    }

    /** Park ([status]) or release (null — "Retry sync") an entry. Either way its 5xx count starts
     *  again: a retried entry earns a fresh set of strikes before [recordServerFailure] parks it. */
    suspend fun setFailure(idempotencyKey: String, status: Int?, failureBody: String? = null) = synchronized(lock) {
        ensureLoaded()
        val next = entries.map { if (it.idempotencyKey == idempotencyKey) it.copy(failureStatus = status, failureBody = failureBody, serverFailures = 0) else it }
        try { publish(next) } catch (error: Exception) {
            // TWIN: iOS setFailure. Never automatically resend a known refusal while its
            // receipt cannot be sealed. Keep the durable body; the sender retries publication.
            if (status != null) { entries.clear(); entries.addAll(next); publishMemory(); changes.value++ }
            throw error
        }
    }

    /**
     * Count one failure this entry got in a drain where DossierMD then answered another request — so
     * the server was up, and failing THIS body (a regression that 500s one metric, a route the proxy
     * times out on). At [limit] the entry is parked as "Needs review" with that [status], through
     * [PendingWrite.failureStatus] like a refusal: kept, shown, retryable, and no longer sent. Until
     * then it stays in the drain. Returns true when this strike parked it.
     */
    suspend fun recordServerFailure(idempotencyKey: String, status: Int, limit: Int): Boolean = synchronized(lock) {
        ensureLoaded()
        val current = entries.firstOrNull { it.idempotencyKey == idempotencyKey && it.willReplay }
            ?: return@synchronized false
        val strikes = current.serverFailures + 1
        val parked = strikes >= limit
        publish(entries.map {
            if (it.idempotencyKey == idempotencyKey) it.copy(serverFailures = strikes, failureStatus = if (parked) status else null) else it
        })
        parked
    }

    /** What the persisted queue holds, without throwing: entries still to resolve (the ones this
     *  build cannot read among them), provably nothing, or [QueueOpen.CannotOpen] for every way it
     *  could not be read (kept, never "empty"). */
    fun open(): QueueOpen = synchronized(lock) {
        try {
            ensureLoaded()
            val live = entries.filter { it.confirmedId == null }
            if (live.isNotEmpty() || undecodable.isNotEmpty()) QueueOpen.Entries(live, undecodable.map(::describe))
            else if (onlyKeyDamaged()) QueueOpen.KeyDamaged
            else QueueOpen.Empty
        } catch (error: QueueCannotOpenException) {
            QueueOpen.CannotOpen(error.damage)
        } catch (_: Exception) {
            QueueOpen.CannotOpen()
        }
    }

    /** Nothing is waiting and `vault.key` will never open again. A key store that did not answer, a
     *  newer build's key and an absent key are not damage. Call under [lock], once loaded. */
    private fun onlyKeyDamaged(): Boolean {
        if (entries.isNotEmpty() || undecodable.isNotEmpty() || file.exists()) return false
        return try { dataKey.get(mintIfAbsent = false); false }
        catch (error: VaultKeyCannotOpenException) { !error.newer }
        catch (_: Exception) { false }
    }

    /**
     * Delete what can never be read, after the person confirmed it for [shown], the damage they were
     * told about. Looks again first, under the lock: when that exact damage is no longer what is
     * there (the key reads again, the queue was wiped or handed over), it changes nothing and answers
     * false. Every entry that can be read stays queued as it is. Nothing calls this on its own.
     *
     * For [QueueDamage.KEY] the dead `vault.key` goes first: interrupted after it, the file is
     * [QueueDamage.FILE] and can still be discarded. Blocking, like [enqueue]: wrap the call site.
     * TWIN: iOS OfflineQueue.discardUnreadable.
     */
    fun discardUnreadable(shown: QueueDamage): Boolean = synchronized(lock) {
        if (!valid) return false
        try {
            // The unwrapped key goes too, so the check below is made afresh.
            if (!loaded) dataKey.drop()
            val found = try {
                ensureLoaded()
                if (undecodable.isNotEmpty()) QueueDamage.ENTRIES else if (onlyKeyDamaged()) QueueDamage.KEY_ONLY else null
            } catch (error: QueueCannotOpenException) {
                error.damage
            }
            if (found != shown) return false
            if (shown == QueueDamage.ENTRIES) {
                val raw = undecodable.toList()
                undecodable.clear()
                try { publish(entries.toList()) } catch (error: Exception) { undecodable.addAll(raw); throw error }
                return true
            }
            if (shown == QueueDamage.KEY_ONLY) return dataKey.deleteIfUnreadable()
            if (shown == QueueDamage.KEY && !dataKey.deleteIfUnreadable()) return false
            if (!file.delete()) throw IOException("Could not remove the unreadable queue")
            true
        } finally {
            changes.value++ // Whatever happened, the screen reads again: part of the damage may have changed.
        }
    }

    /** A detached read-only view; observing the queue never consumes a replayable write. */
    suspend fun snapshot(): List<PendingWrite> = synchronized(lock) {
        ensureLoaded()
        entries.filter { it.confirmedId == null && !isHeld(it) }
    }

    /** Already-open memory only: mounted reads must see captures before a delayed observer. */
    /** TWIN: Swift awaitingHistory. Shell status retires after authoritative dataset handoff. */
    fun awaitingHistory(key: String): Boolean = key in unreconciledKeys

    fun openedProjection(): List<PendingWrite>? = opened

    suspend fun projectionSnapshot(): List<PendingWrite> = synchronized(lock) {
        ensureLoaded()
        (receipts + entries.filterNot(::isHeld).associateBy { it.idempotencyKey }).values.toList()
    }

    suspend fun size(): Int = synchronized(lock) {
        ensureLoaded()
        entries.count { it.confirmedId == null && !isHeld(it) }
    }
}
