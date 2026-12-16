package com.dossiermd.ui

import com.dossiermd.data.HubDataOut
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.setValue
import com.dossiermd.data.HubCreate
import com.dossiermd.data.HubSummaryOut
import com.dossiermd.data.Session
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.time.LocalDate
import java.time.temporal.ChronoUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import com.dossiermd.data.CompareRow
import com.dossiermd.data.HubSeriesOut
import com.dossiermd.data.HubSharePreviewOut
import com.dossiermd.data.OmittedSeries
import com.dossiermd.data.OverlaySeries
import com.dossiermd.data.SeriesRef
import com.dossiermd.data.StatData
import com.dossiermd.data.TileDetail
import com.dossiermd.data.TileResult
import java.io.IOException
import kotlin.math.roundToLong
import retrofit2.HttpException
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubTile
import com.dossiermd.data.HubUpdate
import com.dossiermd.data.HubWindow

/**
 * DIY hubs — Android-local, PURE state and presentation helpers (unit-tested in HubStateTest;
 * no Compose UI in here). The cross-client twins are in Hubs.kt; everything in this file is
 * either platform layout (grid packing), navigation, editor state, or Android-only copy.
 */

// --- editor state ---------------------------------------------------

/** Server limit (app/schemas/hubs.py MAX_TILES). */
const val HUB_MAX_TILES = 24

/** An in-progress layout edit. [version] is the layout version the edit started from — sent
 *  back on save for optimistic concurrency (a stale one answers 409). */
data class HubDraft(
    val hubId: String,
    val version: Int,
    val title: String,
    val defaultWindow: HubWindow,
    val tiles: List<HubTile>,
    val recordId: String?,
    val position: Int?,
)

sealed interface HubEdit {
    data class Add(val tile: HubTile) : HubEdit
    data class Replace(val tile: HubTile) : HubEdit
    data class Remove(val tileId: String) : HubEdit
    data class MoveUp(val tileId: String) : HubEdit
    data class MoveDown(val tileId: String) : HubEdit
    data class Resize(val tileId: String, val width: String, val height: String) : HubEdit
    data class Retitle(val title: String) : HubEdit
    data class SetWindow(val window: HubWindow) : HubEdit

    /** "Start from a template": replace every tile with the template's. */
    data class ReplaceAll(val tiles: List<HubTile>) : HubEdit
}

fun draftFrom(hub: HubOut): HubDraft = HubDraft(
    hubId = hub.id,
    version = hub.version,
    title = hub.title,
    defaultWindow = hub.default_window,
    tiles = hub.tiles,
    recordId = hub.record_id,
    position = hub.position,
)

fun applyHubEdit(d: HubDraft, e: HubEdit): HubDraft = when (e) {
    is HubEdit.Add ->
        if (d.tiles.size >= HUB_MAX_TILES || d.tiles.any { it.id == e.tile.id }) d
        else d.copy(tiles = d.tiles + e.tile)
    is HubEdit.Replace -> d.copy(tiles = d.tiles.map { if (it.id == e.tile.id) e.tile else it })
    is HubEdit.Remove -> d.copy(tiles = d.tiles.filterNot { it.id == e.tileId })
    is HubEdit.MoveUp -> moveTile(d, e.tileId, -1)
    is HubEdit.MoveDown -> moveTile(d, e.tileId, 1)
    is HubEdit.Resize -> d.copy(
        tiles = d.tiles.map { if (it.id == e.tileId) it.copy(width = e.width, height = e.height) else it },
    )
    is HubEdit.Retitle -> d.copy(title = e.title)
    is HubEdit.SetWindow -> d.copy(defaultWindow = e.window)
    is HubEdit.ReplaceAll -> d.copy(tiles = e.tiles.take(HUB_MAX_TILES))
}

private fun moveTile(d: HubDraft, tileId: String, delta: Int): HubDraft {
    val i = d.tiles.indexOfFirst { it.id == tileId }
    val j = i + delta
    if (i < 0 || j !in d.tiles.indices) return d
    val list = d.tiles.toMutableList()
    val t = list[i]
    list[i] = list[j]
    list[j] = t
    return d.copy(tiles = list)
}

fun canMoveUp(d: HubDraft, tileId: String): Boolean = d.tiles.indexOfFirst { it.id == tileId } > 0

fun canMoveDown(d: HubDraft, tileId: String): Boolean {
    val i = d.tiles.indexOfFirst { it.id == tileId }
    return i >= 0 && i < d.tiles.size - 1
}

