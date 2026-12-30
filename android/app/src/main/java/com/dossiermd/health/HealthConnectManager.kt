package com.dossiermd.health

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.HealthConnectFeatures
import androidx.health.connect.client.aggregate.AggregateMetric
import androidx.health.connect.client.aggregate.AggregationResult
import androidx.health.connect.client.changes.UpsertionChange
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.ActiveCaloriesBurnedRecord
import androidx.health.connect.client.records.BasalBodyTemperatureRecord
import androidx.health.connect.client.records.BasalMetabolicRateRecord
import androidx.health.connect.client.records.BloodGlucoseRecord
import androidx.health.connect.client.records.BloodPressureRecord
import androidx.health.connect.client.records.BodyFatRecord
import androidx.health.connect.client.records.BodyTemperatureRecord
import androidx.health.connect.client.records.CervicalMucusRecord
import androidx.health.connect.client.records.DistanceRecord
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.FloorsClimbedRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.HeartRateVariabilityRmssdRecord
import androidx.health.connect.client.records.HeightRecord
import androidx.health.connect.client.records.HydrationRecord
import androidx.health.connect.client.records.MenstruationFlowRecord
import androidx.health.connect.client.records.MenstruationPeriodRecord
import androidx.health.connect.client.records.OvulationTestRecord
import androidx.health.connect.client.records.OxygenSaturationRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.RespiratoryRateRecord
import androidx.health.connect.client.records.RestingHeartRateRecord
import androidx.health.connect.client.records.SexualActivityRecord
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.TotalCaloriesBurnedRecord
import androidx.health.connect.client.records.Vo2MaxRecord
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.request.AggregateGroupByPeriodRequest
import androidx.health.connect.client.request.ChangesTokenRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import com.dossiermd.DevLog
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.Period
import java.time.ZoneId
import java.time.temporal.ChronoUnit
import kotlinx.coroutines.CancellationException
import kotlin.reflect.KClass

/**
 * On-device Health Connect access — the half of the integration the web app
 * fundamentally cannot do. Health Connect is the *hub*: Google Fit, Samsung Health,
 * Fitbit, OMRON, Garmin, Oura, Withings, … all write into it, so reading it pulls
 * data from every connected app at once. We normalize each supported record to an
 * [HcSample]; the repository turns those into encrypted measurements via the batch
 * endpoint. Nothing leaves the device except as those readings.
 *
 * Metrics the backend has a first-class type for use that type; everything else is
 * sent as `other` + a stable [HcSample.customMetric] name (no backend migration).
 *
 * Note: Health Connect record/unit accessors are version-sensitive — if a method is
 * flagged on build, check the connect-client version in libs.versions.toml.
 */
data class HcSample(
    val metricType: String,
    val value: Double,
    val value2: Double? = null,
    val unit: String?,
    val measuredAt: Instant,
    // When metricType == "other", the canonical name the backend groups the series by.
    val customMetric: String? = null,
    // The originating app that wrote this reading (friendly-mapped, e.g. "Fitbit") — the
    // sub-provider under Health Connect. Null for aggregated daily totals (HC merges those
    // across apps, so they have no single origin). Sent to the backend as source_app.
    val originApp: String? = null,
    // Keep CGM identity through mapping; friendly source labels are not origin identifiers.
    val isCgm: Boolean = false,
    // The local day a running total counts, sent as `total_day`: the server replaces that day's
    // earlier total with this one, whatever time either was stamped with.
    val totalDay: LocalDate? = null,
)

/** When a phone's total for [day] is stored: local noon, or the sync's own time [until] while noon
 *  is still ahead, because the server refuses a future reading. The stamp may move between two
 *  syncs; [HcSample.totalDay] is what keeps the day to one row.
 *  Twin: iOS `dayTotalStamp` (Health/HealthKitManager.swift). */
internal fun dayTotalStamp(day: LocalDate, zone: ZoneId, until: Instant): Instant =
    minOf(day.atTime(12, 0).atZone(zone).toInstant(), until)

/** Samsung Health's package. Its data reaches us THROUGH Health Connect (Samsung Health is a
 *  Health Connect writer), so the "Samsung Health integration" is that supported bridge —
 *  detect it + guide the one-time HC sharing toggle + attribute readings to it. */
const val SAMSUNG_HEALTH_PACKAGE = "com.sec.android.app.shealth"

/** Did Samsung Health contribute data on the last Health Connect read? Pure over the set of
 *  contributing origin packages (HealthConnectManager.lastSources). */
fun samsungHealthContributing(sources: Set<String>): Boolean = SAMSUNG_HEALTH_PACKAGE in sources

/** Exact Health Connect writer packages → friendly names. Shared by display and identity. */
private val KNOWN_APP_LABELS = mapOf(
    "com.google.android.apps.fitness" to "Google Fit",
    "com.google.android.apps.healthdata" to "Health Connect",
    "com.sec.android.app.shealth" to "Samsung Health",
    "com.omronhealthcare.omronconnect" to "OMRON connect",
    "com.fitbit.FitbitMobile" to "Fitbit",
    "com.garmin.android.apps.connectmobile" to "Garmin Connect",
    "com.ouraring.oura" to "Oura",
    "com.withings.wiscale2" to "Withings",
    "com.myfitnesspal.android" to "MyFitnessPal",
    "de.michelinside.glucodatahandler" to "GlucoDataHandler",
    "tk.glucodata" to "Juggluco",
    "fi.polar.polarflow" to "Polar",
    "com.strava" to "Strava",
)

/** The provider labels the backend registry knows (IntegrationDef.device_origins). Twin: iOS
 *  Health/HealthKitManager.swift CLOUD_ORIGIN_LABELS; pinned by tests/test_device_precedence.py. */
val CLOUD_ORIGIN_LABELS = setOf("Withings", "Dexcom", "Oura", "Fitbit", "Strava", "Polar")

