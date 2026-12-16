package com.dossiermd.data

import com.dossiermd.ui.HistoryContinuationState
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/**
 * History pages. TWIN: web `historyPage.test.ts` ↔ iOS `HistoryPaginationTests.swift`.
 *
 * The collector walks newest-first pages of 500 from `X-Next-Cursor` and is honest about where it
 * stopped: complete only when the server sent no cursor; incomplete (keeping the unconsumed cursor)
 * at 20 pages / 10,000 rows / 8 MiB; a failed later page returns the prefix as incomplete; a
 * repeated cursor stops it; cancellation propagates; rows are deduplicated by id.
 */
class HistoryPaginationTest {
    private data class Row(val id: String)

    private fun rows(prefix: String, n: Int) = (1..n).map { Row("$prefix$it") }

    /** A server of [pages] pages; page i names cursor "c${i+1}" unless it is the last. */
    private fun server(pages: List<List<Row>>, bytesPerPage: Int = 0, seen: MutableList<String?> = mutableListOf()):
        suspend (String?) -> HistoryPage<Row> = { cursor ->
        seen += cursor
        val i = cursor?.removePrefix("c")?.toInt() ?: 0
        HistoryPage(pages[i], if (i + 1 < pages.size) "c${i + 1}" else null, bytesPerPage)
    }

    @Test fun walksEveryPageToTheEndAndIsComplete() = runBlocking {
        val seen = mutableListOf<String?>()
        val window = collectHistoryWindow<Row>({ it.id }, fetchPage = server(listOf(rows("a", 500), rows("b", 500), rows("c", 3)), seen = seen))
        assertTrue(window.complete)
        assertNull(window.nextCursor)
        assertEquals(1003, window.items.size)
        assertEquals(listOf(null, "c1", "c2"), seen)
    }

    @Test fun stopsAtTwentyPagesKeepingTheUnconsumedCursor() = runBlocking {
        val seen = mutableListOf<String?>()
        val window = collectHistoryWindow<Row>({ it.id }, fetchPage = server((0 until 25).map { rows("p$it-", 10) }, seen = seen))
        assertFalse(window.complete)
        assertEquals("c20", window.nextCursor)
        assertEquals(20, seen.size)
        assertEquals(200, window.items.size)
    }

    @Test fun stopsAtTenThousandRows() = runBlocking {
        val window = collectHistoryWindow<Row>({ it.id }, fetchPage = server((0 until 21).map { rows("p$it-", 500) }))
        assertFalse(window.complete)
        assertEquals(HISTORY_MAX_ROWS, window.items.size)
        assertEquals("c20", window.nextCursor)
    }

    @Test fun stopsAtEightMebibytes() = runBlocking {
        val seen = mutableListOf<String?>()
        val window = collectHistoryWindow<Row>({ it.id }, fetchPage = server((0 until 5).map { rows("p$it-", 1) }, bytesPerPage = 4_194_304, seen = seen))
        assertFalse(window.complete)
        assertEquals(2, seen.size)
        assertEquals("c2", window.nextCursor)
    }

    // Shared vectors: web historyPage.test.ts ↔ iOS HistoryPaginationTests.swift.
    @Test fun anOversizedFirstPageIsConsumedSoLoadMoreAlwaysProgresses() = runBlocking {
        val seen = mutableListOf<String?>()
        val window = collectHistoryWindow<Row>({ it.id }, fetchPage = server((0 until 3).map { rows("p$it-", 1) }, bytesPerPage = HISTORY_MAX_BYTES + 1, seen = seen))
        assertFalse(window.complete)
        assertEquals(listOf<String?>(null), seen)
        assertEquals(listOf("p0-1"), window.items.map { it.id })
        assertEquals("c1", window.nextCursor)
    }

    @Test fun anOversizedLastPageIsStillTheEnd() = runBlocking {
        val window = collectHistoryWindow<Row>({ it.id }, fetchPage = server(listOf(rows("a", 1)), bytesPerPage = HISTORY_MAX_BYTES + 1))
        assertTrue(window.complete)
        assertNull(window.nextCursor)
    }

    @Test fun aShortPageThatCarriesACursorContinues() = runBlocking {
        val seen = mutableListOf<String?>()
        val window = collectHistoryWindow<Row>({ it.id }, fetchPage = server(listOf(rows("a", 1), rows("b", 1)), seen = seen))
        assertEquals(listOf(null, "c1"), seen)
        assertEquals(listOf("a1", "b1"), window.items.map { it.id })
        assertTrue(window.complete)
    }

    @Test fun aRefusedLaterPageKeepsThePrefixAndLeavesItsCursorUnconsumed() = runBlocking {
        val seen = mutableListOf<String?>()
        val window = collectHistoryWindow<Row>({ it.id }) { cursor ->
            seen += cursor
            when (cursor) {
                null -> HistoryPage(listOf(Row("a")), "c1")
                "c1" -> HistoryPage(listOf(Row("b")), "c2")
                else -> Response.error<List<Row>>(422, """{"detail":{"code":"history_page_too_large","message":"Choose fewer items per page."}}"""
                    .toResponseBody("application/json".toMediaType())).historyPage()
            }
        }
        assertEquals(listOf(null, "c1", "c2"), seen)
        assertEquals(listOf("a", "b"), window.items.map { it.id })
        assertFalse(window.complete)
        assertEquals("c2", window.nextCursor)
    }

