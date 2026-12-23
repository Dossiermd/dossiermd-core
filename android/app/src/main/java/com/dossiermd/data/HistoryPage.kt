package com.dossiermd.data

import com.google.gson.Gson
import kotlinx.coroutines.CancellationException
import retrofit2.HttpException
import retrofit2.Response

// History pages. TWIN: web `web/src/lib/historyPage.ts` ↔ iOS `Data/HistoryPage.swift`.
// The server answers ONE newest-first page per request (`limit` 1..500, default 100) and sends
// `X-Next-Cursor` only when an older page exists; the cursor goes back with the SAME filters. There
// is no total count, so a client that stops early must say so (`complete = false`) instead of
// presenting the prefix as the whole history.

/** Rows per request: the server's maximum. A larger `limit` is a 422 `history_page_too_large`. */
const val HISTORY_PAGE_LIMIT = 500
/** One collection walks at most this many pages before handing the rest to "Load more". */
const val HISTORY_MAX_PAGES = 20
/** …or this many rows. */
const val HISTORY_MAX_ROWS = 10_000
/** …or this many bytes of UTF-8 JSON (8 MiB). */
const val HISTORY_MAX_BYTES = 8_388_608
const val NEXT_CURSOR_HEADER = "X-Next-Cursor"

/** One server page: its rows, the older page's cursor (null on the last page) and its JSON size. */
data class HistoryPage<T>(val items: List<T>, val nextCursor: String?, val bytes: Int = 0)

/**
 * What a collection gathered. `complete` is true ONLY when the server said there was nothing older;
 * otherwise `nextCursor` is where "Load more" resumes (null when it cannot — a repeated cursor).
 */
data class CollectedHistory<T>(val items: List<T>, val complete: Boolean, val nextCursor: String?) {
    /** This window with [next] (a continuation from [nextCursor]) appended, deduplicated by id. */
    fun merging(next: CollectedHistory<T>, idOf: (T) -> String): CollectedHistory<T> =
        CollectedHistory(dedupById(items + next.items, idOf), next.complete, next.nextCursor)

    /** For a snapshot that may only be published whole (the offline vault). */
    fun completeOrThrow(): List<T> = if (complete) items else throw IncompleteHistoryException()
}

/** A history that could not be read to its end inside the budget. */
class IncompleteHistoryException : IllegalStateException("history read stopped before its end")

internal fun <T> dedupById(items: List<T>, idOf: (T) -> String): List<T> {
    val seen = HashSet<String>()
    return items.filter { seen.add(idOf(it)) }
}

/**
 * Walks pages from [startCursor] (null = the newest page) until the server reports no older page
 * (complete) or the budget — [maxPages] pages, [HISTORY_MAX_ROWS] rows, [maxBytes] bytes — runs out
 * (incomplete, keeping the unconsumed cursor). A failed page after at least one landed returns the
 * prefix as incomplete, never as complete; a failure before ANY page landed rethrows, so the screen's
 * own read-failure state (and the offline fallback) owns it. Cancellation always propagates. A cursor
 * the server repeats stops the walk as incomplete with no cursor (continuing would loop).
 * Shared rules (web historyPage.ts ↔ iOS): a failed page — a 422
 * `history_page_too_large` included — is left UNCONSUMED (`nextCursor` = its cursor, so "Load more"
 * retries exactly it); a landed page is always consumed, even one that alone passes the byte budget,
 * so a walk always progresses; a short page that still carries a cursor continues.
 */
suspend fun <T> collectHistoryWindow(
    idOf: (T) -> String,
    startCursor: String? = null,
    maxPages: Int = HISTORY_MAX_PAGES,
    maxBytes: Int = HISTORY_MAX_BYTES,
    fetchPage: suspend (cursor: String?) -> HistoryPage<T>,
): CollectedHistory<T> {
    val items = ArrayList<T>()
    val ids = HashSet<String>()
    val seenCursors = HashSet<String>()
    startCursor?.let(seenCursors::add)
    var cursor = startCursor
    var pages = 0
    var rows = 0
    var bytes = 0L
    while (true) {
        if (pages >= maxPages || rows >= HISTORY_MAX_ROWS || bytes >= maxBytes) {
            return CollectedHistory(items, complete = false, nextCursor = cursor)
        }
        val page = try {
            fetchPage(cursor)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            if (pages == 0) throw failure
            return CollectedHistory(items, complete = false, nextCursor = cursor)
        }
        pages++
        rows += page.items.size
        bytes += page.bytes
        page.items.forEach { if (ids.add(idOf(it))) items.add(it) }
        val next = page.nextCursor?.takeIf { it.isNotEmpty() }
            ?: return CollectedHistory(items, complete = true, nextCursor = null)
        if (!seenCursors.add(next)) return CollectedHistory(items, complete = false, nextCursor = null)
        cursor = next
    }
}

private val pageGson = Gson()