/** DISPLAY name for a writer package — Settings source lists, the Health screen, chart rows and
 *  the glucose-broadcast label. Unknown packages read as their capitalised last segment. Never
 *  provider identity: use [healthConnectOriginLabel] for an upload's `source_app`. Callers cap
 *  the result at the server's 120-char `source_app` limit. Twin: iOS healthConnectAppLabel. */
fun healthConnectAppLabel(pkg: String): String = KNOWN_APP_LABELS[pkg]
    ?: if (pkg.startsWith("com.dexcom.")) "Dexcom"
    // Health Connect's own step counter: "android" until June 2026, then a name made up per phone.
    else if (pkg == "android" || pkg.startsWith("com.android.healthconnect.phone.")) "This phone"
    else pkg.substringAfterLast('.').replaceFirstChar { it.uppercase() }

/** IDENTITY label an upload stamps as `source_app`: the server's cloud precedence matches it
 *  exactly. A cloud label comes only from a known package or the documented `com.dexcom.` prefix
 *  (every DexCom, Inc. app); a fallback that happens to spell one (`com.example.oura` → "Oura")
 *  stays the raw package. Twin: iOS healthConnectOriginLabel. */
fun healthConnectOriginLabel(pkg: String): String {
    val label = healthConnectAppLabel(pkg)
    val vouched = pkg in KNOWN_APP_LABELS || pkg.startsWith("com.dexcom.")
    return if (label in CLOUD_ORIGIN_LABELS && !vouched) pkg else label
}

/** Known CGM writers. Twin: iOS Health/HealthKitManager.swift isCgmGlucoseOrigin. */
fun isCgmGlucoseOrigin(pkg: String): Boolean =
    pkg.startsWith("com.dexcom.") || pkg == "tk.glucodata" ||
        pkg == "de.michelinside.glucodatahandler" || pkg == "com.eveningoutpost.dexdrip"

/** A Health Connect sleep session + its stage segments (for the hypnogram). */
data class HcSleepStage(val stage: String, val start: Instant, val end: Instant)

data class HcSleepSession(
    val start: Instant,
    val end: Instant,
    val stages: List<HcSleepStage>,
    val originApp: String? = null,
)

/** One GPS fix from a Health Connect exercise route. */
data class HcRoutePoint(val lat: Double, val lng: Double, val ele: Double?, val t: Instant)

/** A Health Connect exercise session normalised to our workout vocabulary — the wearable
 *  workout (type/window/title/origin) plus its GPS route when the route permission is
 *  granted, and per-session distance/calorie aggregates.
 *  [originApp] is the upload identity (`source_app`); [originLabel] the display name for the title. */
data class HcWorkout(
    val start: Instant,
    val end: Instant,
    val activityType: String,
    val title: String?,
    val originApp: String?,
    val route: List<HcRoutePoint>,
    val distanceM: Double?,
    val calories: Double?,
    val originLabel: String? = null,
    /** Health Connect's own ID of the session. It stays when the source app edits the session. */
    val id: String = "",
)

/** Where the changes feed stands now, and the local days it named since the last look. */
data class HcChanges(val token: String, val days: Set<LocalDate>)

/** One merged cycle-log day assembled from Health Connect's reproductive-health records.
 *  Each field maps 1:1 to our cycle-log payload; all optional (a day may have only one). */
data class HcCycleDay(
    val date: LocalDate,
    val flow: String? = null, // "light"|"medium"|"heavy" (HC has no "spotting")
    val bbt: Double? = null, // basal body temperature, °C
    val lhTest: String? = null, // "positive"|"negative"
    val cervicalMucus: String? = null, // "dry"|"sticky"|"creamy"|"watery"|"eggwhite"
    val sexualActivity: String? = null, // "protected"|"unprotected"
)

/** Read-only UI snapshot over the same records and permissions used by sync. */
data class HealthConnectAccess(
    val available: Boolean,
    val needsUpdate: Boolean,
    /** All that DossierMD can ask for. [routes] is not: only Health Connect's own settings give it. */
    val allPermissions: Boolean,
    val types: List<Pair<String, Boolean>>,
    /** False when the person can allow it and has not. */
    val history: Boolean = true,
    val background: Boolean = true,
    val routes: Boolean = true,
)

class HealthConnectManager(private val context: Context) {

    /** Every Health Connect type we read. Adding one here + its manifest
     *  `<uses-permission>` is all it takes to widen coverage. */
    private val readableRecords: List<KClass<out Record>> = listOf(
        StepsRecord::class,
        HeartRateRecord::class,
        RestingHeartRateRecord::class,
        HeartRateVariabilityRmssdRecord::class,
        WeightRecord::class,
        HeightRecord::class,
        BodyFatRecord::class,
        BasalMetabolicRateRecord::class,
        BloodPressureRecord::class,
        OxygenSaturationRecord::class,
        BodyTemperatureRecord::class,
        RespiratoryRateRecord::class,
        BloodGlucoseRecord::class,
        Vo2MaxRecord::class,
        SleepSessionRecord::class,
        ExerciseSessionRecord::class,
        DistanceRecord::class,
        TotalCaloriesBurnedRecord::class,
        ActiveCaloriesBurnedRecord::class,
        FloorsClimbedRecord::class,
        HydrationRecord::class,
    )

    val permissions: Set<String> =
        readableRecords.map { HealthPermission.getReadPermission(it) }.toSet() +
            // Lets us read data older than 30 days (Android 15+/16 restriction). Surfaces
            // as "access past data" in the Health Connect permission dialog.
            HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY +
            // Without this, the 6-hourly background HealthSyncWorker's reads throw SecurityException
            // on Android 14+ (leaving readSamples' window incomplete) — so background
            // sync would be a no-op until the app is next foregrounded.
            HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND +
            // GPS routes on wearable workouts (ExerciseRouteResult.Data). Without it sessions
            // still import — just route-less (the result reads ConsentRequired/NoData).
            EXERCISE_ROUTES