    @Test fun aFailedLaterPageReturnsThePrefixAsIncomplete() = runBlocking {
        val window = collectHistoryWindow<Row>({ it.id }) { cursor ->
            if (cursor == null) HistoryPage(rows("a", 2), "c1") else throw IOException("dropped")
        }
        assertFalse(window.complete)
        assertEquals(listOf("a1", "a2"), window.items.map { it.id })
        assertEquals("c1", window.nextCursor)
    }

    @Test fun aFailedFirstPageIsTheReadFailure() {
        val failure = runCatching {
            runBlocking { collectHistoryWindow<Row>({ it.id }) { throw IOException("offline") } }
        }.exceptionOrNull()
        assertTrue(failure is IOException)
    }

    @Test fun aRepeatedCursorStopsAsIncompleteWithNoCursor() = runBlocking {
        val window = collectHistoryWindow<Row>({ it.id }) { cursor ->
            HistoryPage(listOf(Row(cursor ?: "first")), "loop")
        }
        assertFalse(window.complete)
        assertNull(window.nextCursor)
        assertEquals(listOf("first", "loop"), window.items.map { it.id })
    }

    @Test fun cancellationPropagates() {
        try {
            runBlocking {
                collectHistoryWindow<Row>({ it.id }) { cursor ->
                    if (cursor == null) HistoryPage(rows("a", 1), "c1") else throw CancellationException("left")
                }
            }
            fail("cancellation must not be settled as a prefix")
        } catch (_: CancellationException) {
        }
    }

    @Test fun rowsAreDeduplicatedById() = runBlocking {
        val window = collectHistoryWindow<Row>({ it.id }, fetchPage = server(listOf(listOf(Row("x"), Row("y")), listOf(Row("y"), Row("z")))))
        assertEquals(listOf("x", "y", "z"), window.items.map { it.id })
        val merged = window.merging(CollectedHistory(listOf(Row("z"), Row("w")), complete = true, nextCursor = null)) { it.id }
        assertEquals(listOf("x", "y", "z", "w"), merged.items.map { it.id })
        assertTrue(merged.complete)
    }

    @Test fun completeOrThrowRefusesAPrefix() {
        assertEquals(listOf(Row("a")), CollectedHistory(listOf(Row("a")), true, null).completeOrThrow())
        assertTrue(runCatching { CollectedHistory(listOf(Row("a")), false, "c1").completeOrThrow() }.exceptionOrNull() is IncompleteHistoryException)
    }

    @Test fun aRetrofitPageReadsTheCursorHeaderAndAnErrorThrows() {
        val ok = Response.success(listOf(Row("a")), okhttp3.Headers.headersOf(NEXT_CURSOR_HEADER, "older"))
        val page = ok.historyPage()
        assertEquals("older", page.nextCursor)
        assertEquals(listOf(Row("a")), page.items)
        assertTrue(page.bytes > 0)
        assertNull(Response.success(listOf(Row("b"))).historyPage().nextCursor)
        val refused = Response.error<List<Row>>(422, """{"detail":{"code":"invalid_history_cursor"}}""".toResponseBody("application/json".toMediaType()))
        val thrown = runCatching { refused.historyPage() }.exceptionOrNull()
        assertTrue(thrown is HttpException)
        assertEquals(422, (thrown as HttpException).code())
    }

    @Test fun trendPointsAreOrderedOldestFirstAcrossPages() {
        val newer = LabTrendPoint(panel_id = "p2", collected_on = "2026-10-02", id = "r2")
        val older = LabTrendPoint(panel_id = "p1", collected_on = "2026-01-02", id = "r1")
        assertEquals(listOf("r1", "r2"), sortTrendPoints(listOf(newer, older)).map { it.id })
    }

    // --- "Load more" ---------------------------------------------------------------------------

    @Test fun loadMoreAppendsTheNextWindowDeduplicated() = runBlocking {
        val asked = mutableListOf<String>()
        val state = HistoryContinuationState(CollectedHistory(listOf(Row("a"), Row("b")), false, "c1"), { it.id }) { cursor ->
            asked += cursor
            CollectedHistory(listOf(Row("b"), Row("c")), complete = true, nextCursor = null)
        }
        assertFalse(state.complete)
        state.loadMore()
        assertEquals(listOf("c1"), asked)
        assertEquals(listOf("a", "b", "c"), state.items?.map { it.id })
        assertTrue(state.complete)
        assertFalse(state.failed)
    }

    @Test fun aFailedLoadMoreKeepsWhatWasShownAndSaysSo() = runBlocking {
        val state = HistoryContinuationState(CollectedHistory(listOf(Row("a")), false, "c1"), { it.id }) {
            throw IOException("dropped")
        }
        state.loadMore()
        assertTrue(state.failed)
        assertFalse(state.busy)
        assertFalse(state.complete)
        assertEquals(listOf("a"), state.items?.map { it.id })
        assertEquals("c1", state.window?.nextCursor)
    }

    @Test fun theCopyIsExact() {
        assertEquals("Load more", com.dossiermd.ui.HISTORY_LOAD_MORE)
        assertEquals("Loading…", com.dossiermd.ui.HISTORY_LOADING)
        assertEquals("Could not load more history. Try again.", com.dossiermd.ui.HISTORY_LOAD_FAILED)
        assertEquals("Load the rest of this history to calculate totals.", com.dossiermd.ui.HISTORY_TOTALS_INCOMPLETE)
        assertEquals(500, HISTORY_PAGE_LIMIT)
        assertEquals(20, HISTORY_MAX_PAGES)
        assertEquals(10_000, HISTORY_MAX_ROWS)
        assertEquals(8_388_608, HISTORY_MAX_BYTES)
    }
}
