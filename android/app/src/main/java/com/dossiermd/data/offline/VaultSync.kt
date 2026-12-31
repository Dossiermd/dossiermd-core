package com.dossiermd.data.offline

import com.google.gson.JsonArray
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import com.dossiermd.data.ApiService
import com.dossiermd.data.AppGson
import com.dossiermd.data.MemberDto
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.Session
import com.dossiermd.data.careProviderHistory
import com.dossiermd.data.episodeHistory
import com.dossiermd.data.foodEntryHistory
import com.dossiermd.data.newbornLogHistory
import com.dossiermd.data.pregnancyHistory
import com.dossiermd.data.pregnancyLogHistory
import com.dossiermd.ui.canReadJournal
import java.time.LocalDate
import java.time.ZoneOffset
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withTimeoutOrNull
import retrofit2.HttpException

/**
 * Refreshes the offline vault: re-GETs each dataset in the table
 * for the active family and rewrites its file. Per-dataset failures are swallowed — a failed
 * fetch leaves the previous file untouched, so the snapshot only ever moves forward.
 *
 * MUST be fed the RAW Retrofit client ([com.dossiermd.data.DossierMDRepository.rawApi]), never
 * the [OfflineFallbackApi] wrapper — otherwise an offline "fetch" would be served from the vault
 * and re-written as freshly synced, silently re-stamping stale data.
 */
object VaultSync {
    private val gson = AppGson

    /** Stall backstop for ONE dataset fetch in the sweep — [OfflinePolicy.LONG_REQUEST_DEADLINE_MS],
     *  not a latency target: a big measurements dataset on a slow link that keeps moving must still
     *  finish. Expiry is a per-dataset failure like any other: that file keeps its previous copy and
     *  the sweep goes on. A var only as a test seam. */
    internal var fetchDeadlineMs: Long = OfflinePolicy.LONG_REQUEST_DEADLINE_MS

    /** Windows mirroring the design table: intakes 30d; the rest use the server's default
     *  windows (measurements 90d + LTTB downsample to 1000 points). */
    private const val INTAKE_LOOKBACK_DAYS = 30L
    private const val MEASUREMENT_MAX_POINTS = 1000

    /** Visible hub layouts vaulted per person — each GET is a server decrypt on every refresh. */
    const val HUB_LAYOUT_VAULT_CAP = 20

    // Daily-tracker windows: the recent history a logging screen
    // needs to open offline and merge its queued rows into — not an archive.
    private const val JOURNAL_LOOKBACK_DAYS = 30L
    private const val CYCLE_LOOKBACK_DAYS = 365L
    private const val NEWBORN_LOOKBACK_DAYS = 30L
    private const val EPISODE_LOOKBACK_DAYS = 90L
    private const val PREGNANCY_LOG_LOOKBACK_DAYS = 90L
    private const val CHECKIN_LOOKBACK_DAYS = 30L
    private const val STAND_TEST_LOOKBACK_DAYS = 30L
    // Holds the 30 days Trends reads. TWIN: iOS VaultSync.FOOD_LOOKBACK_DAYS.
    internal const val FOOD_LOOKBACK_DAYS = 30L

    /** Datasets whose confirmed change retires every saved measurement summary. */
    private val SUMMARY_DEPENDENCIES = setOf(VaultDatasets.MEASUREMENTS, VaultDatasets.RECORDS, VaultDatasets.MEMBERS)

    /** One sweep request shape: all series at the label options, glucose also with its profile. */
    internal data class SummarySweepOption(val metric: String?, val histBins: Int, val agpSlots: Int)

    // TWIN: iOS VaultSync.summarySweepOptions. These are the options the screens actually request.
    internal val SUMMARY_SWEEP_OPTIONS = listOf(
        SummarySweepOption(null, com.dossiermd.ui.SUMMARY_HIST_BINS, 0),
        SummarySweepOption("blood_glucose", com.dossiermd.ui.SUMMARY_HIST_BINS, com.dossiermd.ui.SUMMARY_AGP_SLOTS),
    )