    /** Reproductive-health record types, for the cycle import (separate from [readableRecords]
     *  so the cycle import requests only these — and the vitals sync isn't forced to ask for
     *  menstrual/sexual-activity access, nor vice-versa). */
    private val cycleRecords: List<KClass<out Record>> = listOf(
        MenstruationFlowRecord::class,
        MenstruationPeriodRecord::class,
        BasalBodyTemperatureRecord::class,
        OvulationTestRecord::class,
        CervicalMucusRecord::class,
        SexualActivityRecord::class,
    )

    /** The read permissions the cycle import needs (its own set; the Cycle screen's launcher
     *  requests just these + history so old cycles import). */
    val cyclePermissions: Set<String> =
        cycleRecords.map { HealthPermission.getReadPermission(it) }.toSet() +
            HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY

    /** Package names that contributed data on the last read (e.g. Google Fit, Samsung
     *  Health, OMRON). Surfaced in the UI so the user sees which apps are connected. */
    @Volatile
    var lastSources: Set<String> = emptySet()
        private set

    /** A sync reads in several windows; [lastSources] is what all of them found. */
    fun startSync() { lastSources = emptySet(); lastUnread = emptySet() }

    /** The types ([typeLabel]) that Health Connect failed to hand over in this sync. */
    @Volatile
    var lastUnread: Set<String> = emptySet()
        private set

    private fun unread(type: KClass<out Record>, error: Exception): Exception = error.also {
        if (it !is CancellationException) lastUnread += typeLabel(type)
    }

    fun sdkStatus(): Int = HealthConnectClient.getSdkStatus(context)

    fun isAvailable(): Boolean = sdkStatus() == HealthConnectClient.SDK_AVAILABLE

    /** Health Connect is installed but too old to use — the user must update it (distinct from
     *  it not being installed at all), so we can prompt "update" vs "install". */
    fun needsProviderUpdate(): Boolean =
        sdkStatus() == HealthConnectClient.SDK_UNAVAILABLE_PROVIDER_UPDATE_REQUIRED

    /** Intent action that opens Health Connect's settings (manage connected apps). */
    val settingsAction: String = HealthConnectClient.ACTION_HEALTH_CONNECT_SETTINGS

    private val client: HealthConnectClient by lazy { HealthConnectClient.getOrCreate(context) }

    suspend fun presentationAccess(): HealthConnectAccess {
        val available = isAvailable()
        val granted = if (available) client.permissionController.getGrantedPermissions() else emptySet()
        val types = readableRecords.map { type ->
            typeLabel(type) to (HealthPermission.getReadPermission(type) in granted)
        }
        return HealthConnectAccess(
            available, needsProviderUpdate(), available && granted.containsAll(askable()), types,
            history = !available || HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY !in askable() - granted,
            background = !available || HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND !in askable() - granted,
            routes = !available || EXERCISE_ROUTES in granted,
        )
    }

    /** Every type the screen can list, as [HealthConnectAccess.types] names them. */
    internal fun readTypeLabels(): List<String> = readableRecords.map(::typeLabel)

    private fun typeLabel(type: KClass<out Record>) = type.simpleName.orEmpty().removeSuffix("Record")
        .replace(Regex("([a-z])([A-Z])"), "$1 $2")
        .replace("Rmssd", "RMSSD").replace("Vo2", "VO₂")

    /** What the person can allow when asked: Health Connect ignores a request for workout routes, and an
     *  older one does not know the two features. */
    private fun askable(): Set<String> = permissions - listOfNotNull(
        EXERCISE_ROUTES,
        HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY
            .takeUnless { featureAvailable(HealthConnectFeatures.FEATURE_READ_HEALTH_DATA_HISTORY) },
        HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND
            .takeUnless { featureAvailable(HealthConnectFeatures.FEATURE_READ_HEALTH_DATA_IN_BACKGROUND) },
    ).toSet()

    private fun featureAvailable(feature: Int) =
        client.features.getFeatureStatus(feature) == HealthConnectFeatures.FEATURE_STATUS_AVAILABLE

    suspend fun hasAllPermissions(): Boolean =
        client.permissionController.getGrantedPermissions().containsAll(askable())

    /** One permission snapshot shared by every phase of a sync. */
    suspend fun getGrantedPermissions(): Set<String> = client.permissionController.getGrantedPermissions()

    suspend fun hasReadablePermissions(): Boolean = canReadAny(client.permissionController.getGrantedPermissions())

    /** Whether [granted] holds a kind of reading, not only the history or background permission. */
    fun canReadAny(granted: Set<String>): Boolean =
        readableRecords.any { HealthPermission.getReadPermission(it) in granted }

    suspend fun canReadInBackground(): Boolean =
        featureAvailable(HealthConnectFeatures.FEATURE_READ_HEALTH_DATA_IN_BACKGROUND) &&
            HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND in
            client.permissionController.getGrantedPermissions()

    suspend fun hasCyclePermissions(): Boolean =
        client.permissionController.getGrantedPermissions().containsAll(cyclePermissions)

