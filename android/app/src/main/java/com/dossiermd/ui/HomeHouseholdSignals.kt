package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.TextButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.supervisorScope
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import java.time.LocalDate

/** Never hash the full Gson DTO: omitted unrelated non-null default fields can be null at runtime.
 * Only these fields change the queried identities, eligibility or displayed attribution. */
internal data class HomeSignalRosterMember(val id: String, val name: String, val deceased: Boolean, val linkedUnit: String?)
internal fun homeSignalRosterKey(members: List<MemberDto>?): List<HomeSignalRosterMember>? =
    members?.map { HomeSignalRosterMember(it.id, it.display_name, it.is_deceased, it.linked_unit_name) }

internal data class HomePersonSignal(
    val memberId: String,
    val name: String,
    val signal: HomeBloodPressureSignal?,
    val latest: Long,
    val severity: Int,
    val band: Pair<Double?, Double?>?,
    val elevatedCount: Int,
    /** The range read failed for this person: their urgent prompt still stands, but no range verdict was possible. */
    val rangeUnresolved: Boolean = false,
)
internal data class HomeHouseholdSignals(val people: List<HomePersonSignal>, val unavailable: Set<String>) {
    val featured: HomePersonSignal? get() = people.filter { it.signal?.elevated == true }
        .sortedWith(compareByDescending<HomePersonSignal> { it.severity }.thenByDescending { it.latest }.thenBy { it.memberId }).firstOrNull()
}

/** Accessible local living profiles only. Raw bounded history, never vault samples or daily means.
 * Selection across people over the range-based [homeBloodPressureSignal]: a person is only judged against
 * the range they set (or the urgent 180/120 prompt), never a fixed stage. */
internal suspend fun loadHomeHouseholdSignals(repo: DossierMDRepository, fid: String, members: List<MemberDto>, today: LocalDate, nowMs: () -> Long = System::currentTimeMillis): HomeHouseholdSignals = supervisorScope {
    val permits = Semaphore(3)
    val results = members.filter { !it.is_deceased && it.linked_unit_name == null }.distinctBy { it.id }.map { member -> async {
        member.id to try {
            val raw = withTimeout(OfflinePolicy.READ_DEADLINE_MS) { permits.withPermit {
                measurementRequestBounds(start = today.minusDays(29).atStartOfDay(displayZone()).toInstant().toString(), end = today.plusDays(1).atStartOfDay(displayZone()).toInstant().toString(), tz = null).let { measurementBounds -> repo.rawApi.measurements(fid, member.id, metricType = "blood_pressure",
                    start = measurementBounds.start,
                    end = measurementBounds.end, tz = measurementBounds.tz) }
            } }.filter { it.member_id == member.id && it.metric_type == "blood_pressure" }
            val checked = raw.mapNotNull { measurementForComputation(it) }
            require(raw.isEmpty() || latestMeasurementForComputation(raw) != null) { "Latest blood pressure unavailable — Unit needs review" }
            // The signal is judged against the person's own COMPLETE paired range: the SERVER-RESOLVED
            // personal policy of this person's 30-day label summary. A failed or mismatched read stays
            // unknown - never a local general band standing in for a range nobody chose.
            var rangeUnresolved = false
            val effective = if (checked.size < 3) null else try {
                val window = measurementFetchBounds(TimeRangeSel("custom", today.minusDays(29).toString(), today.toString()), displayZone())
                val scope = summaryScope(member.id, "blood_pressure", null, null, window)
                val state = withTimeout(OfflinePolicy.READ_DEADLINE_MS) {
                    permits.withPermit { repo.measurementSummaryState(fid, scope) }
                }
                // A failed read is an unresolved person (it is counted below), never a silent "no range".
                // An old server that does not support the summary has no ranges to read: not a failure.
                if (state is SummaryState.Unavailable) rangeUnresolved = true
                (state as? SummaryState.Ready)?.summary?.resolved_range?.let(::drawableBand)
            } catch (_: kotlinx.coroutines.TimeoutCancellationException) {
                rangeUnresolved = true
                null
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                rangeUnresolved = true
                null
            }
            val signal = homeBloodPressureSignal(raw, effective, nowMs())
            val band = effective?.let { range ->
                (range.low to range.high).takeIf { (low, high) -> low != null || high != null }
            }
            // Readings outside the person's complete range, either side; 0 without one.
            val elevatedCount = if (effective?.low == null || effective.high == null || effective.value2Low == null || effective.value2High == null) 0
            else checked.count { reading ->
                reading.value > effective.high || reading.value < effective.low ||
                    reading.value2?.let { it > effective.value2High || it < effective.value2Low } == true
            }
            val last = latestMeasurementForComputation(raw)
            val severity = when {
                signal?.urgent == true -> 4
                signal?.elevated == true -> 2
                else -> 0
            }
            Result.success(HomePersonSignal(member.id, member.display_name, signal,
                last?.let { measuredMillis(it.measured_at) } ?: 0L, severity, band, elevatedCount, rangeUnresolved))
        } catch (error: kotlinx.coroutines.TimeoutCancellationException) {
            Result.failure(error)
        } catch (error: CancellationException) { throw error
        } catch (error: Exception) { Result.failure(error) }
    } }.awaitAll()
    val people = results.mapNotNull { it.second.getOrNull() }
    HomeHouseholdSignals(people, (results.filter { it.second.isFailure }.map { it.first } + people.filter { it.rangeUnresolved }.map { it.memberId }).toSet())
}

