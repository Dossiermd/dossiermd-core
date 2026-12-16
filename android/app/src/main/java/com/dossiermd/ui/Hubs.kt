package com.dossiermd.ui

import com.dossiermd.data.ResolvedWindow
import com.dossiermd.data.TileDetail
import com.dossiermd.data.TileResult
import java.math.BigDecimal
import java.math.RoundingMode
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import kotlin.math.roundToLong

/**
 * DIY condition hubs — the shared client twins T1–T6, identical in behaviour and copy to web
 * `web/src/lib/hubs.ts` and iOS `ios/DossierMD/UI/Hubs.swift`. Pinned by the
 * `// Hubs` block of TwinLogicTest.kt ↔ web `hubs.test.ts` ↔ iOS TwinLogicTests.swift on the SAME
 * vectors. Presentation only: every number a tile shows is computed server-side
 * (app/services/hubs/) — nothing in this file derives a statistic.
 */

// --- The grid ---------------------------------------------------------------------------

/** A tile's placement: the grid's column count and how many of them this tile spans. */
data class HubColumns(val columns: Int, val span: Int)

/** desktop ≥ 1024, tablet ≥ 600, phone < 600 (window width; dp on Android). */
fun hubBreakpoint(widthPx: Int): String = when {
    widthPx >= 1024 -> "desktop"
    widthPx >= 600 -> "tablet"
    else -> "phone"
}

/** Desktop 4 columns (¼ = 1, ½ = 2, full = 4), tablet 2 (¼ and ½ = 1, full = 2), phone 1
 *  (everything full, in order). A missing or unknown width reads as `half`. */
fun hubColumns(width: String?, breakpoint: String): HubColumns {
    val w = when (width) {
        "quarter", "full" -> width
        else -> "half"
    }
    return when (breakpoint) {
        "desktop" -> HubColumns(
            4,
            when (w) {
                "quarter" -> 1
                "full" -> 4
                else -> 2
            },
        )
        "tablet" -> HubColumns(2, if (w == "full") 2 else 1)
        else -> HubColumns(1, 1)
    }
}

// --- Tile status copy -------------------------------------------------------------------

/** The one sentence a non-ok tile shows (null for `ok`/`client`). `{have}`/`{need}` come from
 *  [detail]; a missing detail falls back to the generic insufficient line; an unknown status reads
 *  as the `unavailable` default. */
fun tileStatusMessage(status: String, reason: String?, detail: TileDetail?): String? {
    val have = detail?.have
    val need = detail?.need
    return when (status) {
        "ok", "client" -> null
        "empty" -> "No data in this window yet."
        "insufficient" -> when {
            reason == "not_enough_days" && have != null && need != null ->
                "Not enough overlapping days yet — $have of $need."
            reason == "not_enough_readings" && have != null && need != null ->
                "Not enough readings to compare yet — $have of $need."
            else -> "Not enough data yet."
        }
        "forbidden" -> when (reason) {
            "journal_private" -> "This journal is private."
            "private_item" -> "Hidden because it's marked private."
            else -> "You don't have access to this."
        }
        "unavailable" -> when (reason) {
            "window_too_long" -> "Only available for windows up to 90 days."
            "too_much_data" -> "Too much data for this window — choose a shorter one."
            "rollups_incomplete" -> "Still preparing long-range data — try a shorter window."
            "reference_missing" -> "Something this tile uses no longer exists."
            "no_reference_band" -> "No reference range is set for this series."
            else -> "This tile couldn't be loaded."
        }
        else -> "This tile couldn't be loaded."
    }
}

// --- Correlation wording ----------------------------------------------------------------

/** Fixed caption on every correlation tile (compliance wellness posture — never causal). */
const val CORRELATION_CAPTION = "An association, not a cause."

fun correlationStrengthLabel(strength: String, direction: String, likelyChance: Boolean): String {
    if (likelyChance || strength == "none") return "No clear link"
    if (direction != "positive" && direction != "negative") return "No clear link"
    val s = when (strength) {
        "weak" -> "Weak"
        "moderate" -> "Moderate"
        "strong" -> "Strong"
        else -> return "No clear link"
    }
    return "$s $direction link"
}

// --- Tile kinds -------------------------------------------------------------------------