    /** Read every supported metric in [since, until], normalize it and hand it to [emit] a few
     *  thousand readings at a time, in order of time within a type. A year of a watch's heart rate is
     *  hundreds of thousands of readings: held at once, they do not fit in the app's memory. Each
     *  record type is isolated so a single missing permission/type can't sink the whole sync; a
     *  failure of [emit] ends the read. False when a type was capped or failed: the caller keeps
     *  the sync window open for a retry. With [changedSince], only records written after that, and
     *  the totals of the days they are for. */
    suspend fun readSamples(
        since: Instant,
        until: Instant,
        grantedPermissions: Set<String>? = null,
        changedSince: Instant? = null,
        emit: suspend (List<HcSample>) -> Unit,
    ): Boolean {
        val granted = grantedPermissions ?: getGrantedPermissions()
        val range = TimeRangeFilter.between(since, until)
        val out = mutableListOf<HcSample>()
        val sources = mutableSetOf<String>()
        var complete = true
        var total = 0
        DevLog.i(TAG) { "readSamples window $since .. $until" }

        // In order of time, or two values of one moment could go up in two uploads: the server keeps the
        // later one only when both come together. Of one moment, record order stays (a stable sort).
        // Readings from [before] on wait for the next records, which can still hold one of their time.
        suspend fun flush(before: Instant = Instant.MAX) {
            out.sortBy { it.measuredAt }
            val ready = out.takeWhile { it.measuredAt < before }
            if (ready.isEmpty()) return
            total += ready.size
            lastSources += sources
            emit(ready)
            out.subList(0, ready.size).clear()
        }

        // Local function (not inline — Kotlin forbids local inline funcs); the record
        // type is passed as a KClass since ReadRecordsRequest takes one directly.
        suspend fun <T : Record> read(type: KClass<T>, pageSize: Int = 1000, map: (T) -> Unit) {
            if (HealthPermission.getReadPermission(type) !in granted) return
            var token: String? = null
            repeat(MAX_READ_PAGES) {
                // Only the read is caught here: a failed upload in [emit] must reach the caller.
                val page = try {
                    client.readRecords(ReadRecordsRequest(type, range, pageSize = pageSize, pageToken = token))
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    // Ungranted types were skipped. Permission revocation during an attempted read
                    // leaves unread pages, so only an unsupported type can still close this window.
                    if (e !is UnsupportedOperationException) {
                        complete = false
                        lastUnread += typeLabel(type)
                    }
                    DevLog.w(TAG) { "${type.simpleName} read failed: ${e.message}" }
                    flush()
                    return
                }
                page.records.filter { it.writtenAfter(changedSince) }.forEach { rec ->
                    val origin = rec.metadata.dataOrigin.packageName
                    sources += origin
                    // Stamp this record's originating app onto every sample it produced (a
                    // HeartRateRecord can emit many) — without threading it through each of the
                    // per-type map closures below. Aggregated daily totals set it themselves (null).
                    val recStart = out.size
                    map(rec)
                    val app = healthConnectOriginLabel(origin)
                    for (i in recStart until out.size) {
                        if (out[i].originApp == null) out[i] = out[i].copy(originApp = app)
                    }
                    // Records come by their start, and no reading is stamped before its record's first minute.
                    if (out.size >= EMIT_SAMPLES) {
                        recordSpan(rec)?.let { (start) -> flush(before = start.truncatedTo(ChronoUnit.MINUTES)) }
                    }
                }
                token = page.pageToken
                if (token == null) {
                    flush()
                    return
                }
            }
            flush()
            complete = false
            DevLog.w(TAG) { "${type.simpleName} read exceeded the page safety cap; window remains incomplete" }
        }

        // --- cumulative/interval metrics → de-duplicated DAILY TOTALS ---
        // Steps, distance, calories, floors, hydration are interval records that MANY apps
        // (Google Fit, Samsung Health, the phone sensor) all write — reading the raw records
        // and summing them double/triple-counts. Health Connect's aggregation API
        // de-duplicates across data origins, so we emit one correct total per day instead.
        if (!aggregateDailyTotals(since, until, out, granted, changedSince, sources)) complete = false
        flush()

        // --- vitals with first-class backend metric types ---
        read(HeartRateRecord::class) { rec ->
            rec.samples.forEach {
                out += HcSample("heart_rate", it.beatsPerMinute.toDouble(), null, "bpm", it.time)
            }
        }
        read(WeightRecord::class) { out += HcSample("weight", it.weight.inKilograms, null, "kg", it.time) }
        read(HeightRecord::class) {
            out += HcSample("height", it.height.inMeters * 100.0, null, "cm", it.time)
        }
        read(BloodPressureRecord::class) {
            out += HcSample(
                "blood_pressure",
                it.systolic.inMillimetersOfMercury,
                it.diastolic.inMillimetersOfMercury,
                "mmHg",
                it.time,
            )
        }
        read(OxygenSaturationRecord::class) {
            out += HcSample("oxygen_saturation", it.percentage.value, null, "%", it.time)
        }
        read(BodyTemperatureRecord::class) {
            out += HcSample("temperature", it.temperature.inCelsius, null, "°C", it.time)
        }
        read(RespiratoryRateRecord::class) {
            out += HcSample("respiratory_rate", it.rate, null, "/min", it.time)
        }
        read(BloodGlucoseRecord::class) {
            val cgm = it.specimenSource == BloodGlucoseRecord.SPECIMEN_SOURCE_INTERSTITIAL_FLUID ||
                isCgmGlucoseOrigin(it.metadata.dataOrigin.packageName)
            out += HcSample("blood_glucose", it.level.inMillimolesPerLiter, null, "mmol/L",
                if (cgm) it.time.truncatedTo(ChronoUnit.MINUTES) else it.time, isCgm = cgm)
        }

        // --- broader metrics, sent as custom (`other`) series ---
        read(RestingHeartRateRecord::class) {
            out += custom("resting_heart_rate", it.beatsPerMinute.toDouble(), "bpm", it.time)
        }
        read(HeartRateVariabilityRmssdRecord::class) {
            // Health Connect (and the apps writing into it) report HRV as RMSSD — so `hrv` is the
            // RMSSD series. Apple Health reports SDNN, which the file importer keeps SEPARATE as
            // `hrv_sdnn` so the two methods (~2× different) never mix in one chart.
            out += custom("hrv", it.heartRateVariabilityMillis, "ms", it.time)
        }
        read(BodyFatRecord::class) {
            out += custom("body_fat", it.percentage.value, "%", it.time)
        }
        read(BasalMetabolicRateRecord::class) {
            out += custom("bmr", it.basalMetabolicRate.inKilocaloriesPerDay, "kcal/day", it.time)
        }
        read(Vo2MaxRecord::class) {
            out += custom("vo2max", it.vo2MillilitersPerMinuteKilogram, "mL/kg/min", it.time)
        }
        // Sleep is not a reading: a night goes up once, as a sleep entry ([readSleepSessions]).
        // Each session carries its GPS route, so few are read at a time. A late one can be an edit of a
        // workout already sent, so its minutes go up only with a new workout ([exerciseMinutes]).
        if (changedSince == null) read(ExerciseSessionRecord::class, WORKOUT_PAGE) {
            out += exerciseMinutes(it.startTime, it.endTime)
        }
        // distance / calories / floors / hydration are aggregated above (de-duplicated).

        lastSources += sources
        DevLog.i(TAG) { "readSamples total = $total; sources = $sources" }
        return complete
    }

