package com.dossiermd.data.offline

import com.dossiermd.data.AppGson
import com.dossiermd.data.SupplementIntakeOut

/** A read matched by `taken_on` (legacy and the 30-day sweep). */
const val INTAKE_BASIS_TAKEN_ON = "taken_on"
/** A read matched by account day (`day_timezone`): timestamps in that zone, else `taken_on`. */
const val INTAKE_BASIS_ACCOUNT_DAY = "account_day_v1"

// TWIN: iOS Data/Offline/IntakeCoverage.swift. Internal read metadata, never an API DTO.
// `basis`/`day_timezone` are null on metadata from before account-day coverage: that is taken_on coverage.
data class IntakeCoverage(
    val start: String,
    val end: String,
    val basis: String? = null,
    val day_timezone: String? = null,
) {
    /** Whether this answer is complete for [day] read on [dayTimezone]'s basis. Bounds AND basis
     *  must match: taken_on coverage certifies only an unzoned read, account-day coverage only the
     *  exact same valid zone. An unknown basis or a malformed pair certifies nothing. */
    fun contains(day: String, dayTimezone: String? = null): Boolean =
        day >= start && day <= end && certifies(dayTimezone)

    /** Whether this metadata's basis answers a read on [dayTimezone]'s basis at all. */
    fun certifies(dayTimezone: String?): Boolean = if (dayTimezone == null) {
        (basis == null || basis == INTAKE_BASIS_TAKEN_ON) && day_timezone == null
    } else {
        basis == INTAKE_BASIS_ACCOUNT_DAY && day_timezone == dayTimezone &&
            runCatching { java.time.ZoneId.of(dayTimezone) }.isSuccess
    }
}

/** Coverage a SUCCESSFUL live answer earns: its captured bounds on the request's basis. A capped
 *  read ([limit]) earns none — the list carries no proof it was not truncated. One constructor
 *  for the repository's direct-live branch and the fallback's live branch. */
fun liveIntakeCoverage(start: String, end: String, limit: Int?, dayTimezone: String?): IntakeCoverage? =
    when {
        limit != null -> null
        dayTimezone != null -> IntakeCoverage(start, end, INTAKE_BASIS_ACCOUNT_DAY, dayTimezone)
        else -> IntakeCoverage(start, end)
    }

data class IntakeHistoryRead(val rows: List<SupplementIntakeOut>, val coverage: IntakeCoverage? = null)

// Stored inside the encrypted intake dataset: bounds belong to the fetch, not publication/reader timezone.
internal data class IntakeSnapshot(val rows: List<SupplementIntakeOut>, val coverage: IntakeCoverage)

internal fun intakeRowsJson(json: String): String {
    val value = com.google.gson.JsonParser.parseString(json)
    return if (value.isJsonObject && value.asJsonObject.has("rows")) value.asJsonObject["rows"].toString() else json
}

internal fun savedIntakeCoverage(json: String, stamp: Long): IntakeCoverage {
    val value = com.google.gson.JsonParser.parseString(json)
    if (value.isJsonObject && value.asJsonObject.has("coverage")) {
        return AppGson.fromJson(value.asJsonObject["coverage"], IntakeCoverage::class.java)
    }
    // Legacy snapshots have no fetch calendar. The overlap across all device zones is conservative.
    val day = java.time.Instant.ofEpochMilli(stamp).atZone(java.time.ZoneOffset.UTC).toLocalDate()
    return IntakeCoverage(day.minusDays(28).toString(), day.minusDays(2).toString())
}

private val EVIDENCE_INSTANT = Regex(
    "([0-9]{4}-[0-9]{2}-[0-9]{2})T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\\.[0-9]{1,9})?(?:Z|[+-](?:0[0-9]|1[0-4]):[0-5][0-9])",
)
private val EVIDENCE_CIVIL = Regex("[0-9]{4}-[0-9]{2}-[0-9]{2}")

private fun evidenceCivil(value: String): Boolean =
    EVIDENCE_CIVIL.matches(value) && !value.startsWith("0000") &&
        runCatching { java.time.LocalDate.parse(value) }.isSuccess

/** The account day an intake belongs to: a timestamp projected into [dayTimezone], else the
 *  unchanged civil [takenOn]; null for an invalid timestamp, zone or date — never the device zone.
 *  TWIN: web `intakeEvidenceDay` (lib/nutrition.ts), iOS Data/Offline/IntakeCoverage.swift. */
fun intakeEvidenceDay(takenOn: String, takenAt: String?, dayTimezone: String): String? {
    if (takenAt != null) {
        val match = EVIDENCE_INSTANT.matchEntire(takenAt) ?: return null
        if (!evidenceCivil(match.groupValues[1])) return null
        val zone = runCatching { java.time.ZoneId.of(dayTimezone) }.getOrNull() ?: return null
        val instant = runCatching { java.time.OffsetDateTime.parse(takenAt).toInstant() }.getOrNull() ?: return null
        return instant.atZone(zone).toLocalDate().toString()
    }
    return takenOn.takeIf(::evidenceCivil)
}