    /** The current and previous 14 account days, in the account's zone (half-open windows). */
    internal fun summarySweepWindows(
        today: LocalDate = LocalDate.now(com.dossiermd.ui.displayZone()),
        zone: java.time.ZoneId = com.dossiermd.ui.displayZone(),
    ): List<com.dossiermd.ui.MeasurementWindow> = listOf(
        com.dossiermd.ui.measurementFetchBounds(com.dossiermd.ui.TimeRangeSel("custom", today.minusDays(13).toString(), today.toString()), zone),
        com.dossiermd.ui.measurementFetchBounds(com.dossiermd.ui.TimeRangeSel("custom", today.minusDays(27).toString(), today.minusDays(14).toString()), zone),
    )

    /** One bounded fetch whose failure is "no answer" — the sweep's own cancellation still ends it. */
    private suspend fun <T> attemptOrNull(fetch: suspend () -> T): T? = try {
        withTimeoutOrNull(fetchDeadlineMs) { fetch() }
    } catch (cancelled: CancellationException) { throw cancelled
    } catch (_: Exception) { null }

    /** Lower bound for instant-stamped rows, compared lexicographically like the read fallback. */
    private fun sinceInstantUtc(days: Long): String =
        com.dossiermd.ui.todayDate().minusDays(days).atStartOfDay(ZoneOffset.UTC).toInstant().toString()

    /**
     * The whole-family fetch for ONE dataset — the single definition [refresh] and
     * [refreshDataset] both use, so a window can never be right in the full sweep and wrong in
     * the after-a-write top-up.
     *
     * Returns null for the datasets that need more than (api, family): the roster-shaped ones
     * (journal, check-ins, stand tests — one request per person, journal permission-gated) and
     * pregnancy logs (which need the pregnancy list first). Those ride the full [refresh]; the
     * journal additionally has a single-dataset path of its own, [fetchRosterDataset].
     */
    private suspend fun fetchFamilyDataset(api: ApiService, fid: String, dataset: String): Any? =
        when (dataset) {
            VaultDatasets.RECORDS -> fetchRecordsSnapshot(api, fid)
            VaultDatasets.CARE_PROVIDERS -> api.careProviderHistory(fid).completeOrThrow()
            VaultDatasets.CONDITION_PACK_CATALOG -> api.conditionPackCatalog(fid)
            // Full stack incl. inactive; the fallback re-applies each caller's filters.
            VaultDatasets.SUPPLEMENTS -> api.supplements(fid, includeInactive = true)
            VaultDatasets.SUPPLEMENT_INTAKES ->
                fetchIntakeSnapshot(api, fid)
            VaultDatasets.MEASUREMENTS -> api.measurements(fid, maxPoints = MEASUREMENT_MAX_POINTS)
            VaultDatasets.EVENTS -> api.events(fid, includeOff = true)
            VaultDatasets.DOSES -> api.doses(fid)
            VaultDatasets.SLEEP_ENTRIES -> api.sleepEntries(fid)
            VaultDatasets.NOTIFICATIONS -> api.notifications(fid)
            VaultDatasets.CYCLE_LOGS ->
                api.cycleLogs(fid, since = com.dossiermd.ui.todayDate().minusDays(CYCLE_LOOKBACK_DAYS).toString())
            // History pages: the server-side window, every page, and a dataset is
            // published ONLY when it was read to its end — `completeOrThrow` keeps the previous
            // snapshot untouched otherwise (a prefix must never stand in for the history).
            VaultDatasets.NEWBORN_LOGS ->
                api.newbornLogHistory(fid, start = sinceInstantUtc(NEWBORN_LOOKBACK_DAYS)).completeOrThrow()
            VaultDatasets.EPISODES ->
                api.episodeHistory(fid, start = sinceInstantUtc(EPISODE_LOOKBACK_DAYS)).completeOrThrow()
            VaultDatasets.FOOD_ENTRIES -> fetchFoodSnapshot(api, fid)
            else -> null
        }