    /** Whether any granted type has a record between [since] and [until]. True when that can't be told. */
    suspend fun hasRecords(since: Instant, until: Instant, granted: Set<String>): Boolean = granted(granted).any { type ->
        try {
            client.readRecords(ReadRecordsRequest(type, TimeRangeFilter.between(since, until), pageSize = 1)).records.isNotEmpty()
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            e !is UnsupportedOperationException
        }
    }

    /** The names of the granted types, which is what a changes token is for, and [HISTORY] when older data is allowed. */
    fun changeTypes(granted: Set<String>): Set<String> = granted(granted).map { it.simpleName.orEmpty() }.toSet() +
        listOfNotNull(HISTORY.takeIf { HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY in granted })

    /** The read permissions of [types] (names from [changeTypes]) that are in [granted]. */
    fun permissionsOf(types: Set<String>, granted: Set<String>): Set<String> =
        granted(granted).filter { it.simpleName in types }.map { HealthPermission.getReadPermission(it) }.toSet()

    private fun granted(granted: Set<String>) = readableRecords.filter { HealthPermission.getReadPermission(it) in granted }

    /** The local days on which apps wrote or changed records since [token], whatever time those records
     *  carry. A token that is missing, expired or for other types ([sameTypes] false) is replaced by one
     *  that starts now. Null when Health Connect did not answer: [token] still holds then.
     *  Deleted records name no day: a reading deleted there stays on the record. */
    suspend fun changesSince(token: String?, sameTypes: Boolean, granted: Set<String>): HcChanges? {
        val types = granted(granted).toSet()
        if (types.isEmpty()) return null
        val days = mutableSetOf<LocalDate>()
        return try {
            // Before the old feed is read to its end, so that nothing falls between the two.
            val fresh = if (token == null || !sameTypes) client.getChangesToken(ChangesTokenRequest(types)) else null
            val next = token?.let { readChanges(it, sameTypes, days) }
            HcChanges(fresh ?: next ?: client.getChangesToken(ChangesTokenRequest(types)), days)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            DevLog.w(TAG) { "changes read failed: ${e.message}" }
            null
        }
    }

    /** Adds the days named after [token] to [days] and returns the token to go on from, or null when
     *  [token] is of no use any more. */
    private suspend fun readChanges(token: String, sameTypes: Boolean, days: MutableSet<LocalDate>): String? {
        val zone = ZoneId.systemDefault()
        var at = token
        while (true) {
            val page = try {
                client.getChanges(at)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // Any other error, such as a rate limit or a phone that just went to the background,
                // says nothing about the token. With other types than before, access to one may be gone.
                if (e !is IllegalArgumentException && (sameTypes || e !is SecurityException)) throw e
                return null
            }
            if (page.changesTokenExpired) return null
            page.changes.forEach { change ->
                (change as? UpsertionChange)?.let { addDays(it.record, zone, days) }
            }
            at = page.nextChangesToken
            if (!page.hasMore) return at
        }
    }

    private fun Record.writtenAfter(instant: Instant?) = instant == null || metadata.lastModifiedTime >= instant

    private fun addDays(rec: Record, zone: ZoneId, days: MutableSet<LocalDate>) {
        val (start, end) = recordSpan(rec) ?: return
        var day = start.atZone(zone).toLocalDate()
        val last = minOf(end.atZone(zone).toLocalDate(), day.plusDays(MAX_RECORD_DAYS))
        while (day <= last) { days += day; day = day.plusDays(1) }
    }

    private fun recordSpan(rec: Record): Pair<Instant, Instant>? = when (rec) {
        is StepsRecord -> rec.startTime to rec.endTime
        is HeartRateRecord -> rec.startTime to rec.endTime
        is SleepSessionRecord -> rec.startTime to rec.endTime
        is ExerciseSessionRecord -> rec.startTime to rec.endTime
        is DistanceRecord -> rec.startTime to rec.endTime
        is TotalCaloriesBurnedRecord -> rec.startTime to rec.endTime
        is ActiveCaloriesBurnedRecord -> rec.startTime to rec.endTime
        is FloorsClimbedRecord -> rec.startTime to rec.endTime
        is HydrationRecord -> rec.startTime to rec.endTime
        is RestingHeartRateRecord -> rec.time to rec.time
        is HeartRateVariabilityRmssdRecord -> rec.time to rec.time
        is WeightRecord -> rec.time to rec.time
        is HeightRecord -> rec.time to rec.time
        is BodyFatRecord -> rec.time to rec.time
        is BasalMetabolicRateRecord -> rec.time to rec.time
        is BloodPressureRecord -> rec.time to rec.time
        is OxygenSaturationRecord -> rec.time to rec.time
        is BodyTemperatureRecord -> rec.time to rec.time
        is RespiratoryRateRecord -> rec.time to rec.time
        is BloodGlucoseRecord -> rec.time to rec.time
        is Vo2MaxRecord -> rec.time to rec.time
        else -> null
    }