/** `<kind>-<n>` with the smallest free n — matches the server's `^[A-Za-z0-9_-]+$`, ≤ 40 chars. */
fun newTileId(kind: String, existing: Collection<String>): String {
    val stem = kind.replace('_', '-')
    var n = 1
    while ("$stem-$n" in existing) n++
    return "$stem-$n"
}

fun HubDraft.toUpdate(): HubUpdate = HubUpdate(
    version = version,
    title = title,
    default_window = defaultWindow,
    tiles = tiles,
    record_id = recordId,
    position = position,
)

fun hubDraftDirty(d: HubDraft, original: HubOut): Boolean =
    d.title != original.title || d.defaultWindow != original.default_window || d.tiles != original.tiles

/** "Keep mine" after a 409: MY tiles and title, re-based onto the version the server now holds,
 *  so the re-PUT is accepted. */
fun keepMine(mine: HubDraft, theirs: HubOut): HubDraft = mine.copy(hubId = theirs.id, version = theirs.version)

// --- windows ---------------------------------------------------------------------------------

/** The contract's presets — exactly the timeRange twin keys (app/schemas/hubs.py WindowPreset). */
val HUB_WINDOW_PRESETS: Set<String> = setOf("7d", "14d", "30d", "90d", "1y", "all")

/** The shared TimeRangeChips selection as the contract's window object. */
fun hubWindowOf(sel: TimeRangeSel): HubWindow {
    if (sel.preset == "custom" && sel.start != null && sel.end != null) {
        val (s, e) = rangeBounds(sel)
        if (s != null) return HubWindow(start = s.toString(), end = e.toString())
    }
    return HubWindow(preset = sel.preset.takeIf { it in HUB_WINDOW_PRESETS } ?: "90d")
}

fun rangeSelOf(w: HubWindow?): TimeRangeSel = when {
    w?.preset != null -> TimeRangeSel(preset = w.preset)
    w?.start != null && w.end != null -> TimeRangeSel(preset = "custom", start = w.start, end = w.end)
    else -> TimeRangeSel(preset = "90d")
}

/** The report link's `window_days` for a hub share: null when the chosen window IS the hub's
 *  default (the server resolves it, All included); otherwise the window's days clamped to the
 *  link's 7…365 bound (ReportShareCreate.window_days) — a non-default "All" shares the last year. */
fun shareWindowDays(sel: TimeRangeSel, hubDefault: HubWindow, today: LocalDate = todayDate()): Int? {
    if (hubWindowOf(sel) == hubDefault) return null
    val days = rangeDays(sel)?.toInt()
        ?: if (sel.preset == "custom") {
            val (s, e) = rangeBounds(sel, today)
            if (s != null) ChronoUnit.DAYS.between(s, e).toInt() + 1 else 365
        } else {
            365
        }
    return days.coerceIn(7, 365)
}

/** "in the last 30 days" / the hub default window's own phrase — what the share dialog promises. */
fun shareWindowPhrase(days: Int?, hubDefault: HubWindow): String =
    if (days != null) "in the last $days days" else windowPhrase(rangeSelOf(hubDefault))

// --- grid packing (platform layout, not a twin) ----------------------------------------------

data class HubCell(val tile: HubTile, val span: Int)

/** Tiles packed greedily into rows, in order: a tile that doesn't fit the current row starts a
 *  new one. Phone = one tile per row (all full width). */
fun hubRows(tiles: List<HubTile>, breakpoint: String): List<List<HubCell>> {
    val rows = mutableListOf<MutableList<HubCell>>()
    var used = 0
    for (t in tiles) {
        val (columns, span) = hubColumns(t.width, breakpoint)
        if (rows.isEmpty() || used + span > columns) {
            rows.add(mutableListOf())
            used = 0
        }
        rows.last().add(HubCell(t, span))
        used += span
    }
    return rows
}

// --- navigation ------------------------------------------------------------------------------

/** The list is `hubs`, one hub is `hubs/{hubId}`. */
const val HUB_ROUTE_PREFIX = "hubs/"

/** The nav route for one hub. A virtual id (`r:<record>:<n>`) carries colons, so it is
 *  URL-encoded; Navigation decodes the `{hubId}` argument back. */
fun hubRoute(hubId: String, checkin: Boolean = false): String {
    val encoded = URLEncoder.encode(hubId, StandardCharsets.UTF_8.name()).replace("+", "%20")
    return HUB_ROUTE_PREFIX + encoded + if (checkin) "?do=checkin" else ""
}

