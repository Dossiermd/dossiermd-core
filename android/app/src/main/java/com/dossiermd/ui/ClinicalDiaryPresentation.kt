package com.dossiermd.ui

import com.dossiermd.data.episodeHistory
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import java.time.LocalDate
import kotlinx.coroutines.withTimeoutOrNull

/** Patterns must use complete readings, never the generic vault's display sample. */
internal suspend fun loadEpisodeFactors(repo: DossierMDRepository, family: String, member: String, day: LocalDate): List<MeasurementOut> =
    if (OfflineState.shortCircuit) throw java.io.IOException("Exact pattern readings are unavailable offline") else
    withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
        measurementRequestBounds(start = day.minusDays(180).atStartOfDay(displayZone()).toInstant().toString(), end = day.plusDays(1).atStartOfDay(displayZone()).toInstant().toString(), tz = null).let { measurementBounds -> repo.rawApi.measurements(family, memberId = member,
            start = measurementBounds.start,
            end = measurementBounds.end, tz = measurementBounds.tz) }
            .filter { it.member_id == member }
    } ?: throw java.io.IOException("Pattern readings timed out")

internal suspend fun loadEpisodeHistory(
    repo: DossierMDRepository, family: String, member: String, cursor: String? = null,
): com.dossiermd.data.CollectedHistory<EpisodeOut> =
    withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
        // Vault read-through (OfflineFallbackApi): the paged history online (up to the
        // collector's budget, the rest behind "Load more") — old ongoing episodes included — and
        // the saved 90-day window, dated by the offline banner, when the transport fails or the
        // app is known offline.
        repo.api.episodeHistory(family, member, cursor = cursor).let { w -> w.copy(items = w.items.filter { it.member_id == member }) }
    } ?: throw java.io.IOException("Episode history timed out")

internal fun completedTreatmentBody(c: TreatmentCycleOut) = TreatmentCycleCreate(
    member_id = c.member_id, regimen = c.regimen, started_on = c.started_on,
    cycle_length_days = c.cycle_length_days, cycles_planned = c.cycles_planned,
    status = "completed", notes = c.notes, exclude_from_processing = c.exclude_from_processing,
)