    // TWIN: iOS VaultSync.fetchIntakeSnapshot. Capture the calendar before the request starts.
    internal suspend fun fetchIntakeSnapshot(api: ApiService, fid: String, day: LocalDate = com.dossiermd.ui.todayDate()): IntakeSnapshot {
        val start = day.minusDays(INTAKE_LOOKBACK_DAYS).toString()
        val rows = api.supplementIntakes(fid, start = start, end = day.toString())
        // Explicitly taken_on: this snapshot never certifies an account-day (zoned) read.
        return IntakeSnapshot(rows, IntakeCoverage(start, day.minusDays(1).toString(), INTAKE_BASIS_TAKEN_ON))
    }

    // TWIN: iOS VaultSync.fetchFoodSnapshot. Account days, as the diary's own screens count them;
    // calendar and clock are captured before the request starts.
    internal suspend fun fetchFoodSnapshot(
        api: ApiService, fid: String, day: LocalDate = com.dossiermd.ui.todayDate(), now: Long = System.currentTimeMillis(),
    ): FoodSnapshot {
        val start = day.minusDays(FOOD_LOOKBACK_DAYS).toString()
        val end = day.toString()
        return FoodSnapshot(api.foodEntryHistory(fid, null, start = start, end = end).completeOrThrow(), start, end, now)
    }

    /**
     * The roster-shaped datasets, which need the member list before they can be fetched at all —
     * the half [fetchFamilyDataset] returns null for. Only the journal is wired: it is the one
     * whose staleness DESTROYS data (a whole-day PUT built on a snapshot taken at sign-in replaces
     * an entry written since), so it may not wait for the next throttled sweep.
     *
     * The full sweep pre-filters the roster with [canReadJournal] to save requests. A single-dataset
     * top-up has no role in scope, so it lets the server's 403 be the authority instead — the same
     * snapshot, one wasted request per journal that isn't ours to read. The linked-in exclusion is
     * the full sweep's, verbatim: another unit's person is never fetched.
     */
    private suspend fun fetchRosterDataset(api: ApiService, fid: String, dataset: String): Any? =
        when (dataset) {
            VaultDatasets.JOURNAL_ENTRIES -> {
                val today = com.dossiermd.ui.todayDate()
                api.members(fid).filter { it.linked_unit_name == null }.flatMap { m ->
                    try {
                        api.journalEntries(
                            fid,
                            m.id,
                            start = today.minusDays(JOURNAL_LOOKBACK_DAYS).toString(),
                            end = today.toString(),
                        )
                    } catch (denied: HttpException) {
                        if (denied.code() == 403) emptyList() else throw denied
                    }
                }
            }
            else -> null
        }

    /**
     * The vault dataset a successful quick-log has just invalidated, or null when that kind has no
     * snapshot to keep fresh (intimacy and workouts are not vaulted) or when
     * its dataset is roster-shaped and unwired (see [fetchRosterDataset]).
     *
     * The offline vault design lists "after any successful mutation of a vaulted dataset" as a
     * refresh trigger, and it was the one trigger nothing implemented: a reading typed a minute
     * before losing signal was absent from the snapshot, so Home and Track went offline showing a
     * copy older than what the user had just entered.
     */
    fun datasetForQuickLog(kind: String): String? = when (kind) {
        "measurement" -> VaultDatasets.MEASUREMENTS
        "dose" -> VaultDatasets.DOSES
        "sleep" -> VaultDatasets.SLEEP_ENTRIES
        "supplement_intake" -> VaultDatasets.SUPPLEMENT_INTAKES
        "journal_entry" -> VaultDatasets.JOURNAL_ENTRIES
        "cycle_log" -> VaultDatasets.CYCLE_LOGS
        "newborn_log" -> VaultDatasets.NEWBORN_LOGS
        "episode" -> VaultDatasets.EPISODES
        "checkin" -> VaultDatasets.DAILY_CHECKINS
        "stand_test" -> VaultDatasets.STAND_TESTS
        "pregnancy_log" -> VaultDatasets.PREGNANCY_LOGS
        // Logging a saved meal writes a diary entry.
        "food_entry", "meal_preset_log" -> VaultDatasets.FOOD_ENTRIES
        else -> null
    }