/** The hub an old `condition/<recordId>` deep link (record rows, check-in reminders) means: the
 *  record's first hub by position, preferring a visible one. */
fun hubForRecord(hubs: List<HubSummaryOut>, recordId: String): HubSummaryOut? =
    hubs.filter { it.record_id == recordId }
        .sortedWith(compareBy<HubSummaryOut>({ it.hidden }, { it.position }))
        .firstOrNull()

/** The IANA zone the resolver groups days in: the account zone, else the device zone when it is
 *  a region id (an offset id like "GMT+01:00" would 422) — null lets the server use its default. */
fun hubTz(accountTz: String?, deviceZone: String): String? =
    accountTz?.takeIf { it.isNotBlank() } ?: deviceZone.takeIf { it.contains('/') }

// --- realtime -------------------------------------------------------------------

enum class HubRefreshKind { LAYOUT, DATA }

/** A hub row changed, or a condition record did (which adds/removes a virtual hub) — A12. */
val HUB_LAYOUT_RESOURCES: Set<String> = setOf("hubs", "records")

/** Anything a tile reads (the hub-data list, incl. `metric-ranges` for bands). */
val HUB_DATA_RESOURCES: Set<String> = setOf(
    "measurements", "supplements", "lab-panels", "sleep", "journal", "doses", "episodes",
    "assessments", "nutrition", "workouts", "checkins", "stand-tests", "events",
    "measurement-annotations", "metric-ranges",
)

fun hubRefreshFor(resource: String): HubRefreshKind? = when (resource) {
    in HUB_LAYOUT_RESOURCES -> HubRefreshKind.LAYOUT
    in HUB_DATA_RESOURCES -> HubRefreshKind.DATA
    else -> null
}

/** Realtime-triggered hub-data re-fetches are coalesced over this window. */
const val HUB_REFRESH_DEBOUNCE_MS = 2_000L

/** Trailing debounce: [fire] runs once, [delayMs] after the LAST [poke] — a CGM stream posting a
 *  reading a minute must not re-resolve a hub per event burst. Thread-safe (the SSE thread pokes). */
class HubRefreshCoalescer(
    private val scope: CoroutineScope,
    private val delayMs: Long = HUB_REFRESH_DEBOUNCE_MS,
    private val fire: () -> Unit,
) {
    private var pending: Job? = null

    @Synchronized
    fun poke() {
        pending?.cancel()
        pending = scope.launch {
            delay(delayMs)
            fire()
        }
    }
}

/** Bumped by the realtime stream (ui/AppRoot.kt) and after hub writes; hub screens fold these
 *  counters into their `load` keys (same pattern as [SupplementsRefresh]). A layout change also
 *  bumps [data] — new tiles need new numbers. */
object HubsRefresh {
    var layout by mutableIntStateOf(0)
        private set
    var data by mutableIntStateOf(0)
        private set

    // Lazy: only the realtime path creates it, so JVM tests that never call [request] never touch
    // Dispatchers.Main. Firing on Main keeps the Compose state write on the UI thread.
    private val dataCoalescer by lazy {
        HubRefreshCoalescer(CoroutineScope(SupervisorJob() + Dispatchers.Main)) { data++ }
    }

    /** Immediate — after this device's own writes. */
    fun bump(kind: HubRefreshKind) {
        if (kind == HubRefreshKind.LAYOUT) layout++
        data++
    }

    /** From the realtime stream (any thread): a layout change is immediate (on Main); data
     *  changes are coalesced over [HUB_REFRESH_DEBOUNCE_MS]. */
    fun request(kind: HubRefreshKind) {
        if (kind == HubRefreshKind.LAYOUT) {
            CoroutineScope(Dispatchers.Main).launch { bump(HubRefreshKind.LAYOUT) }
        } else {
            dataCoalescer.poke()
        }
    }
}

// --- flags & onboarding ---------------------------------------------------------------------

/** The shared operator rule makes an absent `hub_builder` flag OFF. */
fun hubBuilderOn(session: Session): Boolean = session.operatorFlag("hub_builder")

/** The flag lookup hub screens pass to [tileKindAvailable]: `hub_builder` fails closed, every
 *  other key keeps [Session.flag]'s usual rule. */
fun hubFlags(session: Session): (String) -> Boolean =
    { key -> if (key == "hub_builder") hubBuilderOn(session) else session.flag(key) }

