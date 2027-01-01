package com.dossiermd.ui

import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.withTimeout
import java.time.LocalDate

internal data class PeopleSummaryFact(val label: String, val value: String)

/** Reuses server-computed daily targets/counts; never substitutes unread notifications. */
internal fun peopleDosesDue(rows: List<SupplementOut>, memberId: String, medications: Boolean, supplements: Boolean): Int =
    rows.filter { it.member_id == memberId && it.active && !it.course_complete && !it.exclude_from_processing &&
        ((it.kind == "medication" && medications) || (it.kind == "supplement" && supplements)) }
        .sumOf { ((it.target_per_day ?: 0) - it.answeredToday).coerceAtLeast(0) }

internal fun peoplePreferredMetric(person: MemberDto, self: Boolean, today: LocalDate): String = when {
    self -> "weight"
    memberAgeYears(person.birth_date, person.birth_year, person.is_deceased, person.deceased_on, today)?.let { it < 18 } == true -> "height"
    else -> "blood_pressure"
}

internal fun peopleCompactSubtitle(person: MemberDto, self: Boolean, today: LocalDate): String =
    listOfNotNull(if (self) "You" else person.relationship_label?.takeIf { it.isNotBlank() },
        memberAgeYears(person.birth_date, person.birth_year, person.is_deceased, person.deceased_on, today)?.let { "$it years" }).joinToString(" · ")

internal suspend fun readPeoplePrimary(repo: DossierMDRepository, fid: String, person: MemberDto, metric: String, me: Me?): PeopleSummaryFact =
    withTimeout(OfflinePolicy.READ_DEADLINE_MS) {
        val read = withReadObservation {
            val preferred = measurementRequestBounds(start = measurementFetchBounds(TimeRangeSel("all")).start, end = null, tz = null).let { measurementBounds -> repo.api.measurements(fid, person.id, metricType = metric, start = measurementBounds.start, limit = 1, tz = measurementBounds.tz) }
                .firstOrNull { it.member_id == person.id && it.metric_type == metric }
            val latest = preferred ?: measurementRequestBounds(start = measurementFetchBounds(TimeRangeSel("all")).start, end = null, tz = null).let { measurementBounds -> repo.api.measurements(fid, person.id, start = measurementBounds.start, limit = 1, tz = measurementBounds.tz) }
                .firstOrNull { it.member_id == person.id }
            latest
        }
        // The saved copy holds only recent readings, so it can't say "None yet".
        if (read.value == null && read.observation.failure != null) throw java.io.IOException("Older readings are not saved")
        peoplePrimaryFact(read.value, me)
    }

/** The People card's latest-reading fact, in the signed-in account's display unit
 *  ([measurementForAccount]) — a US account reads "154.3 lb", never the canonical "70 kg". */
internal fun peoplePrimaryFact(latest: MeasurementOut?, me: Me?): PeopleSummaryFact =
    if (latest == null) PeopleSummaryFact("Last reading", "None yet") else
        PeopleSummaryFact(if (latest.metric_type == "blood_pressure") "BP" else prettyMetric(latest.metric_type, latest.custom_metric), measurementForAccount(latest, me)?.display() ?: "Unit needs review — excluded from calculations")