    /**
     * Re-snapshot ONE dataset, bypassing the whole-vault throttle.
     *
     * MUST be fed the RAW client for the same reason [refresh] must. A failure leaves the previous
     * file untouched — the snapshot only ever moves forward.
     */
    suspend fun refreshDataset(
        api: ApiService, vault: OfflineVault, uid: String, fid: String, dataset: String,
        publication: VaultRefreshGuard? = null,
    ): Boolean {
        if (publication?.active == false || vault.activeScope() != (uid to fid)) return true
        // A confirmed measurement (or record/roster) change makes every saved summary of
        // this family stale. Retired BEFORE the refetch, so a failed refetch cannot leave them.
        if (dataset in SUMMARY_DEPENDENCIES) {
            val retire = { if (vault.activeScope() == (uid to fid)) MeasurementSummaryVault.invalidate(vault, uid, fid) }
            runCatching { if (publication == null) synchronized(vault) { retire() } else publication.publish { synchronized(vault) { retire() } } }
        }
        // A fetch past [fetchDeadlineMs] leaves the previous file, like any other failure.
        val answers = com.dossiermd.ui.PrivateOmitted.answers(resourceOf(dataset))
        val edits = vault.edits(dataset)
        val fetched = withTimeoutOrNull(fetchDeadlineMs) {
            fetchFamilyDataset(api, fid, dataset) ?: fetchRosterDataset(api, fid, dataset)
        } ?: return false
        val omitted = com.dossiermd.ui.PrivateOmitted.answers(resourceOf(dataset)) != answers
        val json = gson.toJson(fetched)
        currentCoroutineContext().ensureActive()
        // Under [publication], so a wipe waits for a write already sealing rather than being undone
        // by it (see [refresh]).
        val write = { if (vault.activeScope() == (uid to fid)) writeCopy(vault, uid, fid, dataset, json, omitted, edits = edits) }
        if (publication == null) write() else publication.publish(write)
        reconcileCaptures(vault, uid, fid, dataset, json)
        return true
    }