    private suspend fun <T : Record> readAllRecords(type: KClass<T>, range: TimeRangeFilter): List<T> {
        val records = mutableListOf<T>()
        var token: String? = null
        repeat(MAX_READ_PAGES) {
            val page = client.readRecords(ReadRecordsRequest(type, range, pageToken = token))
            records += page.records
            token = page.pageToken
            if (token == null) return records
        }
        error("${type.simpleName} read exceeded the page safety cap; window remains incomplete")
    }

    fun exerciseMinutes(start: Instant, end: Instant) =
        custom("exercise", Duration.between(start, end).toMinutes().toDouble(), "min", end)

    private fun custom(name: String, value: Double, unit: String, at: Instant) =
        HcSample(metricType = "other", value = value, unit = unit, measuredAt = at, customMetric = name)

    /** Health Connect exercise-type int → our activity_type vocabulary (twin of the web
     *  ACTIVITY_TYPES ids). Unmapped sport-ish types land on "other" (the Sport & other view). */
    private val DISTANCE_ACTIVITIES = setOf("running", "cycling", "walking", "swimming", "rowing")

    private fun mapExerciseType(t: Int): String = when (t) {
        ExerciseSessionRecord.EXERCISE_TYPE_RUNNING,
        ExerciseSessionRecord.EXERCISE_TYPE_RUNNING_TREADMILL,
        -> "running"
        ExerciseSessionRecord.EXERCISE_TYPE_BIKING,
        ExerciseSessionRecord.EXERCISE_TYPE_BIKING_STATIONARY,
        -> "cycling"
        ExerciseSessionRecord.EXERCISE_TYPE_WALKING,
        ExerciseSessionRecord.EXERCISE_TYPE_HIKING,
        -> "walking"
        ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_POOL,
        ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_OPEN_WATER,
        -> "swimming"
        ExerciseSessionRecord.EXERCISE_TYPE_ROWING,
        ExerciseSessionRecord.EXERCISE_TYPE_ROWING_MACHINE,
        -> "rowing"
        ExerciseSessionRecord.EXERCISE_TYPE_STRENGTH_TRAINING,
        ExerciseSessionRecord.EXERCISE_TYPE_WEIGHTLIFTING,
        -> "strength_training"
        ExerciseSessionRecord.EXERCISE_TYPE_CALISTHENICS -> "bodyweight"
        ExerciseSessionRecord.EXERCISE_TYPE_HIGH_INTENSITY_INTERVAL_TRAINING -> "hiit"
        ExerciseSessionRecord.EXERCISE_TYPE_YOGA -> "yoga"
        ExerciseSessionRecord.EXERCISE_TYPE_PILATES -> "pilates"
        ExerciseSessionRecord.EXERCISE_TYPE_STRETCHING -> "stretching"
        ExerciseSessionRecord.EXERCISE_TYPE_ELLIPTICAL,
        ExerciseSessionRecord.EXERCISE_TYPE_STAIR_CLIMBING,
        -> "cardio"
        else -> "other"
    }

    /** Wearable workouts in [since, until] as [HcWorkout]s: exercise sessions with their GPS
     *  route (when the route permission is granted — [ExerciseRouteResult.Data]) and
     *  per-session distance/calorie aggregates. Ungranted or unsupported types are skipped;
     *  failures from attempted reads reach the caller so the sync window stays open. Handed to
     *  [emit] a few at a time: a year of GPS routes does not fit in the app's memory. */
    suspend fun readExerciseSessions(
        since: Instant,
        until: Instant,
        grantedPermissions: Set<String>? = null,
        changedSince: Instant? = null,
        emit: suspend (List<HcWorkout>) -> Unit,
    ) {
        val granted = grantedPermissions ?: getGrantedPermissions()
        if (HealthPermission.getReadPermission(ExerciseSessionRecord::class) !in granted) return
        val range = TimeRangeFilter.between(since, until)
        var token: String? = null
        repeat(MAX_READ_PAGES) {
            val page = try {
                client.readRecords(ReadRecordsRequest(ExerciseSessionRecord::class, range, pageSize = WORKOUT_PAGE, pageToken = token))
            } catch (e: Exception) {
                if (e !is UnsupportedOperationException) throw unread(ExerciseSessionRecord::class, e)
                DevLog.w(TAG, e) { "readExerciseSessions failed" }
                return
            }
            emit(workouts(page.records.filter { it.writtenAfter(changedSince) }, granted))
            token = page.pageToken ?: return
        }
        error("ExerciseSessionRecord read exceeded the page safety cap; window remains incomplete")
    }

    private suspend fun workouts(recs: List<ExerciseSessionRecord>, granted: Set<String>): List<HcWorkout> =
        recs.map { rec ->
            val route = when (val rr = rec.exerciseRouteResult) {
                is androidx.health.connect.client.records.ExerciseRouteResult.Data ->
                    rr.exerciseRoute.route.map {
                        HcRoutePoint(it.latitude, it.longitude, it.altitude?.inMeters, it.time)
                    }
                else -> emptyList()
            }
            val window = TimeRangeFilter.between(rec.startTime, rec.endTime)
            val activityType = mapExerciseType(rec.exerciseType)
            // Health Connect adds up every distance in the window, so a strength session would get the
            // steps walked around the gym.
            val distance = if (activityType !in DISTANCE_ACTIVITIES ||
                HealthPermission.getReadPermission(DistanceRecord::class) !in granted
            ) null else try {
                client.aggregate(
                    androidx.health.connect.client.request.AggregateRequest(
                        setOf(DistanceRecord.DISTANCE_TOTAL), window,
                    ),
                )[DistanceRecord.DISTANCE_TOTAL]?.inMeters
            } catch (e: Exception) {
                if (e !is UnsupportedOperationException) throw e
                null
            }
            val calories = if (HealthPermission.getReadPermission(TotalCaloriesBurnedRecord::class) !in granted) null else try {
                client.aggregate(
                    androidx.health.connect.client.request.AggregateRequest(
                        setOf(TotalCaloriesBurnedRecord.ENERGY_TOTAL), window,
                    ),
                )[TotalCaloriesBurnedRecord.ENERGY_TOTAL]?.inKilocalories
            } catch (e: Exception) {
                if (e !is UnsupportedOperationException) throw e
                null
            }
            HcWorkout(
                start = rec.startTime,
                end = rec.endTime,
                activityType = activityType,
                title = rec.title?.takeIf { it.isNotBlank() },
                originApp = healthConnectOriginLabel(rec.metadata.dataOrigin.packageName),
                originLabel = healthConnectAppLabel(rec.metadata.dataOrigin.packageName),
                route = route,
                distanceM = distance,
                calories = calories,
                id = rec.metadata.id,
            )
        }