val TILE_KIND_LABELS: Map<String, String> = linkedMapOf(
    "stat" to "Number",
    "chart" to "Chart",
    "adherence" to "Adherence",
    "lab_trend" to "Lab trend",
    "sleep" to "Sleep",
    "mood" to "Mood",
    "appointments" to "Appointments",
    "note" to "Note",
    "overlay" to "Overlay chart",
    "correlation" to "Correlation",
    "compare" to "Compare periods",
    "glucose" to "Glucose (time in range)",
    "insulin" to "Insulin",
    "carbs" to "Carbs",
    "triggers" to "Trigger finder",
    "stand_test" to "Stand test",
    "episodes" to "Episodes",
    "assessment" to "Questionnaire scores",
    "documents" to "Documents",
    "screening" to "Screening",
    "medications" to "Medications",
)

/** One labelled group of the "Add tile" sheet (an ordered list of `{label, kinds}`). */
data class TileKindGroup(val label: String, val kinds: List<String>)

val TILE_KIND_GROUPS: List<TileKindGroup> = listOf(
    TileKindGroup("At a glance", listOf("stat", "chart", "adherence", "lab_trend", "sleep", "mood", "appointments", "note")),
    TileKindGroup("Analysis", listOf("overlay", "correlation", "compare")),
    TileKindGroup(
        "Condition panels",
        listOf(
            "glucose", "insulin", "carbs", "triggers", "stand_test", "episodes", "assessment",
            "documents", "screening", "medications",
        ),
    ),
)

/** Creating these is gated by the `hub_builder` flag; viewing them never is. */
val ANALYSIS_KINDS: Set<String> = setOf("overlay", "correlation", "compare")

fun tileKindLabel(kind: String): String = TILE_KIND_LABELS[kind] ?: kind

// --- Accessible names -------------------------------------------------------------------

/** [v] to exactly [decimals] places, rounding HALF AWAY FROM ZERO on the number's decimal text
 *  (0.425 → "0.43", -0.425 → "-0.43") — never on its binary value, where 0.425 is 0.42499…. */
fun hubFixed(v: Double, decimals: Int): String =
    BigDecimal.valueOf(v).setScale(decimals, RoundingMode.HALF_UP).toPlainString()

/** At most one decimal, trailing `.0` dropped, half away from zero (82.0 → "82", 82.45 → "82.5"). */
fun hubNumber(v: Double): String =
    BigDecimal.valueOf(v).setScale(1, RoundingMode.HALF_UP).stripTrailingZeros().toPlainString()

/** Epoch millis of a server timestamp: offset/`Z` datetimes, naive datetimes (read as UTC) and
 *  bare dates (UTC midnight). 0 when unparseable. */
fun hubInstantMs(iso: String): Long =
    runCatching { OffsetDateTime.parse(iso).toInstant().toEpochMilli() }
        .recoverCatching { LocalDateTime.parse(iso).toInstant(ZoneOffset.UTC).toEpochMilli() }
        .recoverCatching {
            LocalDate.parse(iso.take(10)).atStartOfDay().toInstant(ZoneOffset.UTC).toEpochMilli()
        }
        .getOrDefault(0L)

/** Civil dates of a resolver window, in the response's timezone (also for saved hub data). */
fun hubWindowDates(window: ResolvedWindow, tz: String): Pair<LocalDate, LocalDate> {
    val zone = runCatching { ZoneId.of(tz) }.getOrDefault(ZoneOffset.UTC)
    fun day(iso: String) = Instant.ofEpochMilli(hubInstantMs(iso)).atZone(zone).toLocalDate()
    return day(window.start) to day(window.end)
}

/** Preset days, or elapsed custom days rounded to the nearest whole day. Local midnight/end-of-day
 *  instants can straddle an extra UTC date; DST's 23/25-hour days still round correctly. TWIN. */
fun tileWindowPhrase(window: ResolvedWindow): String {
    if (window.preset == "all") return "all time"
    val days = window.preset?.let { key -> TIME_RANGE_PRESETS.firstOrNull { it.key == key }?.days }
        ?: ((hubInstantMs(window.end) - hubInstantMs(window.start)) / 86_400_000.0).roundToLong()
    return "$days days"
}

private fun grainWord(grain: String?): String = when (grain) {
    "hour" -> "hourly ranges"
    "day" -> "daily values"
    else -> "readings"
}