/**
 * A Retrofit page answer as a [HistoryPage]. A non-2xx answer throws [HttpException] exactly as a
 * plain `List<T>` method would, so the offline policy and every read-failure path see the same error.
 */
fun <T> Response<List<T>>.historyPage(): HistoryPage<T> {
    if (!isSuccessful) throw HttpException(this)
    val rows = body().orEmpty()
    // The converted body keeps the wire Content-Length when the server sent one; a gzip/chunked
    // answer has none, so measure the rows' JSON instead.
    val wire = raw().body.contentLength()
    val bytes = if (wire > 0 || rows.isEmpty()) wire.coerceAtLeast(0) else pageGson.toJson(rows).toByteArray(Charsets.UTF_8).size.toLong()
    return HistoryPage(rows, headers()[NEXT_CURSOR_HEADER], bytes.coerceAtMost(Int.MAX_VALUE.toLong()).toInt())
}

// --- the history collections (every caller pages through these) -----------------------
// `cursor` resumes a window ("Load more"); the filters must be the ones the window started with.

suspend fun ApiService.newbornLogHistory(
    familyId: String, memberId: String? = null, start: String? = null, end: String? = null, cursor: String? = null,
): CollectedHistory<NewbornLogOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    newbornLogs(familyId, memberId, start, end, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.pregnancyHistory(
    familyId: String, memberId: String? = null, cursor: String? = null,
): CollectedHistory<PregnancyOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    pregnancies(familyId, memberId, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.pregnancyLogHistory(
    familyId: String, pregnancyId: String, start: String? = null, end: String? = null, cursor: String? = null,
): CollectedHistory<PregnancyLogOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    pregnancyLogs(familyId, pregnancyId, start, end, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.episodeHistory(
    familyId: String, memberId: String? = null, start: String? = null, end: String? = null, cursor: String? = null,
): CollectedHistory<EpisodeOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    episodes(familyId, memberId, start, end, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.geneticVariantHistory(
    familyId: String, memberId: String? = null, cursor: String? = null,
): CollectedHistory<GeneticVariantOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    geneticVariants(familyId, memberId, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.careProviderHistory(
    familyId: String, memberId: String? = null, cursor: String? = null,
): CollectedHistory<CareProviderOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    careProviders(familyId, memberId, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.insurancePolicyHistory(
    familyId: String, memberId: String? = null, cursor: String? = null,
): CollectedHistory<InsurancePolicyOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    insurancePolicies(familyId, memberId, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.insuranceClaimHistory(
    familyId: String, memberId: String? = null, policyId: String? = null, cursor: String? = null,
): CollectedHistory<InsuranceClaimOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    insuranceClaims(familyId, memberId, policyId, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.medicalExpenseHistory(
    familyId: String, memberId: String? = null, policyId: String? = null, cursor: String? = null,
): CollectedHistory<MedicalExpenseOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    medicalExpenses(familyId, memberId, policyId, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.foodEntryHistory(
    familyId: String, memberId: String?, start: String? = null, end: String? = null, cursor: String? = null,
): CollectedHistory<FoodEntryOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    foodEntries(familyId, memberId, start, end, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.workoutSessionHistory(
    familyId: String, memberId: String, start: String? = null, end: String? = null, cursor: String? = null,
    maxPages: Int = HISTORY_MAX_PAGES,
): CollectedHistory<WorkoutSessionOut> = collectHistoryWindow({ it.id }, cursor, maxPages) { c ->
    workoutSessions(familyId, memberId, start, end, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.intakeSubmissionHistory(
    familyId: String, memberId: String? = null, status: String? = null, cursor: String? = null,
): CollectedHistory<IntakeSubmissionSummaryOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    intakeSubmissions(familyId, status, memberId, HISTORY_PAGE_LIMIT, c).historyPage()
}

suspend fun ApiService.labPanelHistory(
    familyId: String, memberId: String? = null, cursor: String? = null,
): CollectedHistory<LabPanelOut> = collectHistoryWindow({ it.id }, cursor) { c ->
    labPanels(familyId, memberId, HISTORY_PAGE_LIMIT, c).historyPage()
}

/**
 * One analyte's trend. Each server page is ascending by date WITHIN the page and later pages are
 * OLDER, so the collected window is re-sorted oldest → newest (by date, then id) for the chart.
 */
suspend fun ApiService.analyteTrendHistory(
    familyId: String, memberId: String, analyte: String, cursor: String? = null,
): CollectedHistory<LabTrendPoint> = collectHistoryWindow({ it.id }, cursor) { c ->
    analyteTrend(familyId, memberId, analyte, HISTORY_PAGE_LIMIT, c).historyPage()
}.let { it.copy(items = sortTrendPoints(it.items)) }

/** Oldest → newest, ties by id, so a merged continuation keeps the chart's order. */
fun sortTrendPoints(points: List<LabTrendPoint>): List<LabTrendPoint> =
    points.sortedWith(compareBy<LabTrendPoint>({ it.collected_on }, { it.id }))