    /**
     * The whole-vault sweep. Returns how many datasets it wrote — none means nothing was refreshed,
     * which the repository's throttle must not count as a refresh.
     *
     * [publication] is the caller's own guard (the recovery loop's); [epoch] is the repository's
     * guard for the current sign-in, which every write also goes through. `OfflineVault.write` seals
     * BEFORE it creates the file, so a scope check made first cannot see a wipe that lands during
     * the seal: holding the epoch across the write is what makes the wipe (which retires it) wait
     * for that write instead of being undone by it.
     */
    suspend fun refresh(
        api: ApiService, vault: OfflineVault, session: Session, publication: VaultRefreshGuard? = null,
        queueOwner: OfflineQueue? = null, epoch: VaultRefreshGuard? = null, mePublication: VaultRefreshGuard? = null,
    ): Int {
        val uid = session.me.id
        val fid = session.activeFamilyId
        var written = 0
        // Point the offline cold-start path at this (user, family) before any fetch.
        fun publish(write: () -> Unit) {
            val guarded = {
                if (queueOwner != null) vault.publishForQueue(queueOwner, uid, fid, write)
                else if (publication == null) write() else publication.publish(write)
                Unit
            }
            if (epoch == null) guarded() else epoch.publish(guarded)
        }
        currentCoroutineContext().ensureActive()
        runCatching { publish { vault.setActiveScope(uid, fid) } }
        showPrivateOmitted(vault, uid, fid)

        suspend fun put(dataset: String, fetch: suspend () -> Any) {
            currentCoroutineContext().ensureActive()
            if (publication?.active == false || epoch?.active == false) return
            if (queueOwner != null && !vault.publishForQueue(queueOwner, uid, fid) {}) return
            try {
                // withTimeoutOrNull + a throw, never withTimeout: its TimeoutCancellationException
                // would be taken for the sweep's own cancellation below and end the whole sweep.
                val answers = com.dossiermd.ui.PrivateOmitted.answers(resourceOf(dataset))
                val edits = vault.edits(dataset)
                val fetched = withTimeoutOrNull(fetchDeadlineMs) { fetch() }
                    ?: throw java.io.InterruptedIOException("$dataset fetch timed out after $fetchDeadlineMs ms")
                val omitted = com.dossiermd.ui.PrivateOmitted.answers(resourceOf(dataset)) != answers
                val json = gson.toJson(fetched)
                currentCoroutineContext().ensureActive()
                // A wipe that finished while this fetch was on the wire leaves no scope. Writing now
                // would re-create a dataset file — and mint a fresh Keystore key to seal it — for an
                // account that has signed out.
                publish {
                    val write = { if (vault.activeScope() == (uid to fid)) { writeCopy(vault, uid, fid, dataset, json, omitted, edits = edits); written++ }; Unit }
                    // TWIN: iOS VaultSync.put. A profile save supersedes only this sweep's ME.
                    if (dataset == VaultDatasets.ME && mePublication != null) mePublication.publish(write) else write()
                }
                reconcileCaptures(vault, uid, fid, dataset, json)
            } catch (cancelled: CancellationException) { throw cancelled
            } catch (_: Exception) { /* keep the last successful dataset */ }
        }
        // The roster this refresh synced, for the per-person endpoints below. If it failed,
        // those datasets keep their previous files too (a stale roster must not shape them).
        var roster: List<MemberDto>? = null
        suspend fun <T> perPerson(fetch: suspend (MemberDto) -> List<T>): List<T> {
            val people = roster ?: throw IllegalStateException("roster unavailable")
            return people.filter { it.linked_unit_name == null }.flatMap { m ->
                // A 403 is the server's authoritative "not yours to read" (a private journal);
                // any other failure keeps the previous snapshot rather than a partial one.
                try { fetch(m) } catch (denied: HttpException) { if (denied.code() == 403) emptyList() else throw denied }
            }
        }
        // The session's own zone: a replay in a cold process has not applied the account's to the app.
        val account = com.dossiermd.ui.resolveFormatContext(com.dossiermd.ui.accountFormatPreferences(session.me), com.dossiermd.ui.deviceDisplayRuntime())
        val today = LocalDate.now(com.dossiermd.ui.displayZone(account))
        fun since(days: Long) = today.minusDays(days).toString()
        // Lower bound for instant-stamped rows, compared lexicographically like the read fallback.
        fun sinceInstant(days: Long) = today.minusDays(days).atStartOfDay(ZoneOffset.UTC).toInstant().toString()

        // One definition per dataset (fetchFamilyDataset), shared with the single-dataset top-up.
        suspend fun putFamily(dataset: String) =
            put(dataset) { fetchFamilyDataset(api, fid, dataset) ?: error("no fetch for $dataset") }

        put(VaultDatasets.ME) { api.me() }
        put(VaultDatasets.FEATURE_FLAGS) { api.featureFlags(fid) }
        val asked = vault.refusedPeople.epoch
        put(VaultDatasets.MEMBERS) {
            api.members(fid).also { people ->
                roster = people
                // Before the roster is stored: a damaged list of refusals takes every older copy with it.
                runCatching { publish { vault.refusedPeople.answered(uid, fid, people.map { it.id }, asked) } }
                runCatching { publish { synchronized(vault) { if (vault.activeScope() == (uid to fid)) forgetPeopleWhoLeft(vault, uid, fid, people.map { it.id }.toSet()) } } }
            }
        }
        putFamily(VaultDatasets.RECORDS)
        // [session] holds a live answer about features ([DossierMDRepository.refreshVaultNow]): off means off.
        if (session.flag("care_team")) putFamily(VaultDatasets.CARE_PROVIDERS)
        else runCatching { publish { if (vault.activeScope() == (uid to fid)) vault.remove(uid, fid, VaultDatasets.CARE_PROVIDERS) } }
        putFamily(VaultDatasets.SUPPLEMENTS)
        put(VaultDatasets.SUPPLEMENT_INTAKES) { fetchIntakeSnapshot(api, fid, today) }
        putFamily(VaultDatasets.MEASUREMENTS)
        putFamily(VaultDatasets.EVENTS)
        putFamily(VaultDatasets.DOSES)
        putFamily(VaultDatasets.SLEEP_ENTRIES)
        putFamily(VaultDatasets.NOTIFICATIONS)

        // Daily-tracker lists. The per-person endpoints (journal, check-ins, stand tests) cost one
        // request per person; the refresh is throttled (DossierMDRepository) so that stays bounded.
        put(VaultDatasets.JOURNAL_ENTRIES) {
            perPerson { m ->
                if (!canReadJournal(m, uid, session.canEdit)) emptyList()
                else api.journalEntries(fid, m.id, start = since(JOURNAL_LOOKBACK_DAYS), end = today.toString())
            }
        }
        putFamily(VaultDatasets.CYCLE_LOGS)
        putFamily(VaultDatasets.NEWBORN_LOGS)
        putFamily(VaultDatasets.EPISODES)
        put(VaultDatasets.FOOD_ENTRIES) { fetchFoodSnapshot(api, fid, today) }
        var pregnancies: List<PregnancyOut>? = null
        put(VaultDatasets.PREGNANCIES) { api.pregnancyHistory(fid).completeOrThrow().also { pregnancies = it } }
        put(VaultDatasets.PREGNANCY_LOGS) {
            // Only the active pregnancy's kick/contraction logs — the screen reads no other.
            val active = pregnancies?.filter { it.active == true } ?: throw IllegalStateException("pregnancies unavailable")
            val cutoff = sinceInstant(PREGNANCY_LOG_LOOKBACK_DAYS)
            active.flatMap { p -> api.pregnancyLogHistory(fid, p.id, start = cutoff).completeOrThrow() }
        }
        put(VaultDatasets.DAILY_CHECKINS) {
            val cutoff = since(CHECKIN_LOOKBACK_DAYS)
            perPerson { m -> api.dailyCheckins(fid, m.id).filter { it.logged_on >= cutoff } }
        }
        put(VaultDatasets.STAND_TESTS) {
            val cutoff = sinceInstant(STAND_TEST_LOOKBACK_DAYS)
            perPerson { m -> api.standTests(fid, m.id).filter { it.taken_at >= cutoff } }
        }
        // Hub lists and visible layouts share the sweep's deadline and publication guards.
        if (session.flag("condition_hubs")) {
            if (session.flag("trigger_finder")) putFamily(VaultDatasets.CONDITION_PACK_CATALOG)
            for (m in roster.orEmpty().filter { it.linked_unit_name == null }) {
                var hubs: List<com.dossiermd.data.HubSummaryOut>? = null
                put(VaultDatasets.hubList(m.id)) { api.memberHubs(fid, m.id).also { hubs = it } }
                for (h in hubs.orEmpty().filter { !it.hidden }.take(HUB_LAYOUT_VAULT_CAP)) {
                    put(VaultDatasets.hubLayout(h.id)) { api.hub(fid, h.id) }
                }
            }
        }
        // Complete summaries for every readable person's current and previous 14
        // account days, so a cold offline Home/metric/person read needs no earlier visit. After a
        // replay drain the old ones are retired first: a queued reading just became a real one.
        if (queueOwner != null) runCatching { publish { synchronized(vault) { MeasurementSummaryVault.invalidate(vault, uid, fid) } } }
        // Captured before any summary request: an invalidation during the sweep (a target write,
        // a quick-log acknowledgement, a record refresh) moves it, and nothing below is saved.
        val summaryEpoch = vault.summaryEpoch(uid, fid)
        val sweepWindows = summarySweepWindows()
        // Envelopes by priority. Saved in ONE call, lowest priority first, so the cap evicts the
        // lowest first: the current window outranks the previous, the label options (0 slots) the
        // glucose profile, and an earlier roster member a later one.
        val ranked = mutableListOf<Pair<Int, List<Pair<com.dossiermd.ui.SummaryScope, MeasurementSummarySnapshot>>>>()
        for ((memberIndex, m) in roster.orEmpty().filter { it.linked_unit_name == null }.withIndex()) {
            for ((optionIndex, option) in SUMMARY_SWEEP_OPTIONS.withIndex()) {
                if (publication?.active == false || epoch?.active == false) break
                val answered = sweepWindows.map { window ->
                    window to attemptOrNull {
                        api.measurementsSummary(
                            fid, m.id, option.metric, start = window.start, end = window.end, tz = window.tz,
                            histBins = option.histBins, agpSlots = option.agpSlots,
                        )
                    }
                }
                // Only a successful, fully valid same-option response names series (and so proves
                // the other window's absence); a failed or invalid batch saves and proves nothing.
                val valid = answered.mapNotNull { (window, rows) ->
                    rows?.takeIf { it.isEmpty() || summaryEnvelopes(fid, m.id, window, option.histBins, option.agpSlots, it).isNotEmpty() }
                        ?.let { window to it }
                }
                val seen = valid.flatMap { (_, rows) -> rows.map { it.seriesId() } }.toSet()
                for ((window, rows) in valid) {
                    val envelopes = summaryEnvelopes(fid, m.id, window, option.histBins, option.agpSlots, rows, absent = seen)
                    if (envelopes.isEmpty()) continue
                    // Higher rank = higher priority: window (current 0 beats previous 1) first,
                    // then option, then roster position.
                    val windowIndex = sweepWindows.indexOf(window)
                    ranked += -((windowIndex * 1_000_000) + (optionIndex * 10_000) + memberIndex) to envelopes
                }
            }
        }
        val ordered = ranked.sortedBy { it.first }.flatMap { it.second }
        if (ordered.isNotEmpty()) runCatching {
            publish {
                synchronized(vault) {
                    if (vault.activeScope() == (uid to fid) &&
                        MeasurementSummaryVault.save(vault, uid, fid, ordered, summaryEpoch)) written++
                }
            }
        }
        // Only revalidate ids already read by this user; never prefetch explanation content. Bounded
        // like each dataset above. Its failure or expiry (a scope change included) never fails the
        // sweep, but the sweep's own cancellation still ends it.
        runCatching {
            withTimeoutOrNull(fetchDeadlineMs) { com.dossiermd.data.RecordExplanationAccess(api, vault).revalidate() }
        }
        currentCoroutineContext().ensureActive()
        return written
    }