/** The hubs onboarding key — byte-identical with web/iOS `ONBOARDING_KEYS`. Android has no
 *  keys registry (screens use the literals with `Session.onboarding`), so this constant is its
 *  one definition. */
const val HUBS_ONBOARDING_KEY = "hubs"

// --- list rows, creation, actions -------------------------------------------------------------

fun tileCountLabel(n: Int): String = "$n tile${if (n == 1) "" else "s"}"

fun hubSubtitle(h: HubSummaryOut): String {
    val kind = when {
        h.is_virtual -> "From a template"
        h.customized -> "Customized"
        else -> null
    }
    return listOfNotNull(tileCountLabel(h.tile_count), kind).joinToString(" · ")
}

/** The POST body for "New hub", or null while it can't be created (a blank hub needs a title). */
fun newHubCreate(title: String, templateKey: String?, recordId: String?): HubCreate? {
    val t = title.trim()
    return if (templateKey != null) {
        HubCreate(mode = "template", template_key = templateKey, record_id = recordId, title = t.ifBlank { null })
    } else if (t.isNotEmpty()) {
        HubCreate(mode = "blank", title = t, record_id = recordId)
    } else {
        null
    }
}

/** The "Condition panels" kinds — rendered in-app by the existing self-fetching composables
 *  (the resolver answers `status = "client"` for them). */
val RICH_TILE_KINDS: Set<String> = TILE_KIND_GROUPS.last().kinds.toSet()

/** Kinds whose Android renderer fetches its own data — only the condition panels. A `lab_trend`
 *  renders the resolver's dated, unit-normalised `series`. */
val SELF_FETCHING_KINDS: Set<String> = RICH_TILE_KINDS

/** Panels whose composable already draws its own titled card — the tile frame must not wrap it
 *  in a second one. */
fun hubTileOwnsCard(kind: String): Boolean = kind in setOf("glucose", "insulin", "carbs", "triggers", "stand_test")

/** May this kind be ADDED here? Follows the feature flags of the screen each kind comes from;
 *  analysis kinds need `hub_builder`. Callers pass [hubFlags] so `hub_builder` fails
 *  closed. */
fun tileKindAvailable(kind: String, flagOn: (String) -> Boolean): Boolean = when (kind) {
    // TWIN: web HubRichTile.TILE_KIND_FLAG ↔ iOS HubState.tileKindAvailable.
    "documents" -> flagOn("documents")
    "lab_trend" -> flagOn("labs")
    "sleep" -> flagOn("sleep")
    "mood" -> flagOn("journal")
    "adherence" -> flagOn("supplements") || flagOn("medications")
    "medications" -> flagOn("medications")
    "carbs" -> flagOn("nutrition")
    "triggers", "stand_test" -> flagOn("trigger_finder")
    "episodes" -> flagOn("episodes")
    "assessment" -> flagOn("assessments")
    "screening" -> flagOn("screening")
    in ANALYSIS_KINDS -> flagOn("hub_builder")
    else -> true
}

/** May this kind be SHOWN? Viewing an analysis tile is never gated beyond condition_hubs. */
fun tileKindVisible(kind: String, flagOn: (String) -> Boolean): Boolean =
    kind in ANALYSIS_KINDS || tileKindAvailable(kind, flagOn)

/** Which hub-level actions apply: a virtual or template hub can be hidden; a customised row
 *  can be reverted only when DELETE restores its virtual template. Any saved row without a
 *  restorable template can be deleted. A virtual hub can only be hidden — DELETE answers 409
 *  `hub_is_virtual`. */
fun hubActions(hub: HubOut): Set<String> {
    val templated = hub.is_virtual || hub.template_key != null
    return buildSet {
        if (templated) add("hide")
        if (!hub.is_virtual && hub.customized && hub.template_restorable) add("revert")
        if (!hub.is_virtual && !hub.template_restorable) add("delete")
    }
}

/** Revert is guarded at write time. A 409 keeps the hub and reloads its available actions.
 *  TWIN: iOS UI/HubState.swift revertHub. The screen's existing write path shows the error. */
suspend fun revertHub(api: com.dossiermd.data.ApiService, familyId: String, hubId: String, onConflict: () -> Unit) {
    try {
        api.deleteHub(familyId, hubId, revert = true)
    } catch (failure: HttpException) {
        if (failure.code() == 409) onConflict()
        throw failure
    }
}

