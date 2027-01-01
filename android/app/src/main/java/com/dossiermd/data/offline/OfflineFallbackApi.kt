package com.dossiermd.data.offline

import com.dossiermd.data.AppGson
import com.dossiermd.data.ConditionPackCatalog
import com.dossiermd.data.HubDataOut
import com.dossiermd.data.HubDataRequest
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubSummaryOut
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import com.dossiermd.data.ApiService
import com.dossiermd.data.CareProviderCreate
import com.dossiermd.data.CareProviderOut
import com.dossiermd.data.CycleLogOut
import com.dossiermd.data.DailyCheckinOut
import com.dossiermd.data.DoseLogOut
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.EventOut
import com.dossiermd.data.FoodBatchCreateResult
import com.dossiermd.data.FoodEntryBatch
import com.dossiermd.data.FoodEntryOut
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.Me
import com.dossiermd.data.MeasurementIndexOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.NewbornLogOut
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.PregnancyLogOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.InboxFileRequest
import com.dossiermd.data.InboxFileResult
import com.dossiermd.data.RecordCreate
import com.dossiermd.data.SupplementCreate
import com.dossiermd.data.RecordOut
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.StandTestOut
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.VoiceApplyBatchOut
import com.dossiermd.data.HISTORY_PAGE_LIMIT
import com.dossiermd.data.HistoryPage
import com.dossiermd.data.collectHistoryWindow
import com.dossiermd.data.historyPage
import com.dossiermd.ui.ReadObservation
import com.dossiermd.ui.ReadFailure
import com.dossiermd.ui.ReadFailureKind
import com.dossiermd.ui.readFailure
import com.dossiermd.ui.savedCopyFailure
import kotlinx.coroutines.currentCoroutineContext
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.isReminderOff
import com.google.gson.reflect.TypeToken
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import retrofit2.HttpException
import java.io.IOException
import java.util.UUID
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody
import okhttp3.ResponseBody.Companion.toResponseBody

// A UTF-8 byte ceiling keeps whole-response snapshots bounded (canonical P6 constant name).
internal const val HUB_DATA_VAULT_MAX_CHARS = 262_144

/** The server's cap on one records request: the page size of a read that must have every record. */
internal const val ALL_RECORDS_PAGE = 2_000

/** A saved copy that can't prove it holds every record a read asked for. TWIN: iOS
 *  `IncompleteSavedCopyError`. */
class IncompleteSavedCopyException : IOException("The saved copy may be incomplete")

/**
 * The read fallback: wraps the Retrofit [ApiService] so the vaulted
 * dataset GETs stay **network-first** while connected, switch to immediate vault reads once known
 * offline, and when the attempt could not reach DossierMD serve the last-synced vault copy and
 * raise the global offline banner ([OfflineState]). A network answer is reported as
 * [OfflineState.markReachable] — automatic evidence, which may not end an offline episode younger
 * than its dwell (pinned by `OfflineFlapLadderTest`). Every other endpoint passes
 * straight through (`by delegate`), so ALL the app's call sites gain offline reads with zero
 * changes — one concept, one place.
 *
 * **Which failures fall back is [OfflinePolicy.isUnreachable]'s answer, not the exception type.**
 * "Could not reach DossierMD" is any [IOException] (no network, timeout, DNS, TLS), any 5xx (a
 * proxy's 502/503/504 while the server restarts), and a 401/403 that is NOT our API's own JSON
 * (a captive portal's, a WAF's or a reverse-proxy auth gate's HTML). Everything else DossierMD
 * said itself — 400/404/409/422, and a JSON 401/403 — is NEVER a fallback trigger: auth and
 * validation problems must surface, not be masked by stale data. `retrofit2.HttpException` is a
 * RuntimeException, so a gate of `catch (e: IOException)` alone used to let every proxy 5xx skip
 * the snapshot.
 *
 * **The network attempt is an INNER bound** ([OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS]), strictly
 * shorter than the OUTER bound every screen puts round the call (`boundedRead` / `scopedRead` /
 * `MoreSummaries`, all [OfflinePolicy.READ_DEADLINE_MS]). The screen's timer is installed first,
 * so at a tie it always wins: it cancels this attempt, the snapshot is never read and
 * [OfflineState.markOffline] never runs. The gap between the two is what the snapshot's
 * decryption has to fit in. Pinned in `OfflineFallbackDeadlineTest`.
 *
 * The vault stores each dataset as the *whole-family* fetch; the caller's query params
 * (member/metric/kind/date window) are re-applied here client-side. `limit`/`offset`/
 * `max_points` are ignored offline — the snapshot is already server-bounded (90-day default
 * windows, 1000-point downsample). Date-window filters compare ISO strings lexicographically
 * (exact-format nuances are an acceptable offline approximation).
 */