    /** Deletes the per-person copies (hubs and summaries) of everyone who is not in [roster], the one just
     *  read. Every sweep looks at the copies themselves, so one that stopped here is made up for. The
     *  family-wide copies are written again without them, and a journal entry that was never sent stays.
     *  TWIN: iOS VaultSync.forgetPeopleWhoLeft. */
    private fun forgetPeopleWhoLeft(vault: OfflineVault, uid: String, fid: String, roster: Set<String>) {
        // Copies that can't be opened now (a locked phone) don't tell whose they are: the next sweep does it.
        if (vault.hasSnapshot(uid, fid, VaultDatasets.MEMBERS) && runCatching { vault.read(uid, fid, VaultDatasets.MEMBERS) }.getOrNull() == null) return
        fun rows(dataset: String) = runCatching { JsonParser.parseString(vault.read(uid, fid, dataset)!!.first) }.getOrNull()
        fun files(prefix: String) = vault.datasetFiles(uid, fid, prefix)
        fun ofOthers(dataset: String) = (rows(dataset) as? JsonObject)?.get("member_id")?.asString?.let { it !in roster } ?: false
        val lists = (files("hub_list_") - roster.map(VaultDatasets::hubList).toSet()).filter { rows(it) != null }
        val listed = lists.flatMap { (rows(it) as? JsonArray)?.map { hub -> VaultDatasets.hubLayout(hub.asJsonObject["id"].asString) }.orEmpty() }
        val hubs = listed + files("hub_layout_").filter(::ofOthers)
        val data = hubs.map { it.replaceFirst("hub_layout_", "hub_data_") + "_" }
        // What names a hub's data goes last, so that a run that stops can still find it.
        val gone = files("hub_data_").filter { name -> data.any(name::startsWith) } + files(SUMMARY_SNAPSHOT_PREFIX).filter(::ofOthers) +
            (files("hub_access_") - roster.map(VaultDatasets::hubAccess).toSet()) + hubs + lists
        gone.distinct().forEach { vault.remove(uid, fid, it) }
    }