/** What the live preview depends on: tile content, not order or size — so Move up/down and the
 *  size menu don't re-run the resolver. */
fun previewKey(tiles: List<HubTile>): List<HubTile> =
    tiles.map { it.copy(width = null, height = null) }.sortedBy { it.id }

// --- series refs ------------------------------------------------------------------------------

/** app/schemas/hubs.py DOMAIN_FIELDS' first entry per domain — the server's implicit `field`. */
val DOMAIN_DEFAULT_FIELD: Map<String, String?> = mapOf(
    "measurement" to "value",
    "lab" to null,
    "supplement" to "intakes",
    "dose" to "amount",
    "sleep" to "duration",
    "mood" to "mood",
    "nutrition" to null,
    "exercise" to "active_minutes",
    "episode" to "count",
    "checkin" to null,
    "assessment" to "score",
)

fun normalizedRef(r: SeriesRef): SeriesRef = r.copy(field = r.field ?: DOMAIN_DEFAULT_FIELD[r.domain])

fun sameRef(a: SeriesRef, b: SeriesRef): Boolean = normalizedRef(a) == normalizedRef(b)

fun <T> toggledIn(list: List<T>, item: T): List<T> = if (item in list) list - item else list + item

// --- editor defaults ---------------------------------------------------------------------------

/** A new tile of [kind] carrying ONLY its own kind's fields — the server's per-kind
 *  `extra="forbid"` rejects a field that belongs to another kind. */
fun defaultTile(kind: String, id: String): HubTile = when (kind) {
    "stat" -> HubTile(id = id, kind = kind, width = "quarter", height = "short", stat = "latest", compare = "none")
    "chart" -> HubTile(id = id, kind = kind, width = "full", height = "tall", regimen = false, annotations = true)
    "adherence", "medications" -> HubTile(id = id, kind = kind, width = "half", height = "tall", supplement_ids = emptyList())
    "appointments" -> HubTile(id = id, kind = kind, width = "half", height = "short", days_ahead = 30)
    "note" -> HubTile(id = id, kind = kind, width = "half", height = "short", text = "")
    "overlay" -> HubTile(id = id, kind = kind, width = "full", height = "tall", series = emptyList(), markers = emptyList())
    "correlation" -> HubTile(id = id, kind = kind, width = "half", height = "tall", lag_days = 0)
    "compare" -> HubTile(id = id, kind = kind, width = "full", height = "short", refs = emptyList(), stat = "mean", mode = "previous_period")
    "episodes" -> HubTile(id = id, kind = kind, width = "half", height = "short", kinds = emptyList())
    "screening" -> HubTile(id = id, kind = kind, width = "half", height = "short", keys = emptyList())
    "glucose", "insulin", "carbs", "triggers", "stand_test" -> HubTile(id = id, kind = kind, width = "full", height = "tall")
    else -> HubTile(id = id, kind = kind, width = "half", height = "short")
}

/** Switch a compare tile's mode, clearing the fields the other modes use. */
fun withCompareMode(t: HubTile, mode: String): HubTile = when (mode) {
    "custom" -> t.copy(mode = mode, supplement_id = null, edge = null, days = null)
    "regimen_change" -> t.copy(mode = mode, a = null, b = null, edge = t.edge ?: "start", days = t.days ?: 30)
    else -> t.copy(mode = "previous_period", a = null, b = null, supplement_id = null, edge = null, days = null)
}

/** Series the picker may offer for [kind] — the rest are shown greyed out. */
fun seriesAllowed(kind: String, stat: String?, s: HubSeriesOut): Boolean = when (kind) {
    "chart" -> s.ref.domain == "measurement"
    "lab_trend" -> s.ref.domain == "lab"
    "stat", "compare" -> stat != "in_range_pct" || s.ref.domain == "measurement"
    "overlay", "correlation" -> true
    else -> false
}

/** "12 readings · kg" / "1 day · h" — the picker's second line. */
fun seriesMeta(s: HubSeriesOut): String {
    val noun = if (s.native_grain == "day") "day" else "reading"
    val count = "${s.count} $noun${if (s.count == 1) "" else "s"}"
    return listOfNotNull(count, s.unit?.takeIf { it.isNotBlank() }).joinToString(" · ")
}

private fun windowIncomplete(w: HubWindow?): Boolean = w?.start == null || w.end == null

private fun windowReversed(w: HubWindow?): Boolean {
    val s = w?.start ?: return false
    val e = w.end ?: return false
    return s > e
}