class OfflineFallbackApi(
    private val delegate: ApiService,
    private val vault: OfflineVault,
    // Where the hub-data write-through runs — off the caller's path, so sealing a blob never
    // slows an online read. Tests pass an Unconfined scope to make the write synchronous.
    private val writeScope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    private val publication: () -> VaultRefreshGuard? = { null },
    // Hears the dataset a write made here has just changed, so its copy is read again.
    private val changed: (String) -> Unit = {},
) : ApiService by delegate {

    private val gson = AppGson

    /** The saved copy, or null when there is none. One that is there and cannot be opened throws
     *  [SavedCopyUnreadableException]: it is never reported as nothing saved. */
    private suspend fun <T : Any> cached(
        familyId: String?,
        dataset: String,
        type: TypeToken<T>,
        filter: (T) -> T,
        decode: ((String) -> T?)?,
        memberId: String? = null,
    ): Triple<T, Long, String>? {
        val scope = vault.activeScope() ?: return null
        if (familyId != null && familyId != scope.second) return null
        return withContext(Dispatchers.IO) {
            // AndroidKeyStore may process bulk GCM in slow secure-element chunks. Neither
            // disk/crypto nor JSON decoding may run on the caller's UI dispatcher.
            if (vault.activeScope() != scope) return@withContext null
            val refused = vault.refusedPeople.of(scope.first, scope.second)
            memberId?.let(refused::get)?.let { throw personRefusal(it) }
            val observation = currentCoroutineContext()[ReadObservation]
            // The copy and its note are read as one: a sweep replaces them together (VaultSync.writeCopy).
            val (saved, lacksPrivate) = synchronized(vault) {
                vault.read(scope.first, familyId ?: scope.second, dataset) to
                    (observation != null && VaultSync.copyLacksPrivate(vault, scope.first, familyId ?: scope.second, dataset))
            }
            val whole = saved
                ?: if (vault.hasSnapshot(scope.first, familyId ?: scope.second, dataset)) throw SavedCopyUnreadableException()
                else return@withContext null
            val stored = if (refused.isEmpty()) whole else runCatching { withoutPeople(whole.first, refused.keys, dataset) }
                .getOrElse { throw SavedCopyUnreadableException() }?.let { it to whole.second } ?: return@withContext null
            val parsed = runCatching {
                if (decode != null) decode(stored.first)
                else gson.fromJson<T>(if (dataset == VaultDatasets.SUPPLEMENT_INTAKES) intakeRowsJson(stored.first) else stored.first, type.type) ?: throw SavedCopyUnreadableException()
            }.getOrElse { throw SavedCopyUnreadableException() } ?: return@withContext null
            if (vault.activeScope() != scope) return@withContext null
            if (lacksPrivate) observation?.recordPrivateLeftOut()
            Triple(filter(parsed), stored.second, stored.first)
        }
    }

    /** Network first while connected; once known offline, read the vault without touching Retrofit. */
    private suspend fun <T : Any> fallback(
        familyId: String?,
        dataset: String,
        type: TypeToken<T>,
        filter: (T) -> T = { it },
        onCached: ((Long, String) -> Unit)? = null,
        allowCached: Boolean = true,
        // Answers null when the stored copy does not cover this read, and throws when it can't be
        // read at all. Runs off the main thread.
        decode: ((String) -> T?)? = null,
        // The one person this read is about, if it is: a refused one is refused again, never "nothing recorded".
        memberId: String? = null,
        call: suspend () -> T,
    ): T {
        // `shortCircuit` is `offline` MINUS a retry the user asked for: on a retry, take the
        // network-first path below rather than answering from the snapshot, or "Try again" never
        // reaches the network and can only repeat the answer it was tapped on.
        if (allowCached && OfflineState.shortCircuit) {
            val saved = cached(familyId, dataset, type, filter, decode, memberId)
                ?: throw IOException("No saved $dataset data is available offline")
            OfflineState.markOffline(saved.second)
            onCached?.invoke(saved.second, saved.third)
            currentCoroutineContext()[ReadObservation]?.record(
                ReadFailure(ReadFailureKind.CONNECTION), saved.second,
            )
            return saved.first
        }

        val failure: Exception = try {
            // A read that never answers is a transport failure with extra steps. The socket
            // timeouts don't bound it (they're per-read inactivity timers, and DNS isn't covered
            // at all), so a network that associates but never routes — hospital Wi-Fi, one bar —
            // can hold a screen open indefinitely. Bound it here, once, for every vaulted read.
            val fresh = withTimeoutOrNull(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS) { call() }
            if (fresh != null) {
                // AUTOMATIC evidence, so the damped exit, never the authoritative `markOnline`: that
                // one forgets the flap history, so the dwell could never grow on a flapping link, and
                // it let a read issued BEFORE a stall end the episode that stall had just started.
                // The fresh answer is served either way; only the global flag waits for the dwell.
                OfflineState.markReachable()
                return fresh
            }
            // An InterruptedIOException, as boundedRead raises for its own deadline: with no
            // snapshot this IS what the screen is handed, and a plain IOException is not a
            // transport failure to `OfflinePolicy.isTransportFailure` — so the user was shown
            // "read timed out after 12000 ms" instead of "you're offline".
            java.io.InterruptedIOException("read timed out after ${OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS} ms")
        } catch (e: AppLockedException) {
            throw e
        } catch (e: IOException) {
            e
        } catch (e: HttpException) {
            // A proxy's 5xx, or an appliance's HTML 401/403, is "we could not reach DossierMD" —
            // the snapshot answers exactly as for a dropped connection. Anything DossierMD said
            // itself (a 4xx, a JSON 401/403) still surfaces unchanged.
            if (!OfflinePolicy.isUnreachable(e)) throw e
            e
        }
        if (!allowCached) throw failure
        val saved = try {
            cached(familyId, dataset, type, filter, decode, memberId)
        } catch (incomplete: IncompleteSavedCopyException) {
            // Known offline now, so a read that can use this copy gets it without waiting again.
            OfflineState.markOffline(null)
            throw incomplete
        } catch (unreadable: SavedCopyUnreadableException) {
            throw savedCopyFailure(failure, unreadable)
        } ?: throw failure
        OfflineState.markOffline(saved.second)
        onCached?.invoke(saved.second, saved.third)
        currentCoroutineContext()[ReadObservation]?.record(readFailure(failure), saved.second)
        return saved.first
    }

    // Lexicographic ISO window check (dates and datetimes share the sortable prefix).
    private fun inWindow(value: String?, start: String?, end: String?): Boolean {
        if (value == null) return start == null
        if (start != null && value < start) return false
        if (end != null && value.substring(0, minOf(value.length, end.length)) > end) return false
        return true
    }

    override suspend fun me(): Me =
        fallback(null, VaultDatasets.ME, object : TypeToken<Me>() {}) { delegate.me() }

    override suspend fun featureFlags(familyId: String?): Map<String, Boolean> =
        delegate.featureFlags(familyId) // Availability for work is always a live read.

    override suspend fun members(familyId: String): List<MemberDto> =
        fallback(familyId, VaultDatasets.MEMBERS, object : TypeToken<List<MemberDto>>() {}) {
            asked(familyId, null) { delegate.members(familyId) }
        }

    /** A live read of people, or of [memberId]: whom DossierMD answers for may be shown from a saved
     *  copy again, and one it refuses may not ([RefusedPeople]). */
    private suspend fun asked(familyId: String, memberId: String?, read: suspend () -> List<MemberDto>): List<MemberDto> {
        val owner = vault.activeScope()?.takeIf { it.second == familyId } ?: return read()
        val epoch = vault.refusedPeople.epoch
        val publication = publication()
        // Kept even when the screen that asked has gone.
        suspend fun note(change: () -> Unit) = withContext(NonCancellable + Dispatchers.IO) {
            if (publication == null) change() else publication.publish(change)
        }
        val people = try {
            read()
        } catch (error: HttpException) {
            if (memberId != null && OfflinePolicy.isPersonRefusal(error)) {
                note { vault.refusedPeople.refuse(owner.first, familyId, memberId, error.code()) }
            }
            throw error
        }
        note { vault.refusedPeople.answered(owner.first, familyId, people.map { it.id }, epoch) }
        return people
    }

    /** One person, served from the vaulted roster offline — the same dataset, so the person
     *  page, the log-reading flow and the history routes all resolve a member the one way. */
    override suspend fun member(familyId: String, memberId: String): MemberDto =
        fallback(
            familyId, VaultDatasets.MEMBERS, object : TypeToken<List<MemberDto>>() {},
            filter = { list -> list.filter { it.id == memberId } },
            memberId = memberId,
        ) { asked(familyId, memberId) { listOf(delegate.member(familyId, memberId)) } }
            .firstOrNull() ?: throw IOException("No saved copy of this person is available offline")

    // The single-record read projects the SAME scoped records snapshot; a missing row
    // is "no saved copy", never another record. Associations stay unvaulted (no fallback).
    override suspend fun record(familyId: String, recordId: String): RecordOut =
        fallback(
            familyId, VaultDatasets.RECORDS, object : TypeToken<List<RecordOut>>() {},
            filter = { rows -> rows.filter { it.id == recordId } },
            decode = { savedRecords(it).rows },
        ) { listOf(delegate.record(familyId, recordId)) }
            .firstOrNull() ?: throw IOException("No saved copy of this record is available offline")

    override suspend fun records(
        familyId: String,
        memberId: String?,
        limit: Int?,
        offset: Int?,
    ): List<RecordOut> = fallback(
        familyId, VaultDatasets.RECORDS, object : TypeToken<List<RecordOut>>() {},
        filter = { list -> list.filter { memberId == null || it.member_id == memberId } },
        decode = { savedRecords(it).rows },
        // A later page never comes from the copy: that would splice old rows into live ones.
        allowCached = (offset ?: 0) == 0,
        memberId = memberId,
    ) { delegate.records(familyId, memberId, limit, offset) }

    private fun savedRecords(json: String): RecordsSnapshot = gson.fromJson(json, RecordsSnapshot::class.java)

    /** Every record of one person, or of the whole family: every page live, or a saved copy that holds them all. One attempt covers
     *  every page: when a later one is late or lost, the whole copy answers inside the screen's own deadline. */
    suspend fun allRecords(familyId: String, memberId: String?): List<RecordOut> {
        var complete = false
        return fallback(
            familyId, VaultDatasets.RECORDS, object : TypeToken<List<RecordOut>>() {},
            filter = { list ->
                if (!complete) throw IncompleteSavedCopyException()
                list.filter { memberId == null || it.member_id == memberId }
            },
            decode = { json -> savedRecords(json).also { complete = it.complete && (memberId != null || it.people_left_out != true) }.rows },
            memberId = memberId,
        ) { com.dossiermd.ui.allRecordPages(delegate, familyId, memberId) }
    }

    override suspend fun careProviders(
        familyId: String,
        memberId: String?,
        limit: Int,
        cursor: String?,
    ): retrofit2.Response<List<CareProviderOut>> = pagedFallback(
        familyId, VaultDatasets.CARE_PROVIDERS, object : TypeToken<List<CareProviderOut>>() {}, cursor,
        filter = { list -> list.filter { memberId == null || it.member_id == memberId } },
        memberId = memberId,
    ) { delegate.careProviders(familyId, memberId, limit, cursor) }

    override suspend fun createCareProvider(familyId: String, body: CareProviderCreate, idempotencyKey: String?): CareProviderOut =
        delegate.createCareProvider(familyId, body, idempotencyKey).also { rowChanged(familyId, VaultDatasets.CARE_PROVIDERS, it.id, it) }

    override suspend fun createCareProvider(familyId: String, body: RequestBody, idempotencyKey: String?): CareProviderOut =
        delegate.createCareProvider(familyId, body, idempotencyKey).also { rowChanged(familyId, VaultDatasets.CARE_PROVIDERS, it.id, it) }

    override suspend fun updateCareProvider(familyId: String, providerId: String, body: CareProviderCreate): CareProviderOut =
        delegate.updateCareProvider(familyId, providerId, body).also { rowChanged(familyId, VaultDatasets.CARE_PROVIDERS, providerId, it) }

    override suspend fun deleteCareProvider(familyId: String, providerId: String) =
        rowDeleted(familyId, VaultDatasets.CARE_PROVIDERS, providerId) { delegate.deleteCareProvider(familyId, providerId) }

    /** An old phone number, allergy or dose is worse than none: the saved copy takes a confirmed change at
     *  once, then is read again. The change stands whatever happens here. */
    private suspend fun rowChanged(familyId: String, dataset: String, id: String, row: Any?) {
        withContext(NonCancellable + Dispatchers.IO) {
            runCatching {
                val userId = vault.activeScope()?.takeIf { it.second == familyId }?.first ?: return@runCatching
                val epoch = publication()
                val write = { vault.editRows(userId, familyId, dataset, id, row) }
                if (epoch == null) write() else epoch.publish(write)
            }
            // In here too: the screen may be gone by now, and the change still has to be read again.
            changed(dataset)
        }
    }

    private suspend fun rowDeleted(familyId: String, dataset: String, id: String, delete: suspend () -> Unit) {
        try {
            delete()
        } catch (error: HttpException) {
            // Already gone: the answer to an earlier delete was lost, or it was deleted elsewhere.
            if (OfflinePolicy.isApiRejection(error, setOf(404))) rowChanged(familyId, dataset, id, null)
            throw error
        }
        rowChanged(familyId, dataset, id, null)
    }

    override suspend fun createRecord(familyId: String, body: RecordCreate, idempotencyKey: String?): RecordOut =
        delegate.createRecord(familyId, body, idempotencyKey).also { rowChanged(familyId, VaultDatasets.RECORDS, it.id, it) }

    override suspend fun createRecord(familyId: String, body: RequestBody, idempotencyKey: String?): RecordOut =
        delegate.createRecord(familyId, body, idempotencyKey).also { rowChanged(familyId, VaultDatasets.RECORDS, it.id, it) }

    override suspend fun updateRecord(familyId: String, recordId: String, body: RequestBody): RecordOut =
        delegate.updateRecord(familyId, recordId, body).also { rowChanged(familyId, VaultDatasets.RECORDS, recordId, it) }

    override suspend fun deleteRecord(familyId: String, recordId: String) =
        rowDeleted(familyId, VaultDatasets.RECORDS, recordId) { delegate.deleteRecord(familyId, recordId) }

    override suspend fun addSupplement(familyId: String, body: SupplementCreate, idempotencyKey: String?): SupplementOut =
        delegate.addSupplement(familyId, body, idempotencyKey).also { rowChanged(familyId, VaultDatasets.SUPPLEMENTS, it.id, it) }

    override suspend fun addSupplement(familyId: String, body: RequestBody, idempotencyKey: String?): SupplementOut =
        delegate.addSupplement(familyId, body, idempotencyKey).also { rowChanged(familyId, VaultDatasets.SUPPLEMENTS, it.id, it) }

    override suspend fun updateSupplement(familyId: String, supplementId: String, body: RequestBody, idempotencyKey: String?): SupplementOut =
        delegate.updateSupplement(familyId, supplementId, body, idempotencyKey).also { rowChanged(familyId, VaultDatasets.SUPPLEMENTS, supplementId, it) }

    override suspend fun deleteSupplement(familyId: String, supplementId: String) =
        rowDeleted(familyId, VaultDatasets.SUPPLEMENTS, supplementId) { delegate.deleteSupplement(familyId, supplementId) }

    override suspend fun recordSupplyStock(familyId: String, supplementId: String, body: RequestBody, idempotencyKey: String?): SupplementOut =
        delegate.recordSupplyStock(familyId, supplementId, body, idempotencyKey).also { rowChanged(familyId, VaultDatasets.SUPPLEMENTS, supplementId, it) }

    override suspend fun deleteSupplyStock(familyId: String, supplementId: String, eventId: String): SupplementOut =
        delegate.deleteSupplyStock(familyId, supplementId, eventId).also { rowChanged(familyId, VaultDatasets.SUPPLEMENTS, supplementId, it) }

    /** An email can be filed with new or changed medications. The answer names them but does not hold them. */
    override suspend fun fileInboxItem(familyId: String, itemId: String, body: InboxFileRequest): InboxFileResult =
        delegate.fileInboxItem(familyId, itemId, body).also {
            if (!it.supplement_ids.isNullOrEmpty()) {
                vault.noteEdit(VaultDatasets.SUPPLEMENTS)
                changed(VaultDatasets.SUPPLEMENTS)
            }
        }

    override suspend fun supplements(
        familyId: String,
        memberId: String?,
        includeInactive: Boolean,
        kind: String?,
    ): List<SupplementOut> = fallback(
        familyId, VaultDatasets.SUPPLEMENTS, object : TypeToken<List<SupplementOut>>() {},
        memberId = memberId,
        filter = { list ->
            list.filter {
                (memberId == null || it.member_id == memberId) &&
                    (kind == null || it.kind == kind) &&
                    (includeInactive || it.active)
            }
        },
    ) { delegate.supplements(familyId, memberId, includeInactive, kind) }

    override suspend fun supplementIntakes(
        familyId: String,
        supplementId: String?,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int?,
        dayTimezone: String?,
    ): List<SupplementIntakeOut> =
        supplementIntakesCovered(familyId, supplementId, memberId, start, end, limit, dayTimezone).rows

    /**
     * The intake read with the coverage metadata of THIS answer. With [dayTimezone] a
     * timestamped row belongs to its day in that zone and a date-only row to its `taken_on`; a
     * saved snapshot keeps every matching known row (a lower bound, including rows whose day is
     * unreadable, so the nutrient reducer can mark itself incomplete) but certifies the zoned read
     * only when it was saved on exactly that basis and zone — the taken_on sweep never is.
     */
    suspend fun supplementIntakesCovered(
        familyId: String, supplementId: String? = null, memberId: String? = null,
        start: String? = null, end: String? = null, limit: Int? = null, dayTimezone: String? = null,
    ): IntakeHistoryRead {
        val today = com.dossiermd.ui.todayDate()
        val fetchStart = start ?: today.minusDays(366).toString()
        val fetchEnd = end ?: today.toString()
        var coverage: IntakeCoverage? = liveIntakeCoverage(fetchStart, fetchEnd, limit, dayTimezone)
        val rows = fallback(
        familyId, VaultDatasets.SUPPLEMENT_INTAKES, object : TypeToken<List<SupplementIntakeOut>>() {},
        onCached = { stamp, json ->
            val saved = savedIntakeCoverage(json, stamp)
            coverage = if (dayTimezone == null || saved.certifies(dayTimezone)) saved else null
        },
        memberId = memberId,
        filter = { list ->
            list.filter {
                (supplementId == null || it.supplement_id == supplementId) &&
                    (memberId == null || it.member_id == memberId) &&
                    if (dayTimezone == null) {
                        inWindow(it.taken_on, start, end)
                    } else {
                        val day = intakeEvidenceDay(it.taken_on, it.taken_at, dayTimezone)
                        day == null || inWindow(day, start, end)
                    }
            }
        },
    ) { delegate.supplementIntakes(familyId, supplementId, memberId, fetchStart, fetchEnd, limit, dayTimezone) }
        return IntakeHistoryRead(rows, coverage)
    }

    override suspend fun measurements(
        familyId: String,
        memberId: String?,
        metricType: String?,
        start: String?,
        end: String?,
        limit: Int?,
        offset: Int?,
        maxPoints: Int?,
        customMetric: String?,
        tz: String,
    ): List<MeasurementOut> {
        val window = com.dossiermd.ui.measurementRequestBounds(start, end, tz)
        return fallback(
        familyId, VaultDatasets.MEASUREMENTS, object : TypeToken<List<MeasurementOut>>() {},
        memberId = memberId,
        filter = { list ->
            list.filter {
                (memberId == null || it.member_id == memberId) &&
                    (metricType == null || it.metric_type == metricType) &&
                    (customMetric == null || it.custom_metric == customMetric) &&
                    inMeasurementWindow(it.measured_at, window.start, window.end)
            }
        },
    ) { delegate.measurements(familyId, memberId, metricType, window.start, window.end, limit, offset, maxPoints, customMetric, window.tz) }
    }

    /** The saved measurements are the last 90 days, so a saved answer is a whole index. */
    override suspend fun measurementIndex(familyId: String, memberId: String): MeasurementIndexOut {
        var complete = true
        val rows = fallback(
            familyId, VaultDatasets.MEASUREMENTS, object : TypeToken<List<MeasurementOut>>() {},
            memberId = memberId,
            filter = { list -> list.filter { it.member_id == memberId } },
            onCached = { _, _ -> complete = true },
        ) {
            val live = liveMeasurementIndex(delegate, familyId, memberId)
            complete = live.complete
            live.readings
        }
        return MeasurementIndexOut(complete, rows)
    }

    /** Offline: every saved reading of the person, so also the newest of each series. */
    override suspend fun latestMeasurements(familyId: String, memberId: String, activeDays: Int): List<MeasurementOut> =
        fallback(
            familyId, VaultDatasets.MEASUREMENTS, object : TypeToken<List<MeasurementOut>>() {},
            memberId = memberId,
            filter = { list -> list.filter { it.member_id == memberId } },
        ) { delegate.latestMeasurements(familyId, memberId, activeDays) }

    override suspend fun events(
        familyId: String,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int?,
        viewerTz: String?,
        includeOff: Boolean?,
    ): List<EventOut> = fallback(
        familyId, VaultDatasets.EVENTS, object : TypeToken<List<EventOut>>() {},
        memberId = memberId,
        filter = { list ->
            list.filter {
                (memberId == null || it.member_id == memberId) &&
                    inWindow(it.scheduled_for, start, end) &&
                    // The saved copy holds the reminders that are off; the server leaves them out by default.
                    (includeOff == true || !isReminderOff(it))
            }
        },
    ) { delegate.events(familyId, memberId, start, end, limit, viewerTz, includeOff) }

    override suspend fun doses(
        familyId: String,
        memberId: String?,
        kind: String?,
        start: String?,
        end: String?,
        limit: Int?,
    ): List<DoseLogOut> = fallback(
        familyId, VaultDatasets.DOSES, object : TypeToken<List<DoseLogOut>>() {},
        memberId = memberId,
        filter = { list ->
            list.filter {
                (memberId == null || it.member_id == memberId) &&
                    (kind == null || it.kind == kind) &&
                    inWindow(it.taken_at, start, end)
            }
        },
    ) { delegate.doses(familyId, memberId, kind, start, end, limit) }

    override suspend fun sleepEntries(
        familyId: String,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int?,
    ): List<SleepEntryOut> = fallback(
        familyId, VaultDatasets.SLEEP_ENTRIES, object : TypeToken<List<SleepEntryOut>>() {},
        memberId = memberId,
        filter = { list ->
            list.filter {
                (memberId == null || it.member_id == memberId) &&
                    inWindow(it.night_of, start, end)
            }
        },
    ) { delegate.sleepEntries(familyId, memberId, start, end, limit) }

    // --- DIY hubs. VaultSync refreshes lists and visible layouts;
    // visited lists/layouts and the last hub-data response also write through on LIVE success.
    // Re-resolving every hub in VaultSync would run the resolver N times per refresh. A draft
    // preview (`tiles`, no `hub_id`) is never vaulted and never served offline — editing is
    // online-only.

    override suspend fun conditionPackCatalog(familyId: String): ConditionPackCatalog {
        val owner = vault.activeScope()?.takeIf { it.second == familyId }
        val queue = owner?.let { vault.queue(it.first) }
        val epoch = publication()
        return fallback(familyId, VaultDatasets.CONDITION_PACK_CATALOG, object : TypeToken<ConditionPackCatalog>() {}) {
            delegate.conditionPackCatalog(familyId).also {
                if (owner != null && queue != null) rememberSnapshot(owner, queue, epoch, VaultDatasets.CONDITION_PACK_CATALOG, it)
            }
        }
    }

    override suspend fun memberHubs(familyId: String, memberId: String): List<HubSummaryOut> {
        val owner = vault.activeScope()?.takeIf { it.second == familyId }
        val queue = owner?.let { vault.queue(it.first) }
        val epoch = publication()
        return fallback(familyId, VaultDatasets.hubList(memberId), object : TypeToken<List<HubSummaryOut>>() {}, memberId = memberId) {
            val answers = com.dossiermd.ui.PrivateOmitted.answers("hubs")
            delegate.memberHubs(familyId, memberId).also {
                val omitted = com.dossiermd.ui.PrivateOmitted.answers("hubs") != answers
                if (owner != null && queue != null) rememberSnapshot(owner, queue, epoch, VaultDatasets.hubList(memberId), it, omitted)
            }
        }
    }

    override suspend fun hub(familyId: String, hubId: String): HubOut {
        val owner = vault.activeScope()?.takeIf { it.second == familyId }
        val queue = owner?.let { vault.queue(it.first) }
        val epoch = publication()
        return fallback(familyId, VaultDatasets.hubLayout(hubId), object : TypeToken<HubOut>() {}) {
            val answers = com.dossiermd.ui.PrivateOmitted.answers("hubs")
            delegate.hub(familyId, hubId).also {
                val omitted = com.dossiermd.ui.PrivateOmitted.answers("hubs") != answers
                if (owner != null && queue != null) rememberSnapshot(owner, queue, epoch, VaultDatasets.hubLayout(hubId), it, omitted)
            }
        }
    }

    // TWIN: iOS OfflineFallbackApi.hubData ↔ web useHubs.useHubData. A denial quarantines
    // every window/source for this reader/family/person, including across process restarts.
    // Fresh responses recover live access even if storage fails; offline access requires
    // both the fresh snapshot and its authorization marker to be persisted successfully.
    private fun hubAccess(owner: Pair<String, String>, memberId: String): HubAccessState? {
        vault.hubAccessStates.value[listOf(owner.first, owner.second, memberId)]?.let { return it }
        val key = VaultDatasets.hubAccess(memberId)
        val stored = vault.read(owner.first, owner.second, key)
        if (stored == null) {
            check(!vault.hasActiveSnapshot(key)) { "Hub access state is unavailable" }
            return null
        }
        return checkNotNull(gson.fromJson(stored.first, HubAccessState::class.java)).also {
            vault.setHubAccessState(owner.first, owner.second, memberId, it)
        }
    }

    /** What DossierMD said about a person, said again while it can't be reached. */
    private fun hubDenial(status: Int) = HttpException(retrofit2.Response.error<Any>(
        status, "{\"detail\":\"You don't have access to this.\"}".toResponseBody("application/json".toMediaType()),
    ))

    /** A personal target change makes every saved summary of the family stale (its policy). */
    private suspend fun retireSummaries(familyId: String) = withContext(Dispatchers.IO) {
        val owner = vault.activeScope()?.takeIf { it.second == familyId } ?: return@withContext
        val retire = { synchronized(vault) { if (vault.activeScope() == owner) MeasurementSummaryVault.invalidate(vault, owner.first, familyId) } }
        runCatching { publication()?.publish(retire) ?: retire() }
    }

    override suspend fun setMetricRange(familyId: String, body: com.dossiermd.data.MetricRangeUpsert): com.dossiermd.data.MetricRangeOut =
        delegate.setMetricRange(familyId, body).also { retireSummaries(familyId) }

    override suspend fun deleteMetricRange(familyId: String, rangeId: String) {
        delegate.deleteMetricRange(familyId, rangeId)
        retireSummaries(familyId)
    }

    /**
     * One EXACT summary scope, network-first. A successful answer is written
     * through as that scope's envelope (an answer without the series proves it absent: an empty
     * envelope). When DossierMD cannot be reached — or is already known unreachable — the saved
     * envelope for exactly this scope answers, with the global offline banner stamped at its
     * sync time; none is "Summary unavailable offline for this window". A typed refusal
     * (409/422, JSON 401/403) always surfaces: a cached summary never hides it.
     * TWIN: iOS OfflineFallbackApi.measurementSummaries(for:).
     */
    suspend fun measurementSummariesFor(familyId: String, scope: com.dossiermd.ui.SummaryScope): List<com.dossiermd.data.SeriesSummaryOut> {
        val call: suspend () -> List<com.dossiermd.data.SeriesSummaryOut> = {
            delegate.measurementsSummary(
                familyId, scope.memberId, scope.metric, scope.customMetric,
                start = scope.window.start, end = scope.window.end, tz = scope.window.tz,
                histBins = scope.histBins, agpSlots = scope.agpSlots,
            )
        }
        val stamp = vault.scopeStamp()
        val owner = stamp.scope?.takeIf { it.second == familyId } ?: return call()
        // Captured BEFORE the request: an invalidation while it is on the wire moves the epoch,
        // and the pre-change answer is then returned but never saved.
        val epoch = vault.summaryEpoch(owner.first, familyId)
        suspend fun saved(failure: Exception): List<com.dossiermd.data.SeriesSummaryOut> {
            val hit = withContext(Dispatchers.IO) {
                vault.refusedPeople.of(owner.first, familyId)[scope.memberId]?.let { throw personRefusal(it) }
                if (vault.scopeStamp() != stamp) null else MeasurementSummaryVault.read(vault, owner.first, familyId, scope)
            } ?: throw IOException(com.dossiermd.ui.SUMMARY_UNAVAILABLE_OFFLINE, failure)
            OfflineState.markOffline(hit.second)
            currentCoroutineContext()[ReadObservation]?.record(readFailure(failure), hit.second)
            return hit.first.summaries.orEmpty()
        }
        if (OfflineState.shortCircuit) return saved(IOException("Known offline"))
        val publication = publication()
        val failure: Exception = try {
            val fresh = withTimeoutOrNull(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS) { call() }
            if (fresh != null) {
                OfflineState.markReachable()
                val rows = listOfNotNull(com.dossiermd.ui.selectScopeSummary(fresh, scope))
                val envelope = summarySnapshotFor(familyId, scope, rows)
                // Only a complete current answer for this exact scope (or a proven-empty one) is saved.
                if (summarySnapshotMatches(envelope, familyId, scope)) withContext(Dispatchers.IO) {
                    val write = {
                        synchronized(vault) {
                            if (vault.scopeStamp() == stamp) MeasurementSummaryVault.save(vault, owner.first, familyId, listOf(scope to envelope), epoch)
                        }
                        Unit
                    }
                    runCatching { if (publication == null) write() else publication.publish(write) }
                }
                return fresh
            }
            java.io.InterruptedIOException("read timed out after ${OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS} ms")
        } catch (e: AppLockedException) {
            throw e
        } catch (e: IOException) {
            e
        } catch (e: HttpException) {
            if (!OfflinePolicy.isUnreachable(e)) throw e
            e
        }
        return saved(failure)
    }

    override suspend fun hubData(familyId: String, memberId: String, body: HubDataRequest): HubDataOut =
        hubDataRead(familyId, memberId, body).first

    // Carry the read's epoch to mounted consumers without adding local metadata to the API DTO.
    suspend fun hubDataRead(familyId: String, memberId: String, body: HubDataRequest): Pair<HubDataOut, String?> {
        val stamp = vault.scopeStamp()
        val owner = stamp.scope?.takeIf { it.second == familyId }
            ?: return delegate.hubData(familyId, memberId, body) to null
        val hubId = body.hub_id
        val preset = body.window?.preset
        val dataset = if (body.egress != true && hubId != null && preset != null)
            VaultDatasets.hubData(hubId, preset) else null
        val accessKey = VaultDatasets.hubAccess(memberId)
        val start = withContext(Dispatchers.IO) { synchronized(vault) {
            vault.requireScope(stamp)
            hubAccess(owner, memberId)
        } }
        val publication = publication()
        var fresh = false
        val answers = com.dossiermd.ui.PrivateOmitted.answers("hub-data/$hubId")
        try {
            val call: suspend () -> HubDataOut = {
                delegate.hubData(familyId, memberId, body).also { fresh = true }
            }
            val result = if (dataset == null) call() else fallback(
                familyId, dataset, object : TypeToken<HubDataOut>() {},
                allowCached = start == null || (start.denied == null && dataset in start.authorized),
                // Asked when the copy is about to be shown. Unlike a refused hub, a refused person is not
                // remembered here ([RefusedPeople]), so there is no saved copy rather than a refusal.
                decode = { json ->
                    if (memberId in vault.refusedPeople.of(owner.first, familyId)) null else gson.fromJson(json, HubDataOut::class.java)
                },
                call = call,
            )
            // Publish snapshot and its authorization together, off the UI thread. No delayed
            // write can reintroduce data from an epoch preceding a denial.
            withContext(Dispatchers.IO) {
                val publish = {
                    synchronized(vault) {
                        vault.requireScope(stamp)
                        val current = hubAccess(owner, memberId)
                        if (current?.epoch != start?.epoch) throw kotlinx.coroutines.CancellationException("Hub authorization changed")
                        if (!fresh) current?.denied?.let { throw hubDenial(it) }
                        if (fresh) {
                            val json = gson.toJson(result)
                            val stored = dataset != null && json.toByteArray(Charsets.UTF_8).size <= HUB_DATA_VAULT_MAX_CHARS &&
                                runCatching {
                                    VaultSync.writeCopy(vault, owner.first, familyId, dataset, json,
                                        omitted = com.dossiermd.ui.PrivateOmitted.answers("hub-data/$hubId") != answers,
                                        resource = "hub-data/$hubId")
                                }.isSuccess
                            if (current != null) {
                                // A cache failure cannot revoke this live response. Keep unsaved
                                // windows quarantined until both writes succeed (Swift twin).
                                val recovered = current.copy(denied = null)
                                val authorized = recovered.copy(authorized = if (stored) recovered.authorized + dataset!! else recovered.authorized)
                                val persisted = runCatching { vault.write(owner.first, familyId, accessKey, gson.toJson(authorized)) }.isSuccess
                                vault.setHubAccessState(owner.first, familyId, memberId, if (persisted) authorized else recovered)
                            }
                        }
                    }
                    Unit
                }
                // Keep the established scope-switch behavior: stale reads cannot write.
                if (vault.scopeStamp() == stamp) {
                    if (publication == null) publish() else publication.publish(publish)
                    // Validate even when the publication guard retired without running publish.
                    synchronized(vault) {
                        vault.requireScope(stamp)
                        if (hubAccess(owner, memberId)?.epoch != start?.epoch)
                            throw kotlinx.coroutines.CancellationException("Hub authorization changed")
                    }
                }
            }
            return result to start?.epoch
        } catch (error: Exception) {
            if (error is kotlinx.coroutines.CancellationException) throw error
            withContext(Dispatchers.IO) { synchronized(vault) {
                vault.requireScope(stamp)
                val current = hubAccess(owner, memberId)
                if (current?.epoch != start?.epoch) throw kotlinx.coroutines.CancellationException("Hub authorization changed")
                if (error is HttpException && OfflinePolicy.isApiRejection(error)) {
                    val denied = HubAccessState(UUID.randomUUID().toString(), error.code(), emptySet())
                    vault.setHubAccessState(owner.first, familyId, memberId, denied)
                    // A full disk must not turn a denial into cache permission or mask the 403.
                    runCatching { vault.write(owner.first, familyId, accessKey, gson.toJson(denied)) }
                } else current?.denied?.let { throw hubDenial(it) }
            } }
            throw error
        }
    }

    private fun rememberSnapshot(
        owner: Pair<String, String>, queue: OfflineQueue, epoch: VaultRefreshGuard?,
        dataset: String, fresh: Any, omitted: Boolean = false,
    ) {
        val (userId, familyId) = owner
        writeScope.launch {
            runCatching {
                val json = gson.toJson(fresh)
                if (json.toByteArray(Charsets.UTF_8).size > HUB_DATA_VAULT_MAX_CHARS) return@runCatching
                val write = {
                    vault.publishForQueue(queue, userId, familyId) {
                        VaultSync.writeCopy(vault, userId, familyId, dataset, json, omitted)
                    }
                    Unit
                }
                if (epoch == null) write() else epoch.publish(write)
            }
        }
    }

    override suspend fun notifications(familyId: String): List<NotificationOut> =
        fallback(familyId, VaultDatasets.NOTIFICATIONS, object : TypeToken<List<NotificationOut>>() {}) {
            delegate.notifications(familyId)
        }

    // --- daily-tracker lists (bounded windows; see VaultSync) --------------------------------

    override suspend fun journalEntries(
        familyId: String,
        memberId: String,
        start: String?,
        end: String?,
    ): List<JournalEntryOut> = fallback(
        familyId, VaultDatasets.JOURNAL_ENTRIES, object : TypeToken<List<JournalEntryOut>>() {},
        memberId = memberId,
        filter = { list -> list.filter { it.member_id == memberId && inWindow(it.entry_date, start, end) } },
    ) { delegate.journalEntries(familyId, memberId, start, end) }
        .map { com.dossiermd.security.VaultCustody.decryptJournalEntry(it, familyId, memberId) }

    override suspend fun cycleLogs(
        familyId: String,
        memberId: String?,
        since: String?,
        limit: Int?,
        intimacyOnly: Boolean?,
        until: String?,
    ): List<CycleLogOut> = fallback(
        familyId, VaultDatasets.CYCLE_LOGS, object : TypeToken<List<CycleLogOut>>() {},
        memberId = memberId,
        filter = { list ->
            list.filter { (memberId == null || it.member_id == memberId) && inWindow(it.logged_on, since, until) }
        },
    ) { delegate.cycleLogs(familyId, memberId, since, limit, intimacyOnly, until) }

    // History pages: online, the live page and its `X-Next-Cursor` pass through untouched;
    // served from the vault, the snapshot is ONE terminal page (no cursor). A continuation (a
    // cursor) is never answered from the snapshot — its rows were already served as page one.
    private suspend fun <T> pagedFallback(
        familyId: String,
        dataset: String,
        type: TypeToken<List<T>>,
        cursor: String?,
        filter: (List<T>) -> List<T>,
        decode: ((String) -> List<T>?)? = null,
        memberId: String? = null,
        call: suspend () -> retrofit2.Response<List<T>>,
    ): retrofit2.Response<List<T>> {
        var live: retrofit2.Response<List<T>>? = null
        val answered = fallback(familyId, dataset, type, filter = filter, allowCached = cursor == null, decode = decode, memberId = memberId) {
            val answer = call()
            if (!answer.isSuccessful) throw HttpException(answer)
            live = answer
            answer.body().orEmpty()
        }
        return live ?: retrofit2.Response.success(answered)
    }

    override suspend fun newbornLogs(
        familyId: String,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int,
        cursor: String?,
    ): retrofit2.Response<List<NewbornLogOut>> = pagedFallback(
        familyId, VaultDatasets.NEWBORN_LOGS, object : TypeToken<List<NewbornLogOut>>() {}, cursor,
        memberId = memberId,
        filter = { list -> list.filter { (memberId == null || it.member_id == memberId) && inWindow(it.started_at, start, end) } },
    ) { delegate.newbornLogs(familyId, memberId, start, end, limit, cursor) }

    override suspend fun episodes(
        familyId: String,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int,
        cursor: String?,
    ): retrofit2.Response<List<EpisodeOut>> = pagedFallback(
        familyId, VaultDatasets.EPISODES, object : TypeToken<List<EpisodeOut>>() {}, cursor,
        memberId = memberId,
        filter = { list ->
            list.filter { (memberId == null || it.member_id == memberId) && inWindow(it.started_at, start, end) }
        },
    ) { delegate.episodes(familyId, memberId, start, end, limit, cursor) }

    // The stored diary answers only for days it holds: any other day is "not saved", never empty.
    // A read with an open start or end asks for days no copy holds.
    private fun readableFood(json: String): FoodSnapshot = foodSnapshot(json) ?: throw SavedCopyUnreadableException()


    private fun foodCovering(json: String, start: String?, end: String?): FoodSnapshot? =
        readableFood(json).takeIf { start != null && end != null && start >= it.start && end <= it.end }

    override suspend fun foodEntries(
        familyId: String,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int,
        cursor: String?,
    ): retrofit2.Response<List<FoodEntryOut>> = pagedFallback(
        familyId, VaultDatasets.FOOD_ENTRIES, object : TypeToken<List<FoodEntryOut>>() {}, cursor,
        memberId = memberId,
        filter = { list -> list.filter { (memberId == null || it.member_id == memberId) && inWindow(it.logged_on, start, end) } },
        decode = { foodCovering(it, start, end)?.rows },
    ) { delegate.foodEntries(familyId, memberId, start, end, limit, cursor) }

    /**
     * The whole diary from [start] to [end], or from the first day the saved copy holds: a day inside
     * the copy stays readable when the look-back behind it is not. [end] itself must be covered.
     * [partial] accepts whichever rows there are: a saved copy from an earlier day, or the newest
     * pages when an older one fails. Everyone else gets the failure.
     * TWIN: iOS OfflineFallbackApi.foodHistory.
     */
    suspend fun foodHistory(
        familyId: String, memberId: String, start: String, end: String, partial: Boolean = false,
    ): FoodHistoryRead {
        val asOf = System.currentTimeMillis()
        var stored: FoodSnapshot? = null
        var savedAt: Long? = null
        var first: HistoryPage<FoodEntryOut>? = null
        val rows = fallback(
            familyId, VaultDatasets.FOOD_ENTRIES, object : TypeToken<List<FoodEntryOut>>() {},
            memberId = memberId,
            filter = { list -> list.filter { it.member_id == memberId && inWindow(it.logged_on, start, end) } },
            onCached = { stamp, _ -> savedAt = stamp },
            decode = { json -> (if (partial) readableFood(json) else foodCovering(json, end, end))?.also { stored = it }?.rows },
        ) {
            delegate.foodEntries(familyId, memberId, start, end, HISTORY_PAGE_LIMIT, null).historyPage()
                .also { first = it }.items
        }
        val copy = stored
        if (copy != null) return FoodHistoryRead(rows, maxOf(start, copy.start), copy.fetched_at, savedAt,
            copy.edits.orEmpty().map { edit -> edit.copy(added = edit.added.filter { it.member_id == memberId && inWindow(it.logged_on, start, end) }) })
        // The later pages, each with its own deadline: a long history on a slow link is not offline.
        val live = collectHistoryWindow<FoodEntryOut>({ it.id }) { cursor ->
            if (cursor == null) first!! else foodEntries(familyId, memberId, start, end, HISTORY_PAGE_LIMIT, cursor).historyPage()
        }
        return FoodHistoryRead(if (partial) live.items else live.completeOrThrow(), start, asOf)
    }

    override suspend fun deleteFood(familyId: String, entryId: String) {
        try {
            delegate.deleteFood(familyId, entryId)
        } catch (error: HttpException) {
            // Already gone: the answer to an earlier delete was lost, or it was deleted elsewhere.
            if (OfflinePolicy.isApiRejection(error, setOf(404))) removeSavedFood(familyId, entryId)
            throw error
        }
        removeSavedFood(familyId, entryId)
    }

    private suspend fun removeSavedFood(familyId: String, entryId: String) =
        foodChanged(familyId, FoodEdit(System.currentTimeMillis(), removed = entryId))

    override suspend fun logFoodBatch(familyId: String, body: FoodEntryBatch, idempotencyKey: String?): FoodBatchCreateResult =
        delegate.logFoodBatch(familyId, body, idempotencyKey).also { batchLogged(familyId, it) }

    override suspend fun logFoodBatch(familyId: String, body: RequestBody, idempotencyKey: String?): FoodBatchCreateResult =
        delegate.logFoodBatch(familyId, body, idempotencyKey).also { batchLogged(familyId, it) }

    // A replayed answer has no rows: only the next read holds them.
    private suspend fun batchLogged(familyId: String, answer: FoodBatchCreateResult) =
        foodChanged(familyId, (answer as? FoodBatchCreateResult.Created)?.let { FoodEdit(System.currentTimeMillis(), added = it.entries) })

    /** DossierMD confirmed a food write that is not a capture: the saved copy takes it at once, then
     *  is read again. The write stands whatever happens here. */
    private suspend fun foodChanged(familyId: String, edit: FoodEdit?) {
        if (edit != null) withContext(NonCancellable + Dispatchers.IO) {
            runCatching {
                val userId = vault.activeScope()?.takeIf { it.second == familyId }?.first ?: return@runCatching
                val epoch = publication()
                val write = { vault.editFood(userId, familyId, edit) }
                if (epoch == null) write() else epoch.publish(write)
                if (edit.removed != null) vault.queue(userId).forgetDeleted(familyId, edit.removed)
            }
        }
        changed(VaultDatasets.FOOD_ENTRIES)
    }

    override suspend fun voiceIntentApplyBatch(familyId: String, idempotencyKey: String, body: RequestBody): VoiceApplyBatchOut =
        delegate.voiceIntentApplyBatch(familyId, idempotencyKey, body).also { answer ->
            // A replayed answer does not say what it wrote.
            if (answer.idempotent_replay || answer.results.any { it.resource == "nutrition" }) changed(VaultDatasets.FOOD_ENTRIES)
        }

    override suspend fun pregnancies(
        familyId: String,
        memberId: String?,
        limit: Int,
        cursor: String?,
    ): retrofit2.Response<List<PregnancyOut>> = pagedFallback(
        familyId, VaultDatasets.PREGNANCIES, object : TypeToken<List<PregnancyOut>>() {}, cursor,
        memberId = memberId,
        filter = { list -> list.filter { memberId == null || it.member_id == memberId } },
    ) { delegate.pregnancies(familyId, memberId, limit, cursor) }

    override suspend fun pregnancyLogs(
        familyId: String,
        pregnancyId: String,
        start: String?,
        end: String?,
        limit: Int,
        cursor: String?,
    ): retrofit2.Response<List<PregnancyLogOut>> = pagedFallback(
        familyId, VaultDatasets.PREGNANCY_LOGS, object : TypeToken<List<PregnancyLogOut>>() {}, cursor,
        filter = { list -> list.filter { it.pregnancy_id == pregnancyId && inWindow(it.started_at, start, end) } },
    ) { delegate.pregnancyLogs(familyId, pregnancyId, start, end, limit, cursor) }

    override suspend fun dailyCheckins(familyId: String, memberId: String): List<DailyCheckinOut> = fallback(
        familyId, VaultDatasets.DAILY_CHECKINS, object : TypeToken<List<DailyCheckinOut>>() {},
        memberId = memberId,
        filter = { list -> list.filter { it.member_id == memberId } },
    ) { delegate.dailyCheckins(familyId, memberId) }

    override suspend fun standTests(f: String, m: String): List<StandTestOut> = fallback(
        f, VaultDatasets.STAND_TESTS, object : TypeToken<List<StandTestOut>>() {},
        memberId = m,
        filter = { list -> list.filter { it.member_id == m } },
    ) { delegate.standTests(f, m) }
}

