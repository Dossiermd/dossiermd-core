package com.dossiermd.data.offline

import com.dossiermd.DevLog
import com.dossiermd.data.AppGson
import com.google.gson.JsonParser
import java.security.MessageDigest
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.SecretKey
import org.json.JSONObject

/** "Sign in again" could not keep a workout or route; the session is still open, with it in place. */
class UnsentWorkNotKeptException(cause: Throwable? = null) : java.io.IOException("Unsent work could not be kept", cause)

/** Dataset names the vault snapshots — one encrypted file each.
 *  Shared by the refresher ([VaultSync]) and the read fallback ([OfflineFallbackApi]); the
 *  name is part of each blob's AAD, so renaming one orphans (safely) its old file. */
object VaultDatasets {
    const val ME = "me"
    const val FEATURE_FLAGS = "feature_flags_v2"
    const val MEMBERS = "members"
    const val RECORDS = "records"
    const val SUPPLEMENTS = "supplements"
    const val SUPPLEMENT_INTAKES = "supplement_intakes"
    const val MEASUREMENTS = "measurements"
    const val EVENTS = "events"
    const val DOSES = "doses"
    const val SLEEP_ENTRIES = "sleep_entries"
    const val NOTIFICATIONS = "notifications"
    // Daily-tracker lists, so their logging screens open offline WITH their history and can
    // merge queued rows in place. Bounded windows live in VaultSync.
    const val JOURNAL_ENTRIES = "journal_entries"
    const val CYCLE_LOGS = "cycle_logs"
    const val NEWBORN_LOGS = "newborn_logs"
    const val EPISODES = "episodes"
    const val PREGNANCIES = "pregnancies"
    const val PREGNANCY_LOGS = "pregnancy_logs"
    const val DAILY_CHECKINS = "daily_checkins"
    const val STAND_TESTS = "stand_tests"
    const val FOOD_ENTRIES = "food_entries"
    const val CARE_PROVIDERS = "care_providers"
    const val CONDITION_PACK_CATALOG = "condition_pack_catalog"
    const val RECORD_EXPLANATIONS = "record_explanations"
    // Which of these copies left private entries out ([com.dossiermd.ui.PrivateOmitted]).
    const val PRIVATE_OMITTED = "private_omitted"
    // Whom no saved copy may show ([RefusedPeople]).
    const val REFUSED_PEOPLE = "refused_people"

    // DIY hubs: one file per person's list / per layout / per hub and preset window. Distinct
    // prefixes so no id can make one name collide with another; ids pass through [safeSegment]
    // because the dataset name is also the file name.
    fun hubList(memberId: String): String = "hub_list_" + safeSegment(memberId)
    fun hubLayout(hubId: String): String = "hub_layout_" + safeSegment(hubId)
    fun hubData(hubId: String, windowKey: String): String = "hub_data_" + safeSegment(hubId) + "_" + safeSegment(windowKey)
    // TWIN: iOS VaultDatasets.hubAccess — encrypted, per-reader/family/person quarantine.
    fun hubAccess(memberId: String): String = "hub_access_" + safeSegment(memberId)

    // Unsaved journal words for one person and day; the login is the vault's directory. Written only
    // on this device, never fetched. TWIN: iOS VaultDatasets.journalDraft ↔ web `draftKey`.
    fun journalDraft(memberId: String, day: String): String = "journal_draft_" + safeSegment(memberId) + "_" + safeSegment(day)

    // What the phone still holds unsaved when a session expires ([OfflineVault.unsentWork]); written
    // by the hold, given back and removed at the same user's next sign-in, never fetched. iOS has no
    // route recorder and moves its draft file instead (OfflineVault.swift `keepUnsentWork`).
    const val WORKOUT_DRAFT = "workout_draft"
    const val PENDING_TRACK = "pending_track"

    /** The copies that hold people or what is recorded about them, by name and by name prefix.
     *  TWIN: iOS VaultDatasets.OF_PEOPLE. */
    val OF_PEOPLE = setOf(
        MEMBERS, RECORDS, SUPPLEMENTS, SUPPLEMENT_INTAKES, MEASUREMENTS, EVENTS, DOSES, SLEEP_ENTRIES, NOTIFICATIONS,
        JOURNAL_ENTRIES, CYCLE_LOGS, NEWBORN_LOGS, EPISODES, PREGNANCIES, PREGNANCY_LOGS, DAILY_CHECKINS, STAND_TESTS,
        FOOD_ENTRIES, CARE_PROVIDERS,
    )
    val OF_PEOPLE_PREFIXES = listOf("hub_list_", "hub_layout_", "hub_data_", SUMMARY_SNAPSHOT_PREFIX)

    /** Stands in for a family: these two belong to the person, whichever family they open next. */
    const val UNSENT_WORK = "unsent_work"
}

/** DossierMD could not be reached, and the copy saved on this device is there but cannot be opened.
 *  Still "unreachable" to [OfflinePolicy.isTransportFailure]. TWIN: iOS `SavedCopyUnreadableError`. */
class SavedCopyUnreadableException : java.io.IOException("The copy saved on this device can't be opened")

/** What [OfflineVault.open] found. TWIN: iOS `SavedFile`. */
sealed interface SavedFile {
    data object Absent : SavedFile
    data class Opened(val json: String) : SavedFile
    /** [damaged]: no later read can succeed, so the person may be offered to discard it. */
    data class CannotOpen(val damaged: Boolean) : SavedFile
}

/** Ids are server-issued UUIDs, but never trust them as path segments — anything outside
 *  the safe set is replaced so a hostile value can't traverse out of the vault dir. */
internal fun safeSegment(s: String): String = s.map { c ->
    if (c.isLetterOrDigit() || c == '-' || c == '_' || c == '.') c else '_'
}.joinToString("")

// TWIN: Swift HubAccessState. Local vault metadata, never an API DTO or clinical payload.
data class HubAccessState(val epoch: String, val denied: Int?, val authorized: Set<String>)