/** Why "Add tile" is disabled, or null when the tile is valid (mirrors the server validators). */
fun tileConfigProblem(t: HubTile): String? = when (t.kind) {
    "stat" -> when {
        t.ref == null -> "Choose a series."
        t.stat == "in_range_pct" && t.ref.domain != "measurement" -> "% in range needs a measurement."
        else -> null
    }
    "chart" -> when {
        t.ref == null -> "Choose a series."
        t.ref.domain != "measurement" -> "Charts show one measurement — choose a measurement."
        else -> null
    }
    "lab_trend" -> if (t.analyte.isNullOrBlank()) "Choose a lab test." else null
    "note" -> if ((t.text ?: "").length > 2000) "Notes can be up to 2000 characters." else null
    "overlay" -> when {
        t.series.isNullOrEmpty() -> "Choose at least one series."
        t.series.size > 4 -> "An overlay holds up to 4 series."
        else -> null
    }
    "correlation" -> when {
        t.x == null || t.y == null -> "Choose two series."
        sameRef(t.x, t.y) -> "Choose two different series."
        else -> null
    }
    "compare" -> when {
        t.refs.isNullOrEmpty() -> "Choose at least one series."
        t.refs.size > 4 -> "Compare up to 4 series."
        t.stat == "in_range_pct" && t.refs.any { it.domain != "measurement" } -> "% in range needs measurements."
        t.mode == "custom" && (windowIncomplete(t.a) || windowIncomplete(t.b)) -> "Choose both periods."
        t.mode == "custom" && (windowReversed(t.a) || windowReversed(t.b)) ->
            "Each period needs a start on or before its end."
        t.mode == "regimen_change" && (t.supplement_id == null || t.edge == null || t.days == null) ->
            "Choose the medication change to compare around."
        else -> null
    }
    "triggers" -> if (t.pack.isNullOrBlank()) "Choose a condition pack." else null
    "assessment" -> if (t.questionnaire_key.isNullOrBlank()) "Choose a questionnaire." else null
    else -> null
}

/** A title for a new tile from what it shows (null = the kind label is title enough). */
fun suggestedTitle(t: HubTile, labelOf: (SeriesRef) -> String?): String? = when (t.kind) {
    "stat", "chart" -> t.ref?.let(labelOf)
    "lab_trend" -> t.analyte?.let { labelOf(SeriesRef(domain = "lab", key = it)) }
    "correlation" -> {
        val x = t.x?.let(labelOf)
        val y = t.y?.let(labelOf)
        if (x != null && y != null) "$x vs $y" else null
    }
    "overlay" -> t.series.orEmpty().mapNotNull { labelOf(it.ref) }.takeIf { it.isNotEmpty() }?.joinToString(" · ")
    "compare" -> t.refs.orEmpty().mapNotNull(labelOf).takeIf { it.isNotEmpty() }?.joinToString(" · ")
    else -> null
}

fun finalizeTile(t: HubTile, labelOf: (SeriesRef) -> String?): HubTile =
    if (t.title.isNullOrBlank()) t.copy(title = suggestedTitle(t, labelOf)) else t

/** What a tile is called on screen: the user's title, else what the data says, else the kind. */
fun defaultTileTitle(t: HubTile, result: TileResult?): String {
    t.title?.takeIf { it.isNotBlank() }?.let { return it }
    val fromResult = when (t.kind) {
        "stat" -> result?.stat?.label?.takeIf { it.isNotBlank() } // A7
        "chart", "overlay", "lab_trend" ->
            result?.series?.series?.map { it.label }?.takeIf { it.isNotEmpty() }?.joinToString(" · ")
        "correlation" -> result?.correlation?.let { "${it.x_label} vs ${it.y_label}" }
        "compare" -> result?.compare?.rows?.map { it.label }?.takeIf { it.isNotEmpty() }?.joinToString(" · ")
        else -> null
    }
    if (fromResult != null) return fromResult
    val ref = t.ref
    if (ref != null && ref.domain == "measurement") return seriesLabel(ref.key)
    return tileKindLabel(t.kind)
}

/** The status line a tile frame shows INSTEAD of its content, or null to render the content.
 *  A data tile whose hub-data read failed says so — it is never drawn as an empty tile; tiles
 *  that fetch their own data (and notes) never wait on hub-data. A completed snapshot may predate
 *  its layout, so a missing result then is unavailable rather than indefinitely loading. */