    /** Shows the family, and tells which of its offline copies lack private entries. */
    fun showPrivateOmitted(vault: OfflineVault, uid: String, fid: String) =
        com.dossiermd.ui.PrivateOmitted.show(fid, copiesWithoutPrivate(vault, uid, fid))

    /** Whether the offline copy of [dataset] lacks private entries. */
    fun copyLacksPrivate(vault: OfflineVault, uid: String, fid: String, dataset: String): Boolean =
        dataset in copiesWithoutPrivate(vault, uid, fid)

    private fun copiesWithoutPrivate(vault: OfflineVault, uid: String, fid: String): Map<String, String> = runCatching {
        vault.read(uid, fid, VaultDatasets.PRIVATE_OMITTED)?.first?.let { json ->
            com.google.gson.JsonParser.parseString(json).asJsonObject.entrySet().associate { it.key to it.value.asString }
        }
    }.getOrNull().orEmpty()

    /** What the server calls the list behind [dataset]. */
    private fun resourceOf(dataset: String) =
        if (dataset.startsWith("hub_l")) "hubs" else dataset.replace('_', '-')

    /** Writes one copy, and notes beside it whether private entries are missing from it. The note
     *  goes first when they are, so a copy never stands without it. */
    internal fun writeCopy(
        vault: OfflineVault, uid: String, fid: String, dataset: String, json: String,
        omitted: Boolean, resource: String = resourceOf(dataset), edits: Long = vault.edits(dataset),
    ) = synchronized(vault) {
        // Asked for before a row was changed here: the stored list has the change, this one may not.
        if (edits != vault.edits(dataset)) return@synchronized
        val before = copiesWithoutPrivate(vault, uid, fid)
        val after = if (omitted) before + (dataset to resource) else before - dataset
        fun note() {
            if (after == before) return
            vault.write(uid, fid, VaultDatasets.PRIVATE_OMITTED, gson.toJson(after))
            if (vault.activeScope() == (uid to fid)) com.dossiermd.ui.PrivateOmitted.show(fid, after)
        }
        if (omitted) note()
        vault.write(uid, fid, dataset, json)
        if (!omitted) note()
    }

    /** A receipt leaves the queue only once the vault holds its confirmed row. */
    private suspend fun reconcileCaptures(vault: OfflineVault, uid: String, fid: String, dataset: String, json: String) {
        if (vault.activeScope() != (uid to fid)) return
        val kinds = VAULTED_CAPTURE_KINDS.filter { datasetForQuickLog(it) == dataset }.ifEmpty { return }
        // Re-read the written copy: a retired publication guard must never retire receipts.
        val stored = vault.read(uid, fid, dataset)?.first ?: return
        if (stored == json) for (kind in kinds) vault.queue(uid).reconcileSnapshot(kind, fid, json)
    }
}