/**
 * The encrypted on-device snapshot: one AES-GCM file per dataset
 * under `<baseDir>/<userId>/<familyId>/<dataset>.bin`, sealed via [VaultCodec] with the
 * dataset's AAD, plus a per-family `manifest.json` recording each dataset's `synced_at`
 * (epoch millis — timestamps only, no health data, so it stays plaintext like Tier-0).
 *
 * The vault holds exactly what the server already serves the signed-in app over TLS,
 * re-encrypted at rest under the device key — never tokens or the family DEK. Writes are
 * atomic (temp + rename) so a failed refresh leaves the previous snapshot untouched.
 * [baseDir] and [key] are injected so tests run with a temp dir + software key (no
 * Context/Keystore) — the [com.dossiermd.data.PinLock] testability pattern.
 *
 * [key] is the Keystore (wrapping) key: it seals only the vault data key ([dataKey],
 * `<baseDir>/vault.key`) and opens pre-F1 v1 blobs. Every blob written now is sealed under the
 * software VDK (a StrongBox bulk decrypt of one dataset took 21.5 s).
 */
class OfflineVault(
    internal val baseDir: File,
    internal val key: () -> SecretKey,
    private val retryClock: RetryClock = RetryClock.SYSTEM,
) {
    constructor(baseDir: File, key: () -> SecretKey) : this(baseDir, key, RetryClock.SYSTEM)

    /** The device-wide VDK, shared with every queue this vault hands out. Kept by [wipe] and
     *  [hold] (it is not per user); dropped by [forgetOpened] and [wipeAll]. */
    internal val dataKey = VaultDataKey(baseDir, key)

    private companion object {
        const val TAG = "OfflineVault"
        const val MANIFEST = "manifest.json"
        const val ACTIVE = "active.json"
        // A signed-out user's data kept for their own next sign-in:
        // ids only, like [ACTIVE]. TWIN: ios/DossierMD/Data/Offline/OfflineVault.swift.
        const val HELD = "held.json"
        // How many decrypted datasets may sit in memory at once. The working set is ONE
        // family's datasets on the screen the user is looking at, so a small cap keeps the
        // hit rate while bounding how much of the record a heap dump could yield; a second
        // family (or the rest of [VaultDatasets]) evicts rather than accumulates.
        const val MAX_OPENED_BLOBS = 8
    }

    /** Told (userId, familyId) whenever that family's saved measurement summaries are
     *  retired, so state derived from them retires too (the repository wires the widget). It must
     *  only schedule work: it is called while the retiring caller may hold this vault's lock. */
    @Volatile var onSummariesRetired: ((userId: String, familyId: String) -> Unit)? = null

    // In-memory cache of the active (userId, familyId) marker; the hot read-fallback path
    // consults it on every offline read.
    @Volatile private var scopeCache: Pair<String, String>? = null

    // Set by [sealOpened] (the app lock) and cleared by [unsealOpened] (the unlock): while set,
    // [read] still returns plaintext but no longer caches it. A reader already queued on this
    // monitor when the lock forgot the cache ran after the forget and put its plaintext back, so a
    // locked phone carried a decrypted dataset until the next forget. Never set by
    // [forgetOpened]: the lock hands that off the main thread, where (before F2) it could wait
    // behind a decrypt until after a quick unlock had unsealed, and it then sealed the unlocked
    // session's cache. Since F2 a read also checks [openedEpoch], which covers a decrypt that
    // straddles a forget even when the unlock has already unsealed.
    //
    // The VDK follows the same rule ([VaultDataKey.retain], kept equal to `!sealed` by this setter):
    // while sealed a v2 read or write still gets the key but it is not held afterwards, so a
    // headless operation under the lock cannot re-hold what the forget dropped. Every place that
    // clears the seal is an end of the lock: the unlock ([unsealOpened]), a sign-in's claim
    // ([release]), a hold ([hold] — the session is over and the app lock goes with the tokens), and
    // [wipeAll].
    @Volatile private var sealed = false
        set(value) {
            field = value
            dataKey.retain = !value
        }

    // One shared queue instance per user so concurrent enqueue/replay see one in-memory list
    // guarded by one monitor (two instances over the same file could lose updates).
    private val queues = ConcurrentHashMap<String, OfflineQueue>()

    // Guards queue MEMBERSHIP only: minting an instance in [queue], and the invalidate → delete →
    // drop sections of [setActiveScope]/[wipeAll]/[wipe]. Deliberately NOT this object's monitor:
    // until F2 [read] held that across a Keystore decrypt, and [queue] is reached from composition,
    // so sharing it parked the UI thread behind every offline read. It cannot be dropped altogether
    // either: an instance minted while a wipe sits between invalidating and deleting reads the
    // pre-wipe queue, is then dropped from [queues] still valid, and writes it back after the
    // wipe.
    //
    // Lock order (never reversed):
    //   this object's monitor → [queueMembership] → a queue's own lock → the VDK directory lock
    //   this object's monitor → [queueMembership] → [openedLock]
    //   this object's monitor → [openedLock]           ([forgetOpened], [setActiveScope], [write])
    //   this object's monitor → a queue's own lock     ([forgetOpened], outside [queueMembership])
    //   this object's monitor → the VDK directory lock ([forgetOpened] and [wipeAll] drop it; a
    //     [write] under the monitor — [publishForQueue], [RecordExplanationCache] — seals with it)
    //   a queue's own lock → the VDK directory lock    (a queue seals and opens under its lock)
    //   a [readLocks] entry → [openedLock] | the VDK directory lock
    //   this object's monitor → a [readLocks] entry    (only [RecordExplanationCache], which fences
    //     its explanation read with the monitor)
    //   a [readLocks] entry | a queue's own lock → [VaultCodec]'s legacy (v1) lock, around a v1
    //     open only; it calls nothing but the Keystore-key provider and the cipher
    // [openedLock], the VDK's lock and the legacy lock are leaves: nothing that locks is called
    // while one is held. No production path holding a [readLocks] entry takes this object's monitor
    // (`CachedMeasurementsTest`'s `onUse` hook does, on a non-explanation dataset), so no read waits
    // on the monitor and, the explanation fence aside, the monitor never waits on a decrypt — the
    // property F2 exists for.
    private val queueMembership = Any()

    private data class ReadKey(val user: String, val family: String, val dataset: String)
    private data class OpenedBlob(
        val modified: Long,
        val size: Long,
        val digest: ByteArray,
        val json: String,
    )
    // One lock PER DATASET, held across the file read, digest, key fetch and decrypt, so two
    // readers of one dataset still decrypt it once (the second finds the first's plaintext cached)
    // while a read of `members` never waits behind the decrypt of `measurements`. Before F2 one
    // `@Synchronized read` queued every read behind the one in front: on an S24 Ultra a 21.5 s
    // StrongBox decrypt of measurements.bin held back every other dataset. Entries are never
    // removed: one small object per (user × family × dataset) this process has read.
    private val readLocks = ConcurrentHashMap<ReadKey, Any>()
    // Guards [openedBlobs] and [openedEpoch] only; never held across I/O or crypto, and nothing is
    // called under it.
    private val openedLock = Any()
    // Moves (under [openedLock]) with every forget, wipe, hold and scope change, AFTER whatever that
    // step deleted is gone. [read] takes it before it reads the file and caches only if it has not
    // moved: a read no longer waits those steps out, so a decrypt that straddles one must not put
    // its plaintext into the cache the step has just emptied.
    private var openedEpoch = 0L
    // Plaintext is session-memory only, never persisted. AAD scope is part of the key;
    // the digest also detects same-size/same-mtime replacement of authenticated ciphertext.
    // Guarded by [openedLock]. Access-ordered + capped at [MAX_OPENED_BLOBS]: without a bound this
    // grows one entry per (user × family × dataset) and holds every one of them, decrypted, for
    // the process lifetime. [forgetOpened] empties it when the app locks.
    private val openedBlobs = object : LinkedHashMap<ReadKey, OpenedBlob>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<ReadKey, OpenedBlob>): Boolean =
            size > MAX_OPENED_BLOBS
    }

    private fun userDir(userId: String) = File(baseDir, safeSegment(userId))

    private fun familyDir(userId: String, familyId: String) =
        File(userDir(userId), safeSegment(familyId))

    /** Atomic replace: write next to the target, then rename over it. */
    private fun atomicWrite(target: File, bytes: ByteArray) {
        target.parentFile?.mkdirs()
        val tmp = File(target.parentFile, target.name + ".tmp")
        tmp.writeBytes(bytes)
        if (!tmp.renameTo(target)) {
            // Rename over an existing file can fail on some filesystems — delete then retry.
            target.delete()
            check(tmp.renameTo(target)) { "atomic rename failed for ${target.name}" }
        }
    }

    /** Seal + store one dataset's JSON and stamp its `synced_at` in the manifest. */
    fun write(userId: String, familyId: String, dataset: String, json: String) {
        if (dataset != VaultDatasets.FOOD_ENTRIES) return store(userId, familyId, dataset, json)
        synchronized(this) { foodToStore(userId, familyId, json)?.let { store(userId, familyId, dataset, it) } }
    }

    private fun store(userId: String, familyId: String, dataset: String, json: String, syncedAt: Long = System.currentTimeMillis()) {
        val blob = VaultCodec.seal(
            dataKey.get(),
            json.toByteArray(Charsets.UTF_8),
            VaultCodec.aad(userId, familyId, dataset),
        )
        val dir = familyDir(userId, familyId)
        synchronized(this) {
            atomicWrite(File(dir, "$dataset.bin"), blob)
            // A read that decrypted the previous file may still cache it after this: harmless, its
            // digest no longer matches the file, so the next read replaces it.
            synchronized(openedLock) { openedBlobs.remove(ReadKey(userId, familyId, dataset)) }
            val manifestFile = File(dir, MANIFEST)
            val manifest = runCatching { JSONObject(manifestFile.readText()) }
                .getOrDefault(JSONObject())
            manifest.put(dataset, syncedAt)
            atomicWrite(manifestFile, manifest.toString().toByteArray(Charsets.UTF_8))
        }
    }

    /** What a food answer becomes beside the stored copy. A sweep and a top-up can be on the wire
     *  together and the older answer can land last: null, the later copy stays. An answer sent before
     *  an edit was confirmed takes the edit. A stored time ahead of the clock (the clock was moved
     *  back) proves nothing. TWIN: iOS OfflineVault.foodToStore. */
    private fun foodToStore(userId: String, familyId: String, json: String): String? {
        val mine = foodSnapshot(json) ?: return json
        val stored = read(userId, familyId, VaultDatasets.FOOD_ENTRIES)?.first?.let(::foodSnapshot) ?: return json
        val now = System.currentTimeMillis()
        if (stored.fetched_at > mine.fetched_at && stored.fetched_at <= now) return null
        val since = stored.edits.orEmpty().filter { it.at > mine.fetched_at && it.at <= now }
        return if (since.isEmpty()) json else AppGson.toJson(since.fold(mine) { copy, edit -> copy.with(edit) })
    }

    /** Applies a change DossierMD has confirmed to the stored food diary, so it holds even if the
     *  next refresh never lands. TWIN: iOS OfflineVault.editFood. */
    @Synchronized
    internal fun editFood(userId: String, familyId: String, edit: FoodEdit) {
        if (activeScope() != (userId to familyId)) return
        val (json, syncedAt) = read(userId, familyId, VaultDatasets.FOOD_ENTRIES) ?: return
        val edited = foodSnapshot(json)?.with(edit) ?: return
        // Nothing was read again, so the copy keeps the time it was last synced.
        store(userId, familyId, VaultDatasets.FOOD_ENTRIES, AppGson.toJson(edited), syncedAt)
    }

    private val editCounts = ConcurrentHashMap<String, Long>()

    /** Moves with every change made here to the rows of [dataset]. A list asked for before that may
     *  hold the old row, so it is not stored. TWIN: iOS OfflineVault.edits. */
    internal fun edits(dataset: String): Long = editCounts[dataset] ?: 0L

    /** Something here changed [dataset], and the answer did not say which rows. */
    internal fun noteEdit(dataset: String) { editCounts.merge(dataset, 1L, Long::plus) }

    /** Puts a care contact, record or medication DossierMD has confirmed in the stored list, or takes it
     *  out ([row] null), so the old one is gone even if the next refresh never lands. A list that can't be
     *  written is deleted. TWIN: iOS OfflineVault.editRows. */
    @Synchronized
    internal fun editRows(userId: String, familyId: String, dataset: String, id: String, row: Any?) {
        if (activeScope() != (userId to familyId)) return
        noteEdit(dataset)
        val (json, syncedAt) = read(userId, familyId, dataset) ?: return
        runCatching {
            val copy = JsonParser.parseString(json)
            val rows = if (dataset == VaultDatasets.RECORDS) copy.asJsonObject["rows"].asJsonArray else copy.asJsonArray
            rows.removeAll { it.asJsonObject["id"].asString == id }
            if (row != null) rows.add(AppGson.toJsonTree(row))
            store(userId, familyId, dataset, AppGson.toJson(copy), syncedAt)
        }.onFailure { remove(userId, familyId, dataset) }
    }

    /**
     * The datasets of one (user, family) whose name starts with [prefix], with their `synced_at`
     * stamps, oldest first and tied by name — the deterministic eviction order for a capped family
     * of entries (measurement summaries). Names and stamps only; nothing is decrypted.
     * TWIN: iOS OfflineVault.swift `datasets(withPrefix:)`.
     */
    @Synchronized
    fun datasetsWithPrefix(userId: String, familyId: String, prefix: String): List<Pair<String, Long>> {
        val dir = familyDir(userId, familyId)
        val manifest = runCatching { JSONObject(File(dir, MANIFEST).readText()) }.getOrDefault(JSONObject())
        return manifest.keys().asSequence()
            .filter { it.startsWith(prefix) && File(dir, "$it.bin").isFile }
            .map { it to manifest.optLong(it, 0L) }
            .sortedWith(compareBy<Pair<String, Long>>({ it.second }, { it.first }))
            .toList()
    }

    /** The dataset files on disk whose name starts with [prefix]. Read from the directory, not the
     *  manifest: a file whose stamp was lost is still there. TWIN: iOS `datasetFiles(withPrefix:)`. */
    fun datasetFiles(userId: String, familyId: String, prefix: String): List<String> =
        familyDir(userId, familyId).list().orEmpty()
            .filter { it.startsWith(prefix) && it.endsWith(".bin") }.map { it.removeSuffix(".bin") }

    /** What opening one dataset found, for data that exists only on this device: a file that cannot
     *  be opened is never "nothing there" ([read] says null for both). Damaged only when no later
     *  read can succeed: it fails its check under the right key, or its key is gone. A `vault.key` that
     *  never opens is not this file's damage: the shell's notice discards the key first
     *  ([QueueDamage]), and until then nothing new could be kept in its place. Never cached. TWIN: iOS `OfflineVault.open`. */
    fun open(userId: String, familyId: String, dataset: String): SavedFile {
        val file = File(familyDir(userId, familyId), "$dataset.bin")
        val blob = try { file.readBytes() } catch (_: Exception) {
            return if (file.exists()) SavedFile.CannotOpen(damaged = false) else SavedFile.Absent
        }
        val plain = try {
            VaultCodec.open(blob, VaultCodec.aad(userId, familyId, dataset), key) { dataKey.get(mintIfAbsent = false) }
        } catch (_: VaultKeyAbsentException) {
            return SavedFile.CannotOpen(damaged = true)
        } catch (_: Exception) {
            return SavedFile.CannotOpen(damaged = false)
        }
        return if (plain != null) SavedFile.Opened(plain.toString(Charsets.UTF_8))
        else SavedFile.CannotOpen(damaged = !VaultCodec.isNewer(blob, VaultCodec.VERSION))
    }

    // One counter per (user, family), bumped whenever that family's saved summaries are
    // retired. A summary fetch captures it BEFORE its request; a save whose captured value has
    // moved was answered before the change and must not be written (it would carry a fresh
    // synced_at over a pre-change policy). In memory: an in-flight fetch never outlives the process.
    private val summaryEpochs = java.util.concurrent.ConcurrentHashMap<Pair<String, String>, Long>()

    /** The current summary epoch of (user, family). TWIN: iOS OfflineVault.summaryEpoch.
     *  Lock-free on purpose: a capture editor reads it ON THE MAIN THREAD (the range-context read),
     *  and this object's monitor is held across every queue enqueue ([publishForQueue]), so a
     *  synchronized read froze the screen for as long as a capture was being sealed. */
    fun summaryEpoch(userId: String, familyId: String): Long = summaryEpochs[userId to familyId] ?: 0L

    /** Move the summary epoch on; only [MeasurementSummaryVault.invalidate] calls this. */
    @Synchronized
    internal fun bumpSummaryEpoch(userId: String, familyId: String) {
        summaryEpochs[userId to familyId] = summaryEpoch(userId, familyId) + 1
    }

    /** Delete one dataset's file and its `synced_at` stamp (and any plaintext copy held in memory).
     *  TWIN: iOS OfflineVault.swift `remove(_:userId:familyId:)`. */
    @Synchronized
    fun remove(userId: String, familyId: String, dataset: String) {
        val dir = familyDir(userId, familyId)
        File(dir, "$dataset.bin").delete()
        val manifestFile = File(dir, MANIFEST)
        val manifest = runCatching { JSONObject(manifestFile.readText()) }.getOrNull()
        if (manifest != null && manifest.has(dataset)) {
            manifest.remove(dataset)
            atomicWrite(manifestFile, manifest.toString().toByteArray(Charsets.UTF_8))
        }
        synchronized(openedLock) {
            openedEpoch++
            openedBlobs.remove(ReadKey(userId, familyId, dataset))
        }
    }

    /** Whether the active scope has a [dataset] file on disk — an existence check, no decrypt. The
     *  cold start's pre-check asks it for [VaultDatasets.ME] before skipping its session
     *  attempt: with no snapshot to open, skipping would only show "can't reach" sooner. A file
     *  that later fails its auth check still reads as "no snapshot" ([read]). */
    fun hasActiveSnapshot(dataset: String): Boolean {
        val (userId, familyId) = activeScope() ?: return false
        return hasSnapshot(userId, familyId, dataset)
    }

    /** Whether a [dataset] file is on disk for exactly this (user, family). When it is and [read]
     *  answers null, the saved copy cannot be opened: [SavedCopyUnreadableException], never "nothing
     *  saved". */
    fun hasSnapshot(userId: String, familyId: String, dataset: String): Boolean =
        File(familyDir(userId, familyId), "$dataset.bin").isFile

    /** The stored JSON + its `synced_at` (epoch ms), or null when absent/unopenable —
     *  a blob that fails its AAD/auth check reads as "no snapshot", never as garbage.
     *
     *  Holds only this dataset's [readLocks] entry across the I/O and crypto, never this
     *  object's monitor: other datasets, the scope switches, the wipes and the lock all proceed
     *  while it decrypts. */
    fun read(userId: String, familyId: String, dataset: String): Pair<String, Long>? {
        val cacheKey = ReadKey(userId, familyId, dataset)
        val dir = familyDir(userId, familyId)
        val file = File(dir, "$dataset.bin")
        var stamped = 0L
        val (json, modified) = synchronized(readLocks.computeIfAbsent(cacheKey) { Any() }) {
            // Taken BEFORE the file is read: a wipe that deleted this file moves the epoch after
            // the delete, so a read that still got the old bytes can never cache them.
            val epoch = synchronized(openedLock) { openedEpoch }
            // The `synced_at` stamp is read BEFORE the blob, never after it: [write] renames the
            // blob into place first and stamps the manifest second, so a stamp read first can only
            // be as old as the blob read next or older. Read after the decrypt (as it was once F2
            // took the monitor off this path), a write landing mid-read paired the OLD data with the
            // NEW stamp, and the offline banner called a stale snapshot fresh (code review).
            stamped = runCatching { JSONObject(File(dir, MANIFEST).readText()).optLong(dataset, 0L) }
                .getOrDefault(0L)
            val blob = runCatching { file.readBytes() }.getOrNull()
            if (blob == null) {
                synchronized(openedLock) { openedBlobs.remove(cacheKey) }
                return null
            }
            val modified = file.lastModified()
            val size = blob.size.toLong()
            val digest = MessageDigest.getInstance("SHA-256").digest(blob)
            val hit = synchronized(openedLock) {
                val cached = openedBlobs[cacheKey]
                if (cached != null && cached.modified == modified && cached.size == size &&
                    cached.digest.contentEquals(digest)) {
                    cached.json
                } else {
                    openedBlobs.remove(cacheKey)
                    null
                }
            }
            if (hit != null) return@synchronized hit to modified
            // v1 (pre-F1) blobs open under the Keystore key, v2 under the VDK; a v1 file becomes
            // v2 at its next write (the sweep), so there is no bulk migration. A read never mints
            // the VDK: none minted now opens an existing blob, and a read racing [wipeAll] would
            // otherwise leave a fresh `vault.key` in the vault the wipe emptied.
            val plain = try {
                VaultCodec.open(blob, VaultCodec.aad(userId, familyId, dataset), key) {
                    dataKey.get(mintIfAbsent = false)
                }
            } catch (e: Exception) {
                // A Keystore error fetching or unwrapping the key, or a non-auth cipher error, is "no
                // snapshot" here, as a cipher error was in the v1 format: escaping as a non-IO exception, it
                // replaced the transport failure the read fallback rethrows, so a screen stopped
                // saying "offline". Only the queue lets it propagate — an unsent queue must never
                // read as empty. The next read tries again (nothing is cached).
                DevLog.w(TAG, e) { "vault key unavailable; $dataset reads as no snapshot" }
                null
            } ?: return null
            val opened = String(plain, Charsets.UTF_8)
            // Checked at insert time, under the cache lock. [sealed] keeps a read that
            // finishes under the app lock out; the epoch keeps out one whose decrypt straddled a
            // forget, wipe, hold or scope change — including a forget a quick unlock has already
            // unsealed after, which [sealed] alone can no longer see.
            // The scope check closes what the epoch cannot: a reader that resolved the OLD scope
            // before [setActiveScope] ran but took its epoch after the change's drop still decrypts
            // the old family's dataset, and must not leave it in memory after a family switch (code
            // review). [setActiveScope] publishes the new scope BEFORE it drops, so any insert that
            // misses this check lands before that drop and is cleared by it. An unset scope (tests
            // that read by explicit ids, a hold's cleared pointer) is not a mismatch here.
            synchronized(openedLock) {
                val active = scopeCache
                val inScope = active == null || active == (userId to familyId)
                if (!sealed && openedEpoch == epoch && inScope) openedBlobs[cacheKey] = OpenedBlob(modified, size, digest, opened)
            }
            opened to modified
        }
        // Keep the original sync time even on a cache hit; reading is never a sync.
        return json to (stamped.takeIf { it > 0 } ?: modified)
    }

    /** Drop every decrypted dataset held in memory, leaving the encrypted files alone.
     *  The app lock ends the in-memory session ([com.dossiermd.data.TokenStore.clearMemory]);
     *  what this cache holds is the medical record itself, so it has to go at the same instant
     *  or a locked phone is still carrying the plaintext. The snapshot stays on disk — the next
     *  read after an unlock re-opens it under the device key. */
    @Synchronized
    fun forgetOpened() {
        dropOpened()
        // The queue holds decrypted bodies too, and they are entries the record does not have yet.
        // Vault monitor → queue monitor is the established order here (see [setActiveScope]).
        queues.values.forEach { it.forget() }
        // The VDK opens every blob, so it goes with the plaintext. The next use re-unwraps it: one
        // small Keystore operation, and the key is not auth-bound, so headless workers still work.
        dataKey.drop()
    }

    /** The lock's half, called BEFORE [forgetOpened]: every read that finishes from now on answers
     *  but caches nothing, including one in flight across the lock, and no v2 operation keeps the
     *  VDK the forget drops. Plain volatile writes, not the monitor, so the lock never waits behind
     *  a read that is mid-decrypt. */
    fun sealOpened() {
        sealed = true
    }

    /** The unlock's half of [sealOpened]: reads may cache again. A plain volatile write, not the
     *  monitor, so the unlock never waits behind a read that is mid-decrypt. */
    fun unsealOpened() {
        sealed = false
    }

    /** How many decrypted datasets are held in memory (tests). */
    internal fun openedCount(): Int = synchronized(openedLock) { openedBlobs.size }

    /** Empty the plaintext cache — all of it, or [userId]'s — and move [openedEpoch], so a read
     *  mid-decrypt right now cannot cache what it opens. Callers that delete files call this AFTER
     *  the delete (see [read]). */
    private fun dropOpened(userId: String? = null) {
        synchronized(openedLock) {
            openedEpoch++
            if (userId == null) openedBlobs.clear() else openedBlobs.keys.removeAll { it.user == userId }
        }
    }

    /** The user's durable offline write queue (one shared instance per user). Cheap enough for
     *  composition: it waits only on a wipe or scope change in progress, never on [read]. */
    fun queue(userId: String): OfflineQueue = synchronized(queueMembership) {
        queues.computeIfAbsent(userId) { OfflineQueue(baseDir, key, userId, dataKey, retryClock) }
    }

    /** Replay publication shares the scope/wipe monitor, never a queue→vault lock order. */
    @Synchronized
    fun publishForQueue(queue: OfflineQueue, userId: String, familyId: String, write: () -> Unit): Boolean {
        if (queues[userId] !== queue || activeScope() != (userId to familyId)) return false
        write()
        return true
    }

    // --- active scope -------------------------------------------------------------------
    // A tiny plaintext pointer to WHICH (user, family) the vault snapshots — ids only, no
    // health data (the same ids ride the JWT payload in TokenStore). It lets an offline cold
    // start find the snapshot before /me is reachable; the AAD still binds every blob.

    /** A change of scope keeps the rest of the snapshot and the user's unsent queue on disk (the
     *  queue is per user, so a same-user family switch loses nothing; see [hold]), but saved
     *  record explanations never outlive their scope: [retireExplanations]. */
    @Synchronized
    fun setActiveScope(userId: String, familyId: String) {
        val changed = activeScope() != (userId to familyId)
        if (changed) {
            retireExplanations()
            synchronized(queueMembership) {
                queues.values.forEach { it.invalidate() }
                queues.clear()
            }
        }
        scopeCache = userId to familyId
        // AFTER the new scope is published, as in [hold]: [read]'s insert-time scope check sees the
        // new scope from here on, and this drop clears anything an old-scope read cached before it.
        // Dropped first (as it was), a read that took its epoch just after the drop cached the old
        // family's plaintext and kept it past the switch (code review).
        if (changed) dropOpened()
        atomicWrite(
            File(baseDir, ACTIVE),
            JSONObject().put("user", userId).put("family", familyId)
                .toString().toByteArray(Charsets.UTF_8),
        )
    }

    fun activeScope(): Pair<String, String>? {
        // A hit stays lock-free: [com.dossiermd.data.DossierMDRepository.offlineQueue] is reached
        // from composition, and this object's monitor was held across a Keystore decrypt ([read])
        // until F2 — and still is across a saved explanation's ([RecordExplanationCache]).
        scopeCache?.let { return it }
        // A miss reads the marker under the monitor, so a wipe, hold or scope change cannot land
        // between this read and the cache fill and be undone by it.
        // TWIN: iOS OfflineVault.swift `activeScope()`.
        return synchronized(this) {
            scopeCache ?: runCatching {
                val json = JSONObject(File(baseDir, ACTIVE).readText())
                json.getString("user") to json.getString("family")
            }.getOrNull().also { scopeCache = it }
        }
    }

    // --- held ----------------------------------------------------------------------
    // A session DossierMD refused as `refresh_expired` keeps its snapshot and unsent queue for the
    // SAME user's next sign-in. Held data sits on disk under its user's directory with no active
    // marker, so nothing serves a read from it, replays it or sweeps it until [release].

    /** What this phone holds unsaved outside the vault: dataset to JSON, null when there is none. The
     *  sign-out that follows a hold wipes those stores, so they are kept here with the unsent queue.
     *  Given what is kept already, which only a later version of the same work may replace.
     *  Runs under this monitor: it must take no other lock. */
    @Volatile var unsentWork: ((kept: (String) -> String?) -> Map<String, Result<String?>>)? = null

    /** Something unsaved could not be kept by the last hold: the sign-in form must not say it was. */
    @Volatile var unsentWorkLost = false
        private set

    /** The datasets kept, and why the others could not be. */
    private fun keepUnsentWork(userId: String): Pair<List<String>, List<Throwable>> {
        val kept = mutableListOf<String>()
        val errors = unsentWork?.invoke { keptWork(userId, it) }.orEmpty().mapNotNull { (dataset, work) ->
            runCatching { work.getOrThrow()?.let { write(userId, VaultDatasets.UNSENT_WORK, dataset, it); kept += dataset } }
                .exceptionOrNull()
        }
        unsentWorkLost = errors.isNotEmpty()
        return kept to errors
    }

    /** Null when nothing is kept, or what is can never be read again. Work that only does not open
     *  now, tried twice, throws, so that nothing is written over it. */
    private fun keptWork(userId: String, dataset: String): String? {
        fun saved() = open(userId, VaultDatasets.UNSENT_WORK, dataset)
        val cannotOpen = SavedFile.CannotOpen(damaged = false)
        val saved = saved().takeIf { it != cannotOpen } ?: saved()
        if (saved == cannotOpen) throw java.io.IOException("Kept work does not open")
        return (saved as? SavedFile.Opened)?.json
    }

    /** [keepUnsentWork], then [end]. When either fails the session stays open with its work where it
     *  was, and no copy stays here to come back once that work is saved. [leaveUnkept] goes on without
     *  what cannot be kept: the person was told, and it may never be readable again. */
    private fun keepingUnsentWork(userId: String, leaveUnkept: Boolean, end: () -> Unit) {
        val (kept, errors) = keepUnsentWork(userId)
        try {
            if (!leaveUnkept) errors.firstOrNull()?.let { throw UnsentWorkNotKeptException(it) }
            end()
        } catch (error: Exception) {
            unsentWorkLost = false
            kept.forEach { dataset -> runCatching { remove(userId, VaultDatasets.UNSENT_WORK, dataset) } }
            throw error
        }
    }

    /** Hold the active user's snapshot + queue for their next sign-in. With no active scope there is
     *  nothing to hold: an existing hold is kept, and anything else is wiped as before. So is a hold
     *  whose marker cannot be written ([wipeAll]): callers learn which it was from [heldUser].
     *  TWIN: iOS OfflineVault.swift `hold()`. */
    @Synchronized
    fun hold() {
        val (userId, familyId) = activeScope() ?: run {
            // Held already, by a hold cut short before the sign-out: work typed since is kept too.
            held()?.let { keepUnsentWork(it.first) } ?: wipeAll()
            return
        }
        keepUnsentWork(userId)
        // A held vault serves nothing. Saved explanations are a server cache, not the entries being
        // held, so they go now rather than at [release].
        retireExplanations()
        synchronized(queueMembership) {
            queues.values.forEach { it.invalidate() }
            queues.clear()
        }
        // The marker first, then the pointer: a crash between the two leaves the data claimable.
        // A marker that did not reach disk (a full disk) holds nothing: left active with the tokens
        // about to go, the data would open offline for whoever signs in next. Wiped, as every
        // refusal used to be. TWIN: iOS OfflineVault.swift `hold()`.
        val recorded = runCatching {
            atomicWrite(
                File(baseDir, HELD),
                JSONObject().put("user", userId).put("family", familyId)
                    .toString().toByteArray(Charsets.UTF_8),
            )
        }.isSuccess
        if (!recorded) {
            wipeAll()
            return
        }
        onHoldRecorded?.invoke()
        runCatching { File(baseDir, ACTIVE).delete() }
        scopeCache = null
        sealed = false
        // LAST, after the scope is gone: [read] takes no monitor, and until the pointer goes the
        // read fallback still resolves the held user's scope, so a read that started after an
        // earlier drop could cache their plaintext for a signed-out app. Moving the
        // epoch here also keeps out a read still mid-decrypt.
        dropOpened()
    }

    @Volatile internal var beforeRetentionMarkerWrite: () -> Unit = {}
    @Volatile internal var beforeRetentionActiveRemoval: () -> Unit = {}

    // TWIN: iOS retainForReauthentication. Manual recovery must never use destructive hold().
    @Synchronized
    fun retainForReauthentication(expected: ScopeStamp, leaveUnkept: Boolean = false): Boolean {
        if (expected != scopeStamp()) return false
        fun marker(name: String): Pair<String, String>? {
            val bytes = try { java.nio.file.Files.readAllBytes(File(baseDir, name).toPath()) }
            catch (_: java.nio.file.NoSuchFileException) { return null }
            return try {
                val json = JSONObject(String(bytes, Charsets.UTF_8))
                (json.getString("user") to json.getString("family")).also {
                    if (it.first.isBlank() || it.second.isBlank()) throw java.io.IOException("Vault unavailable")
                }
            } catch (_: Exception) { throw java.io.IOException("Vault unavailable") }
        }
        val active = marker(ACTIVE)
        val held = marker(HELD)
        if (active != expected.scope) return false
        if (active == null) {
            if (held != null) { keepingUnsentWork(held.first, leaveUnkept) {}; return true }
            // Absence is checked; orphaned encrypted data is not an empty vault.
            val children = try { java.nio.file.Files.newDirectoryStream(baseDir.toPath()).use { it.toList() } }
            catch (_: java.nio.file.NoSuchFileException) { emptyList() }
            if (children.any { java.nio.file.Files.readAttributes(it, java.nio.file.attribute.BasicFileAttributes::class.java).isDirectory })
                throw java.io.IOException("Vault unavailable")
            // No person to keep it for: said first, like work that cannot be kept.
            if (!leaveUnkept && unsentWork?.invoke { null }.orEmpty().values.any { it.isFailure || it.getOrNull() != null })
                throw UnsentWorkNotKeptException()
            return true
        }
        if (held != null && held != active) return false
        beforeRetentionMarkerWrite()
        atomicWrite(File(baseDir, HELD), JSONObject().put("user", active.first).put("family", active.second)
            .toString().toByteArray(Charsets.UTF_8))
        keepingUnsentWork(active.first, leaveUnkept) {
            beforeRetentionActiveRemoval()
            java.nio.file.Files.delete(File(baseDir, ACTIVE).toPath())
            if (marker(ACTIVE) != null) throw java.io.IOException("Vault unavailable")
        }
        // Only now may caches/queue instances be retired. Failure above preserves their usability.
        retireExplanations()
        synchronized(queueMembership) { queues.values.forEach { it.invalidate() }; queues.clear() }
        scopeCache = null
        publishedStamp = null
        sealed = false
        dropOpened()
        return true
    }

    // Run a reserved cleanup against exactly the scope captured before session-ending IO.
    @Synchronized
    internal fun withReservedScope(stamp: ScopeStamp, active: () -> Boolean, operation: () -> Unit): Boolean {
        if (stamp != scopeStamp() || !active()) return false
        operation()
        return true
    }

    /** Tests only: runs inside [hold] once the held marker is written and before the active
     *  pointer goes — the window a read could otherwise cache the held user's plaintext in. */
    @Volatile internal var onHoldRecorded: (() -> Unit)? = null

    /** The (user, family) whose data is held, or null when nothing is. */
    fun held(): Pair<String, String>? = runCatching {
        val json = JSONObject(File(baseDir, HELD).readText())
        json.getString("user") to json.getString("family")
    }.getOrNull()

    /** Whose data is held, or null when nothing is. */
    fun heldUser(): String? = held()?.first

    /** [userId] signed back in: make their held data the active scope again. False (and nothing
     *  changed) when nothing is held or it belongs to someone else. */
    @Synchronized
    fun release(userId: String): Boolean {
        val (heldUser, familyId) = held() ?: return false
        if (heldUser != userId) return false
        setActiveScope(heldUser, familyId)
        runCatching { File(baseDir, HELD).delete() }
        // A sign-in is never under the app lock; a seal left by a lock before the sign-out goes.
        sealed = false
        return true
    }

    // A memory copy closes access before disk publication and revokes mounted sibling views.
    // Keep it across API recreation, including when the denial marker cannot be written.
    val hubAccessStates = kotlinx.coroutines.flow.MutableStateFlow<Map<List<String>, HubAccessState>>(emptyMap())
    @Synchronized fun setHubAccessState(user: String, family: String, member: String, state: HubAccessState) {
        hubAccessStates.value = hubAccessStates.value + (listOf(user, family, member) to state)
    }

    /** Whom DossierMD refused to show, and so no saved copy may. */
    val refusedPeople = RefusedPeople(this)

    // --- record explanations ------------------------------------------------------------

    // Revokes mounted copies as well as future cache returns. No clinical data in this signal.
    val explanationAuthorizationChanges = kotlinx.coroutines.flow.MutableStateFlow(0L)
    @Synchronized fun explanationAuthorizationChanged() { explanationAuthorizationChanges.value++ }
    private var generation: Long = 0
    data class ScopeStamp(val scope: Pair<String, String>?, val generation: Long)
    // The stamp as last computed under this object's monitor; cleared, under the monitor, wherever
    // the scope or the generation moves. [scopeStamp] is read from composition on every screen that
    // offers "Understand this record", and this monitor is held across a saved explanation's
    // decrypt ([RecordExplanationCache]; every [read] before F2), so a hit must stay lock-free —
    // the [activeScope] rule. A reader racing a change sees the stamp
    // from before it, which [requireScope] (always under the monitor) then refuses.
    @Volatile private var publishedStamp: ScopeStamp? = null
    fun scopeStamp(): ScopeStamp = publishedStamp ?: synchronized(this) {
        ScopeStamp(activeScope(), generation).also { publishedStamp = it }
    }
    @Synchronized fun requireScope(stamp: ScopeStamp) {
        if (stamp != ScopeStamp(activeScope(), generation)) throw kotlinx.coroutines.CancellationException("Vault scope changed")
    }

    /** Saved record explanations never outlive their scope. The rest of the snapshot is kept per
     *  user and family ([setActiveScope], [hold]), so a scope change and a hold drop EVERY saved
     *  explanation file instead, bump [generation] so an explanation read, save or revalidation
     *  already in flight cannot land in the next scope ([requireScope]), and revoke copies on screen.
     *  They are a cache of what the server holds, never an unsent entry, so nothing the user wrote is
     *  lost. Caller holds this object's monitor. TWIN: iOS OfflineVault.swift `retireExplanations()`. */
    private fun retireExplanations() {
        generation++
        publishedStamp = null
        explanationAuthorizationChanged()
        baseDir.listFiles()?.filter { it.isDirectory }?.forEach { user ->
            user.listFiles()?.filter { it.isDirectory }?.forEach { family ->
                runCatching { File(family, "${VaultDatasets.RECORD_EXPLANATIONS}.bin").delete() }
            }
        }
    }

    // --- wipe ---------------------------------------------------------------------------

    /** Compare AND dispose under the publication monitor: a session answer for an older scope
     *  cannot erase a newly published snapshot, queue or device key. The callbacks record cleanup
     *  before the wipe and dispose the key before another scope can publish.
     *  TWIN: iOS OfflineVault.swift `wipeIfScope`. */
    @Synchronized
    fun wipeIfScope(stamp: ScopeStamp, beforeWipe: () -> Unit, afterWipe: () -> Unit): Boolean {
        if (stamp != ScopeStamp(activeScope(), generation)) return false
        beforeWipe()
        wipeAll()
        afterWipe()
        return true
    }

    /** Destroy every user's snapshot + queue + the active and held markers (logout / duress /
     *  account close / environment switch / a different user signing in). The Keystore key is
     *  deleted separately ([VaultKey]). `vault.key` goes with [baseDir] and the in-memory VDK is
     *  dropped, so the next write mints a fresh one. */
    @Synchronized
    fun wipeAll() {
        hubAccessStates.value = emptyMap()
        refusedPeople.forget()
        generation++
        publishedStamp = null
        explanationAuthorizationChanged()
        synchronized(queueMembership) {
            queues.values.forEach { it.invalidate() }
            runCatching { baseDir.deleteRecursively() }
            dataKey.drop()
            // After the delete: a read that got the files' bytes before it can no longer cache them.
            dropOpened()
            queues.clear()
        }
        scopeCache = null
        // Nothing decrypted is left to protect, and the next sign-in must cache again.
        sealed = false
    }

    /** Destroy one user's snapshot + queue only. */
    @Synchronized
    fun wipe(userId: String) {
        hubAccessStates.value = hubAccessStates.value.filterKeys { it.first() != userId }
        refusedPeople.forget(userId)
        generation++
        publishedStamp = null
        explanationAuthorizationChanged()
        synchronized(queueMembership) {
            queues[userId]?.invalidate()
            runCatching { userDir(userId).deleteRecursively() }
            dropOpened(userId) // after the delete, as in [wipeAll]
            queues.remove(userId)
        }
        if (scopeCache?.first == userId) {
            scopeCache = null
            runCatching { File(baseDir, ACTIVE).delete() }
        }
    }
}