fun tileFrameMessage(kind: String, result: TileResult?, dataFailed: Boolean, dataLoading: Boolean = true): String? {
    // TWIN: iOS HubState.tileFrameMessage, web HubTileView.staticPresentation.
    // Python resolve_adherence's successful empty payload needs the no-schedule body.
    if (kind == "adherence" && result?.status == "empty") {
        return if (result.supplements != null && result.intakes != null) null
        else tileStatusMessage("unavailable", null, null)
    }
    if (result != null) return tileStatusMessage(result.status, result.reason, result.detail)
    if (kind in SELF_FETCHING_KINDS || kind == "note") return null
    return if (dataFailed || !dataLoading) tileStatusMessage("unavailable", null, null) else null
}

// --- editor choices (value → HubCopy label) --------------------------------

val STAT_OPTIONS: List<Pair<String, String>> = listOf(
    "latest" to HubCopy.STAT_LATEST,
    "mean" to HubCopy.STAT_MEAN,
    "min" to HubCopy.STAT_MIN,
    "max" to HubCopy.STAT_MAX,
    "count" to HubCopy.STAT_COUNT,
    "in_range_pct" to HubCopy.STAT_IN_RANGE,
)
val STAT_LABELS: Map<String, String> = STAT_OPTIONS.toMap()
val COMPARE_STAT_OPTIONS: List<Pair<String, String>> = STAT_OPTIONS.filter { it.first != "latest" }
val COMPARE_MODE_OPTIONS: List<Pair<String, String>> = listOf(
    "previous_period" to HubCopy.COMPARE_PREVIOUS,
    "custom" to HubCopy.COMPARE_CUSTOM,
    "regimen_change" to HubCopy.COMPARE_REGIMEN,
)
val LAG_OPTIONS: List<Pair<String, String>> = listOf("0" to HubCopy.LAG_SAME_DAY, "1" to HubCopy.LAG_NEXT_DAY)
val OVERLAY_MARKER_OPTIONS: List<Pair<String, String>> = listOf(
    "episodes" to HubCopy.MARKER_EPISODES,
    "regimen_changes" to HubCopy.MARKER_REGIMEN,
    "annotations" to HubCopy.MARKER_NOTES,
)

/** The Size menu: width and height are chosen separately (the other dimension is kept). */
val HUB_WIDTH_OPTIONS: List<Pair<String, String>> = listOf(
    "quarter" to HubCopy.WIDTH_QUARTER,
    "half" to HubCopy.WIDTH_HALF,
    "full" to HubCopy.WIDTH_FULL,
)
val HUB_HEIGHT_OPTIONS: List<Pair<String, String>> = listOf(
    "short" to HubCopy.HEIGHT_SHORT,
    "tall" to HubCopy.HEIGHT_TALL,
)

/** One muted line per series the resolver left out in-app (e.g. a private journal) —
 *  `"{label}: {tileStatusMessage("forbidden"|"unavailable", reason)}"`. */
fun omittedLine(o: OmittedSeries): String {
    val status = if (o.reason == "journal_private" || o.reason == "private_item") "forbidden" else "unavailable"
    return "${o.label}: ${tileStatusMessage(status, o.reason, null)}"
}

// --- figure text --------------------------------------------------------------------------------

private fun unitSuffix(stat: String, unit: String?): String = when (stat) {
    "in_range_pct" -> "%"
    "count" -> ""
    else -> unit?.takeIf { it.isNotBlank() }?.let { " $it" } ?: ""
}

// ↔ web StatTile/CompareBars ↔ iOS UI/HubState.swift. Counts/percentages keep hub formatting.
private fun hubStatNumber(v: Double, stat: String, unit: String?, ref: SeriesRef?, locale: String): String =
    if (ref?.domain == "lab" && stat != "count" && stat != "in_range_pct")
        formatLabValue(ref.key, v, unit, locale) else hubNumber(v)

/** The big figure of a Number tile ("82 kg", "120/80 mmHg", "76.5%", "14", "—"). */
fun statValueText(s: StatData, ref: SeriesRef? = null, locale: String = java.util.Locale.getDefault().toLanguageTag()): String {
    val v = s.value ?: return "—"
    if (s.stat == "count") return v.roundToLong().toString()
    val v2 = s.value2
    val format = { value: Double -> hubStatNumber(value, s.stat, s.unit, ref, locale) }
    val body = if (v2 != null && s.stat != "in_range_pct") "${format(v)}/${format(v2)}" else format(v)
    return body + unitSuffix(s.stat, s.unit)
}