/** The text alternative for a tile's chart / figure (TalkBack reads it; web `aria-label`). */
fun tileDescription(kind: String, title: String, result: TileResult, ref: com.dossiermd.data.SeriesRef? = null, locale: String = java.util.Locale.getDefault().toLanguageTag()): String {
    if (result.status != "ok") {
        val msg = tileStatusMessage(result.status, result.reason, result.detail) ?: return title
        return "$title: $msg"
    }
    return when (kind) {
        "stat" -> {
            val s = result.stat ?: return title
            val v = s.value ?: return title
            if (ref?.domain == "lab" && s.stat != "count" && s.stat != "in_range_pct") return "$title: ${statValueText(s, ref, locale)}"
            val v2 = s.value2
            val body = if (v2 != null) "${hubNumber(v)}/${hubNumber(v2)}" else hubNumber(v)
            if (s.unit.isNullOrBlank()) "$title: $body" else "$title: $body ${s.unit}"
        }
        "correlation" -> {
            val c = result.correlation ?: return title
            val label = correlationStrengthLabel(c.strength, c.direction, c.likely_chance)
            val r = c.r ?: return "$title: $label, ${c.n} days."
            "$title: $label, r = ${hubFixed(r, 2)}, ${c.n} days."
        }
        "compare" -> {
            val cmp = result.compare ?: return title
            "$title: ${cmp.rows.size} series compared."
        }
        "chart", "overlay" -> {
            val series = result.series?.series.orEmpty()
            if (series.isEmpty()) return title
            "$title: ${series.joinToString(", ") { it.label }}, ${grainWord(series.first().grain)} " +
                "over ${tileWindowPhrase(result.window)}."
        }
        else -> title
    }
}

// --- Editor / hub copy ------------------------------------------------------------------

object HubCopy {
    const val CUSTOMIZE = "Customize"
    const val DONE = "Done"
    const val ADD_TILE = "Add tile"
    const val SAVE = "Save"
    const val CANCEL = "Cancel"
    const val REMOVE_TILE = "Remove tile"
    const val MOVE_UP = "Move up"
    const val MOVE_DOWN = "Move down"
    const val SIZE = "Size"
    const val SHARE = "Share"

    /** Web only — never rendered on Android (recorded parity exception). */
    const val PRINT = "Print"
    const val NEW_HUB = "New hub"
    const val START_FROM_TEMPLATE = "Start from a template"
    const val ADD_FIRST_TILE = "Add your first tile"
    const val HIDE_HUB = "Hide this hub"
    const val SHOW_HIDDEN = "Show hidden hubs"
    const val REVERT_TO_TEMPLATE = "Revert to template"
    const val CONFLICT_TITLE = "Someone else changed this hub"
    const val LOAD_THEIRS = "Load theirs"
    const val KEEP_MINE = "Keep mine"
    const val LEFT_OUT = "Left out of the shared view"
    const val DROP_JOURNAL = "Journals are never shared"
    const val DROP_PRIVATE = "Marked private"
    const val SHARE_BLOCKED = "This hub contains information from a private condition and cannot be shared."
    const val OFFLINE = "Editing needs a connection."
    const val OWN_WINDOW = "Own window"