/**
 * The household card's closing sentence. Pure so the claim can be pinned by a test: the card must
 * never state an absence it has evidence against.
 *
 * The read has already resolved by the time this is asked — a pending or failed read is answered
 * by the branches above it, which is why this takes the value and not a `Result`. A person whose
 * read SUCCEEDED can still have no signal (fewer than three comparable readings, or no complete
 * range of their own), and then the card says nothing about them — neither an elevation it cannot
 * summarise nor an all-clear it cannot support. An elevated person is featured above, not here.
 *
 * The final `else -> null` is deliberate: when someone is unresolved and nothing is elevated, the
 * card says NOTHING rather than an all-clear it cannot support. `all {}` is vacuously true on an
 * empty list, so the household with no eligible people needs the explicit `isNotEmpty()` — an
 * all-clear about nobody is the same false claim in its smallest form.
 */
internal fun householdSignalNote(household: HomeHouseholdSignals?): String? = when {
    household == null -> null
    household.people.isNotEmpty() && household.people.all { it.signal != null } ->
        "Blood pressure is within the saved range for everyone in available readings. At least three readings are needed per person; this is not a household health assessment."
    else -> null
}

@Composable
internal fun HomeHouseholdCard(
    result: Result<HomeHouseholdSignals>?, rosterFailed: Boolean,
    selected: Result<HomeMetrics>?, selectedName: String,
    onOpenSelected: () -> Unit, onOpenPerson: (String) -> Unit, onRetry: () -> Unit,
    // The household check is exact-analytics over each person's full raw series (rawApi), so it is
    // the one piece of Home that a snapshot genuinely cannot answer. Offline it says so once,
    // rather than sitting on "Checking household blood pressure…" for ever.
    offline: Boolean = false,
    // Today's "Worth a look": only a flagged person, or the status line saying the check
    // is not done. The selected person's own card and the all-clear note are Home's summary, not
    // something worth a look.
    flaggedOnly: Boolean = false,
) {
    Column {
        val household = result?.getOrNull()
        val featured = household?.featured
        val status = householdStatusLine(result, rosterFailed, offline, flaggedOnly)
        val statusLine: @Composable () -> Unit = {
            status?.let { line ->
                MutedText(line.copy)
                if (line.retry) TextButton(onClick = onRetry) { Text("Retry household checks") }
            }
        }
        if (featured != null) {
            val signal = featured.signal!!
            HomeBloodPressureCard(
                HomeMetrics(HomeMetric("Blood pressure", signal.value, "mmHg", signal.points, Tone.OCHRE,
                    signal.headline, featured.band), emptyList(), signal),
                featured.name,
                { onOpenPerson(featured.memberId) },
                // An urgent prompt is not a range count; the card names the person and readings itself.
                attribution = if (signal.urgent) null
                else "${featured.name.substringBefore(" ")} · ${featured.elevatedCount} of ${signal.points.size} outside your range",
            )
        } else if (!flaggedOnly) selected?.getOrNull()?.let { HomeBloodPressureCard(it, selectedName, onOpenSelected) }
        // Home's line always sits under a card; on Today a line alone gets a card of its own, so it
        // does not read as a stray sentence at the top of the day.
        if (flaggedOnly && featured == null) {
            if (status != null) SectionCard("Worth a look") { statusLine() }
        } else statusLine()
    }
}

/** One status line of the household check, and whether it offers a retry. */
internal data class HouseholdStatusLine(val copy: String, val retry: Boolean = false)

/**
 * The household check's status line — the ONE copy for Home's summary and Today's Worth a look, so
 * the two cannot drift. Pending, offline, failed and partial say so in both; only [flaggedOnly] drops
 * the all-clear note, because Worth a look says nothing when nothing is flagged.
 */
internal fun householdStatusLine(
    result: Result<HomeHouseholdSignals>?,
    rosterFailed: Boolean,
    offline: Boolean,
    flaggedOnly: Boolean,
): HouseholdStatusLine? {
    val household = result?.getOrNull()
    val featured = household?.featured
    return when {
        offline && featured == null ->
            HouseholdStatusLine("Household blood pressure checks need a connection. They'll show here when you're back online.")
        rosterFailed || result?.isFailure == true ->
            HouseholdStatusLine("Household blood pressure checks unavailable.", retry = true)
        result == null -> HouseholdStatusLine("Checking household blood pressure…")
        household != null && household.unavailable.isNotEmpty() -> HouseholdStatusLine(
            "Blood pressure checks unavailable for ${household.unavailable.size} household " +
                "${if (household.unavailable.size == 1) "member" else "members"}. Available readings are shown.",
            retry = true,
        )
        featured == null && !flaggedOnly -> householdSignalNote(household)?.let { HouseholdStatusLine(it) }
        else -> null
    }
}