/** The "vs previous period" line: the server's delta, or the withheld copy when either side has
 *  fewer than SPARSE_READINGS; null when no comparison was asked for. */
fun statDeltaText(s: StatData, ref: SeriesRef? = null, locale: String = java.util.Locale.getDefault().toLanguageTag()): String? {
    val prevN = s.previous_n ?: return null
    val d = s.delta ?: return tileStatusMessage(
        "insufficient",
        "not_enough_readings",
        TileDetail(have = minOf(s.n, prevN), need = SPARSE_READINGS),
    )
    val sign = if (d > 0) "+" else ""
    val unit = when (s.stat) {
        "in_range_pct" -> " points"
        "count" -> ""
        else -> s.unit?.takeIf { it.isNotBlank() }?.let { " $it" } ?: ""
    }
    return "$sign${hubStatNumber(d, s.stat, s.unit, ref, locale)}$unit vs previous period"
}

/** The hub tile's verdict chip — the one shared range wording ([rangeVerdictWord]). */
fun inRangeLabel(v: String): String = rangeVerdictWord(v)

fun compareCellText(value: Double?, unit: String?, stat: String, n: Int, ref: SeriesRef? = null, locale: String = java.util.Locale.getDefault().toLanguageTag()): String {
    val v = value?.let {
        if (stat == "count") it.roundToLong().toString() else hubStatNumber(it, stat, unit, ref, locale) + unitSuffix(stat, unit)
    } ?: "—"
    return "$v · n = $n"
}

fun compareDeltaText(row: CompareRow, stat: String, locale: String = java.util.Locale.getDefault().toLanguageTag()): String {
    val d = row.delta
    if (d == null || row.withheld) {
        return tileStatusMessage(
            "insufficient",
            "not_enough_readings",
            TileDetail(have = minOf(row.a_n, row.b_n), need = SPARSE_READINGS),
        ) ?: "Not enough data yet."
    }
    val sign = if (d > 0) "+" else ""
    return "Change: $sign${hubStatNumber(d, stat, row.unit, row.ref, locale)}${unitSuffix(stat, row.unit)}"
}

/** TalkBack uses the same values as the visible compare row. ↔ iOS compareRowDescription. */
fun compareRowDescription(row: CompareRow, stat: String, locale: String = java.util.Locale.getDefault().toLanguageTag()): String =
    "${row.label}: ${HubCopy.BEFORE.lowercase(java.util.Locale.ROOT)} ${compareCellText(row.a, row.unit, stat, row.a_n, row.ref, locale)}, " +
        "${HubCopy.AFTER.lowercase(java.util.Locale.ROOT)} ${compareCellText(row.b, row.unit, stat, row.b_n, row.ref, locale)}"

/** The value-axis title under a compare chart. */
fun compareAxisTitle(stat: String): String = "${STAT_LABELS[stat] ?: stat} per period"

/** (what, why) pairs for the share dialog's "Left out of the shared view" list. */
fun shareDrops(preview: HubSharePreviewOut, tiles: List<HubTile>): List<Pair<String, String>> =
    preview.dropped.map { d ->
        val name = d.series_label
            ?: d.tile_title
            ?: tiles.firstOrNull { it.id == d.tile_id }?.let { defaultTileTitle(it, null) }
            ?: "A tile"
        name to if (d.reason == "journal") HubCopy.DROP_JOURNAL else HubCopy.DROP_PRIVATE
    }

// --- errors ---------------------------------------------------------------------------------------

/** A hub write that failed: offline copy on a transport failure (layout edits are never queued),
 *  else the server's reason. */
fun hubWriteError(e: Throwable): String = when (e) {
    is IOException -> HubCopy.OFFLINE
    is HttpException -> httpDetail(e) ?: "That didn't save — try again."
    else -> "That didn't save — try again."
}

fun hubReadError(e: Throwable?): String =
    if (e is HttpException && e.code() == 404) "This hub no longer exists." else "Couldn't load this hub — pull again later."

/** Exact saved local dates, not a relative preset evaluated again on the day of reopening.
 *  Resolver windows are inclusive; use the returned end instant in the saved timezone.
 *  Counterpart: HubState.swift hubSnapshotRange. */
fun hubSnapshotRange(data: HubDataOut): TimeRangeSel {
    val (start, end) = hubWindowDates(data.window, data.tz)
    return TimeRangeSel("custom", start.toString(), end.toString())
}