    const val INDEX_READ = "Dashboards for your recorded conditions, with related readings, results and documents."
    const val INDEX_BUILD = "Start from a condition template or build your own dashboard."
    const val FIRST_HUB_TITLE = "Build your first hub"
    const val FIRST_HUB_BODY = "Start from a condition template or build your own dashboard."
    const val EMPTY_HUB_TITLE = "This hub has no tiles yet"
    const val EMPTY_BUILD_BODY = "Add available readings, results and panels, or start from a condition template."
    const val EMPTY_LIST_READ = "No hubs for {person} yet."
    const val EMPTY_LIST_EDIT = "No hubs for {person} yet. Add a supported ongoing condition to see its dashboard."
    const val EMPTY_LIST_BUILD = "No hubs for {person} yet. Start from a condition template or build your own dashboard."
    const val ALL_HIDDEN = "All hubs for {person} are hidden."
    const val NO_VISIBLE_TILES = "No tiles are available in this view."
    const val MORE_READ = "Dashboards are available for supported recorded conditions."
    const val MORE_EDIT = "Add a supported ongoing condition for {person} to see its dashboard."
    const val ADD_CONDITION = "Add condition for {person}"
    const val BLANK_HUB_BODY = "Name this dashboard, then add the available tiles you want."
    const val TEMPLATE_BODY = "The template is a starting layout. You can customize its available tiles."
    const val TEMPLATE_DEFAULT_NAME = "This dashboard will be called “{title}”."
    const val NO_SELECTABLE_ITEMS = "No items are available to select."
    const val LOADING_CHOICES = "Loading available data…"
    const val CHOICES_READ_ERROR = "Couldn't load available data."
    const val PANEL_SETTINGS = "This panel uses available recorded data for this person."
    const val LOADING_TEMPLATES = "Loading templates…"
    const val TEMPLATES_READ_ERROR = "Couldn't load the templates."
    const val NO_TEMPLATES = "No templates are available."
    const val LOADING_TILE = "Loading this tile…"
    const val TILE_READ_ERROR = "Couldn't load this tile"
    const val NO_INSULIN = "No insulin doses recorded in this period."
    const val RECORD_INSULIN = "Record insulin"
    const val NO_CARBS = "No carbohydrate entries recorded in this period."
    const val ADD_FOOD = "Add food"
    const val NO_LABS = "No results recorded in this period."
    const val ADD_LABS = "Add lab results"
    const val NO_DOCUMENTS = "No documents linked to this condition."
    const val LINK_DOCUMENT = "Link a document"
    const val NO_NUMERIC_LABS = "No numeric results are available to chart in this period."
    const val DOCUMENT_NEEDS_CONDITION = "This dashboard has no linked condition for its documents."
    const val VIEW_PERSON = "View {person}'s record"
    const val ACTION_PERSON = "{action} for {person}"
    const val HELP_BUILDER = "When dashboard building is available and you can edit this person's records, you can start from a condition template or customize the available tiles."
    const val HELP_TEMPLATES = "Supported ongoing conditions can provide a dashboard from a template."
    const val HELP_CATEGORY = "View recorded dashboards and, when available, customize their tiles."
    const val TRIGGER_WINDOW = "Trigger analysis uses the last 180 days; the selected hub window does not apply."
    const val STAND_WINDOW = "Stand-test summary uses all recorded tests; the selected hub window does not apply."
    const val ARCHIVE_INTRO = "Saved dashboards as they were when this archive was made."
    const val ARCHIVE_EMPTY = "No saved dashboards in this archive."

    const val EDIT_TILE = "Edit tile"
    const val DELETE_HUB = "Delete hub"
    const val SHOW_THIS_HUB = "Show this hub"
    const val HUB_NAME = "Hub name"
    const val WIDTH_QUARTER = "Quarter width"
    const val WIDTH_HALF = "Half width"
    const val WIDTH_FULL = "Full width"
    const val HEIGHT_SHORT = "Short"
    const val HEIGHT_TALL = "Tall"
    const val STAT_LATEST = "Latest"
    const val STAT_MEAN = "Average"
    const val STAT_MIN = "Lowest"
    const val STAT_MAX = "Highest"
    const val STAT_COUNT = "Count"
    const val STAT_IN_RANGE = "In range"
    const val COMPARE_PREVIOUS = "Previous period"
    const val COMPARE_CUSTOM = "Custom periods"
    const val COMPARE_REGIMEN = "Before and after a change"
    const val BEFORE = "Before"
    const val AFTER = "After"
    const val LAG_SAME_DAY = "Same day"
    const val LAG_NEXT_DAY = "Next day"
    const val DAY_BASIS_LOCAL = "Days are counted in your time zone."
    const val DAY_BASIS_UTC = "Days are counted in UTC."
    const val MARKER_EPISODES = "Episodes"
    const val MARKER_REGIMEN = "Medication changes"
    const val MARKER_NOTES = "Chart notes"

    /** The lag-1 correlation sentence; [y] is the second series' label, verbatim. */
    fun lagSentence(y: String): String = "Each day is paired with the next day's $y."
}

// Capability and presentation twins: web/src/lib/hubs.ts ↔ iOS UI/Hubs.swift.
fun hubCanBuild(canEdit: Boolean, builderOn: Boolean, readiness: String): Boolean =
    readiness == "resolved" && canEdit && builderOn

fun hubEmptyListMessage(person: String, canEdit: Boolean, canBuild: Boolean): String =
    (if (canBuild) HubCopy.EMPTY_LIST_BUILD else if (canEdit) HubCopy.EMPTY_LIST_EDIT else HubCopy.EMPTY_LIST_READ)
        .replace("{person}", person)

fun tilePresentationState(status: String?, loading: Boolean, failed: Boolean, hasContent: Boolean?): String = when {
    status == "forbidden" -> "unavailable"
    failed -> "error"
    status == null && loading -> "loading"
    status == "empty" -> "empty"
    status == "ok" || status == "client" -> when (hasContent) {
        true -> "populated"
        false -> "empty"
        null -> if (status == "client") "loading" else "unavailable"
    }
    else -> "unavailable"
}

fun hubUsesConfiguredHeight(state: String, editing: Boolean): Boolean = editing || state == "populated"