    /** Sleep sessions with per-stage segments in [since, until], for the hypnogram. */
    suspend fun readSleepSessions(
        since: Instant, until: Instant, grantedPermissions: Set<String>? = null, changedSince: Instant? = null,
    ): List<HcSleepSession> {
        val granted = grantedPermissions ?: getGrantedPermissions()
        if (HealthPermission.getReadPermission(SleepSessionRecord::class) !in granted) return emptyList()
        val range = TimeRangeFilter.between(since, until)
        return try {
            readAllRecords(SleepSessionRecord::class, range).filter { it.writtenAfter(changedSince) }.map { rec ->
                lastSources += rec.metadata.dataOrigin.packageName
                HcSleepSession(
                    start = rec.startTime,
                    end = rec.endTime,
                    stages = rec.stages.map { HcSleepStage(stageLabel(it.stage), it.startTime, it.endTime) },
                    originApp = healthConnectOriginLabel(rec.metadata.dataOrigin.packageName).take(120),
                )
            }
        } catch (e: Exception) {
            if (e !is UnsupportedOperationException) throw unread(SleepSessionRecord::class, e)
            DevLog.w(TAG) { "sleep sessions read failed: ${e.message}" }
            emptyList()
        }
    }

    private fun stageLabel(stage: Int): String = when (stage) {
        SleepSessionRecord.STAGE_TYPE_DEEP -> "deep"
        SleepSessionRecord.STAGE_TYPE_REM -> "rem"
        SleepSessionRecord.STAGE_TYPE_LIGHT, SleepSessionRecord.STAGE_TYPE_SLEEPING -> "light"
        SleepSessionRecord.STAGE_TYPE_OUT_OF_BED -> "out_of_bed"
        else -> "awake"
    }

    /** Read the five reproductive-health record streams in [since, until] and merge them into
     *  one [HcCycleDay] per local date — the cycle log maps almost 1:1. Each record type is
     *  read in its own try/catch (like [readSamples]'s `read`), so one missing permission can't
     *  sink the import. Single-value fields are last-write-wins within a day. */
    suspend fun readCycleDays(since: Instant, until: Instant): List<HcCycleDay> {
        val range = TimeRangeFilter.between(since, until)
        val zone = ZoneId.systemDefault()
        fun day(t: Instant): LocalDate = t.atZone(zone).toLocalDate()

        val flow = mutableMapOf<LocalDate, String>()
        val bbt = mutableMapOf<LocalDate, Double>()
        val lh = mutableMapOf<LocalDate, String>()
        val mucus = mutableMapOf<LocalDate, String>()
        val activity = mutableMapOf<LocalDate, String>()

        suspend fun <T : Record> read(type: KClass<T>, map: (T) -> Unit) {
            try {
                client.readRecords(ReadRecordsRequest(type, range)).records.forEach(map)
            } catch (e: Exception) {
                DevLog.w(TAG) { "${type.simpleName} read failed: ${e.message}" }
            }
        }

        read(MenstruationFlowRecord::class) { rec ->
            flowLabel(rec.flow)?.let { flow[day(rec.time)] = it }
        }
        // Some trackers (e.g. Apple Health via a bridge) record a period only as an interval
        // (MenstruationPeriod), not per-day flow. Mark each day in the interval as a period day
        // ("medium" default) WITHOUT overwriting an explicit per-day flow above. Capped so a
        // malformed record with a far end date can't loop unbounded (a period is < ~10 days).
        read(MenstruationPeriodRecord::class) { rec ->
            var d = day(rec.startTime)
            val end = day(rec.endTime)
            var guard = 0
            while (!d.isAfter(end) && guard < 40) {
                flow.putIfAbsent(d, "medium")
                d = d.plusDays(1)
                guard++
            }
        }
        read(BasalBodyTemperatureRecord::class) { rec ->
            bbt[day(rec.time)] = rec.temperature.inCelsius
        }
        read(OvulationTestRecord::class) { rec ->
            lhLabel(rec.result)?.let { lh[day(rec.time)] = it }
        }
        read(CervicalMucusRecord::class) { rec ->
            mucusLabel(rec.appearance)?.let { mucus[day(rec.time)] = it }
        }
        read(SexualActivityRecord::class) { rec ->
            activityLabel(rec.protectionUsed)?.let { activity[day(rec.time)] = it }
        }

        val days = (flow.keys + bbt.keys + lh.keys + mucus.keys + activity.keys).toSortedSet()
        return days.map { d ->
            HcCycleDay(d, flow[d], bbt[d], lh[d], mucus[d], activity[d])
        }
    }

    // Health Connect enum → our string label. connect-client 1.1.0 has no FLOW_SPOTTING.
    private fun flowLabel(flow: Int): String? = when (flow) {
        MenstruationFlowRecord.FLOW_LIGHT -> "light"
        MenstruationFlowRecord.FLOW_MEDIUM -> "medium"
        MenstruationFlowRecord.FLOW_HEAVY -> "heavy"
        else -> null // FLOW_UNKNOWN
    }