/** The live index read, or the plain read while the server's limiter is down or on an older server without it. A window too dense for
 *  either is refused (`raw_window_too_large`), and each caller answers that. TWIN: iOS OfflineFallbackApi. */
internal suspend fun liveMeasurementIndex(api: ApiService, familyId: String, memberId: String): MeasurementIndexOut =
    try {
        api.measurementIndex(familyId, memberId)
    } catch (error: HttpException) {
        // The index needs the server's limiter; the plain read does not. TWIN: web `listMeasurementIndex`.
        val limiterDown = error.code() == 503 && com.dossiermd.ui.httpDetailCode(error) == "security_store_unavailable"
        // An older self-hosted server has no index route: 405, because the path reads as a measurement's ID.
        if (!limiterDown && error.code() != 405) throw error
        // Thinned, so never whole: the series on screen is still read on its own.
        MeasurementIndexOut(false, api.measurements(familyId, memberId, maxPoints = 1000))
    }

/** Measurement-only predicate; civil-date domains retain inWindow. TWIN: iOS OfflineFallbackApi. */
internal fun inMeasurementWindow(value: String, start: String?, end: String?): Boolean {
    fun instant(s: String) = runCatching { java.time.OffsetDateTime.parse(s).toInstant() }.getOrNull()
    val at = instant(value) ?: return false
    return (start == null || instant(start)?.let { at >= it } == true) &&
        (end == null || instant(end)?.let { at < it } == true)
}