    private fun lhLabel(result: Int): String? = when (result) {
        OvulationTestRecord.RESULT_POSITIVE, OvulationTestRecord.RESULT_HIGH -> "positive"
        OvulationTestRecord.RESULT_NEGATIVE -> "negative"
        else -> null // RESULT_INCONCLUSIVE
    }

    private fun mucusLabel(appearance: Int): String? = when (appearance) {
        CervicalMucusRecord.APPEARANCE_DRY -> "dry"
        CervicalMucusRecord.APPEARANCE_STICKY -> "sticky"
        CervicalMucusRecord.APPEARANCE_CREAMY -> "creamy"
        CervicalMucusRecord.APPEARANCE_WATERY -> "watery"
        CervicalMucusRecord.APPEARANCE_EGG_WHITE -> "eggwhite"
        else -> null // UNKNOWN / UNUSUAL
    }

    private fun activityLabel(protection: Int): String? = when (protection) {
        SexualActivityRecord.PROTECTION_USED_PROTECTED -> "protected"
        SexualActivityRecord.PROTECTION_USED_UNPROTECTED -> "unprotected"
        else -> null // PROTECTION_USED_UNKNOWN
    }

    /** De-duplicated daily totals for cumulative/interval metrics, via Health Connect's
     *  aggregation API (which merges overlapping data from every source). One [HcSample] per
     *  day at [dayTotalStamp], and always the WHOLE day: a sync's window opens in the middle of a
     *  day, and the first bucket starts where the filter does, so the filter starts at midnight. */
    private suspend fun aggregateDailyTotals(
        since: Instant, until: Instant, out: MutableList<HcSample>, granted: Set<String>, changedSince: Instant?,
        sources: MutableSet<String>,
    ): Boolean {
        var complete = true
        val zone = ZoneId.systemDefault()
        val filter = TimeRangeFilter.between(
            LocalDateTime.ofInstant(since, zone).toLocalDate().atStartOfDay(),
            LocalDateTime.ofInstant(until, zone),
        )

        suspend fun agg(
            type: KClass<out Record>,
            metric: AggregateMetric<*>,
            name: String,
            custom: String?,
            unit: String,
            extract: (AggregationResult) -> Double?,
        ) {
            if (HealthPermission.getReadPermission(type) !in granted) return
            try {
                val changed = changedSince?.let {
                    val written = mutableSetOf<LocalDate>()
                    // A record can begin on the evening before.
                    readAllRecords(type, TimeRangeFilter.between(since.minus(1, ChronoUnit.DAYS), until)).filter { it.writtenAfter(changedSince) }
                        .forEach { rec -> addDays(rec, zone, written) }
                    written
                }
                if (changed?.isEmpty() == true) return
                client.aggregateGroupByPeriod(
                    AggregateGroupByPeriodRequest(setOf(metric), filter, Period.ofDays(1)),
                ).forEach { bucket ->
                    val v = extract(bucket.result) ?: return@forEach
                    if (v <= 0.0) return@forEach
                    val day = bucket.startTime.toLocalDate()
                    if (changed != null && day !in changed) return@forEach
                    bucket.result.dataOrigins.mapTo(sources) { it.packageName }
                    out += HcSample(name, v, null, unit, dayTotalStamp(day, zone, until), custom, totalDay = day)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (e !is UnsupportedOperationException) {
                    complete = false
                    lastUnread += typeLabel(type)
                }
                DevLog.w(TAG) { "aggregate $name failed: ${e.message}" }
            }
        }

        agg(StepsRecord::class, StepsRecord.COUNT_TOTAL, "steps", null, "steps") {
            it[StepsRecord.COUNT_TOTAL]?.toDouble()
        }
        agg(DistanceRecord::class, DistanceRecord.DISTANCE_TOTAL, "other", "distance", "km") {
            it[DistanceRecord.DISTANCE_TOTAL]?.inKilometers
        }
        // "Total" energy includes resting/BMR (~2000 kcal/day even with no activity), so name
        // it clearly — otherwise a "calories" series reads like a bug on rest days.
        agg(TotalCaloriesBurnedRecord::class, TotalCaloriesBurnedRecord.ENERGY_TOTAL, "other", "calories_burned", "kcal") {
            it[TotalCaloriesBurnedRecord.ENERGY_TOTAL]?.inKilocalories
        }
        agg(ActiveCaloriesBurnedRecord::class, ActiveCaloriesBurnedRecord.ACTIVE_CALORIES_TOTAL, "other", "active_calories", "kcal") {
            it[ActiveCaloriesBurnedRecord.ACTIVE_CALORIES_TOTAL]?.inKilocalories
        }
        agg(FloorsClimbedRecord::class, FloorsClimbedRecord.FLOORS_CLIMBED_TOTAL, "other", "floors", "floors") {
            it[FloorsClimbedRecord.FLOORS_CLIMBED_TOTAL]
        }
        agg(HydrationRecord::class, HydrationRecord.VOLUME_TOTAL, "other", "hydration", "L") {
            it[HydrationRecord.VOLUME_TOTAL]?.inLiters
        }
        return complete
    }

    companion object {
        /** Stands among [changeTypes] for the permission to read data from before the first 30 days. */
        const val HISTORY = "History"
        val WORKOUTS = ExerciseSessionRecord::class.simpleName.orEmpty()
        private const val EXERCISE_ROUTES = "android.permission.health.READ_EXERCISE_ROUTES"
        private const val TAG = "MMHealth"
        private const val MAX_READ_PAGES = 1000
        private const val EMIT_SAMPLES = 2000
        private const val WORKOUT_PAGE = 20
        private const val MAX_RECORD_DAYS = 31L
    }
}
