import XCTest
@testable import DossierMD

/// History pages. TWIN: Android `HistoryPaginationTest.kt` ↔ web `historyPage.test.ts`.
///
/// The collector walks newest-first pages of 500 from `X-Next-Cursor` and is honest about where it
/// stopped: complete only when the server sent no cursor; incomplete (keeping the unconsumed cursor)
/// at 20 pages / 10,000 rows / 8 MiB; a failed later page returns the prefix as incomplete; a
/// repeated cursor stops it; cancellation propagates; rows are deduplicated by id.
final class HistoryPaginationTests: XCTestCase {
    private struct Row: Equatable { let id: String }

    private func rows(_ prefix: String, _ n: Int) -> [Row] { (1...n).map { Row(id: "\(prefix)\($0)") } }

    private final class Seen: @unchecked Sendable {
        var cursors: [String?] = []
    }

    /// A server of `pages`; page i names cursor "c\(i+1)" unless it is the last.
    private func server(_ pages: [[Row]], bytes: Int = 0, seen: Seen = Seen()) -> (String?) async throws -> HistoryPage<Row> {
        { cursor in
            seen.cursors.append(cursor)
            let i = cursor.map { Int($0.dropFirst())! } ?? 0
            return HistoryPage(items: pages[i], nextCursor: i + 1 < pages.count ? "c\(i + 1)" : nil, bytes: bytes)
        }
    }

    func testWalksEveryPageToTheEndAndIsComplete() async throws {
        let seen = Seen()
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }, fetchPage: server([rows("a", 500), rows("b", 500), rows("c", 3)], seen: seen))
        XCTAssertTrue(window.complete)
        XCTAssertNil(window.nextCursor)
        XCTAssertEqual(window.items.count, 1003)
        XCTAssertEqual(seen.cursors, [nil, "c1", "c2"])
    }

    func testStopsAtTwentyPagesKeepingTheUnconsumedCursor() async throws {
        let seen = Seen()
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }, fetchPage: server((0..<25).map { rows("p\($0)-", 10) }, seen: seen))
        XCTAssertFalse(window.complete)
        XCTAssertEqual(window.nextCursor, "c20")
        XCTAssertEqual(seen.cursors.count, 20)
        XCTAssertEqual(window.items.count, 200)
    }

    func testStopsAtTenThousandRows() async throws {
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }, fetchPage: server((0..<21).map { rows("p\($0)-", 500) }))
        XCTAssertFalse(window.complete)
        XCTAssertEqual(window.items.count, historyMaxRows)
        XCTAssertEqual(window.nextCursor, "c20")
    }

    func testStopsAtEightMebibytes() async throws {
        let seen = Seen()
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }, fetchPage: server((0..<5).map { rows("p\($0)-", 1) }, bytes: 4_194_304, seen: seen))
        XCTAssertFalse(window.complete)
        XCTAssertEqual(seen.cursors.count, 2)
        XCTAssertEqual(window.nextCursor, "c2")
    }

    // Shared vectors: web historyPage.test.ts ↔ Android HistoryPaginationTest.kt.
    func testAnOversizedFirstPageIsConsumedSoLoadMoreAlwaysProgresses() async throws {
        let seen = Seen()
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }, fetchPage: server((0..<3).map { rows("p\($0)-", 1) }, bytes: historyMaxBytes + 1, seen: seen))
        XCTAssertFalse(window.complete)
        XCTAssertEqual(seen.cursors, [nil])
        XCTAssertEqual(window.items.map(\.id), ["p0-1"])
        XCTAssertEqual(window.nextCursor, "c1")
    }

    func testAnOversizedLastPageIsStillTheEnd() async throws {
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }, fetchPage: server([rows("a", 1)], bytes: historyMaxBytes + 1))
        XCTAssertTrue(window.complete)
        XCTAssertNil(window.nextCursor)
    }

    func testAShortPageThatCarriesACursorContinues() async throws {
        let seen = Seen()
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }, fetchPage: server([rows("a", 1), rows("b", 1)], seen: seen))
        XCTAssertEqual(seen.cursors, [nil, "c1"])
        XCTAssertEqual(window.items.map(\.id), ["a1", "b1"])
        XCTAssertTrue(window.complete)
    }

    func testARefusedLaterPageKeepsThePrefixAndLeavesItsCursorUnconsumed() async throws {
        let seen = Seen()
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }) { cursor in
            seen.cursors.append(cursor)
            switch cursor {
            case nil: return HistoryPage(items: [Row(id: "a")], nextCursor: "c1")
            case "c1": return HistoryPage(items: [Row(id: "b")], nextCursor: "c2")
            default:
                throw ApiError.http(status: 422, body: #"{"detail":{"code":"history_page_too_large","message":"Choose fewer items per page."}}"#,
                                    contentType: "application/json")
            }
        }
        XCTAssertEqual(seen.cursors, [nil, "c1", "c2"])
        XCTAssertEqual(window.items.map(\.id), ["a", "b"])
        XCTAssertFalse(window.complete)
        XCTAssertEqual(window.nextCursor, "c2")
    }

    func testAFailedLaterPageReturnsThePrefixAsIncomplete() async throws {
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }) { cursor in
            if cursor == nil { return HistoryPage(items: self.rows("a", 2), nextCursor: "c1") }
            throw URLError(.networkConnectionLost)
        }
        XCTAssertFalse(window.complete)
        XCTAssertEqual(window.items.map(\.id), ["a1", "a2"])
        XCTAssertEqual(window.nextCursor, "c1")
    }

    func testAFailedFirstPageIsTheReadFailure() async {
        do {
            _ = try await collectHistoryWindow(idOf: { (r: Row) in r.id }) { _ in throw URLError(.notConnectedToInternet) }
            XCTFail("a first-page failure must not settle as an empty history")
        } catch {
            XCTAssertTrue(error is URLError)
        }
    }

    func testARepeatedCursorStopsAsIncompleteWithNoCursor() async throws {
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }) { cursor in
            HistoryPage(items: [Row(id: cursor ?? "first")], nextCursor: "loop")
        }
        XCTAssertFalse(window.complete)
        XCTAssertNil(window.nextCursor)
        XCTAssertEqual(window.items.map(\.id), ["first", "loop"])
    }

    func testCancellationPropagates() async {
        do {
            _ = try await collectHistoryWindow(idOf: { (r: Row) in r.id }) { cursor in
                if cursor == nil { return HistoryPage(items: self.rows("a", 1), nextCursor: "c1") }
                throw CancellationError()
            }
            XCTFail("cancellation must not be settled as a prefix")
        } catch {
            XCTAssertTrue(error is CancellationError)
        }
    }

    func testRowsAreDeduplicatedById() async throws {
        let window = try await collectHistoryWindow(idOf: { (r: Row) in r.id }, fetchPage: server([[Row(id: "x"), Row(id: "y")], [Row(id: "y"), Row(id: "z")]]))
        XCTAssertEqual(window.items.map(\.id), ["x", "y", "z"])
        let merged = window.merging(CollectedHistory(items: [Row(id: "z"), Row(id: "w")], complete: true, nextCursor: nil)) { $0.id }
        XCTAssertEqual(merged.items.map(\.id), ["x", "y", "z", "w"])
        XCTAssertTrue(merged.complete)
    }

    func testCompleteOrThrowRefusesAPrefix() {
        XCTAssertEqual(try CollectedHistory(items: [Row(id: "a")], complete: true, nextCursor: nil).completeOrThrow(), [Row(id: "a")])
        XCTAssertThrowsError(try CollectedHistory(items: [Row(id: "a")], complete: false, nextCursor: "c1").completeOrThrow()) {
            XCTAssertTrue($0 is IncompleteHistoryError)
        }
    }

    func testTheContinuationStateFollowsTheWindow() {
        XCTAssertTrue(HistoryContinuationState().complete, "a read that has not landed shows no control")
        let state = HistoryContinuationState(CollectedHistory(items: [Row(id: "a")], complete: false, nextCursor: "c1"))
        XCTAssertFalse(state.complete)
        XCTAssertEqual(state.nextCursor, "c1")
    }

    func testTrendPointsAreOrderedOldestFirstAcrossPages() {
        let newer = LabTrendPoint(panel_id: "p2", collected_on: "2026-10-02", value: nil, unit: nil, ref_low: nil, ref_high: nil, id: "r2")
        let older = LabTrendPoint(panel_id: "p1", collected_on: "2026-01-02", value: nil, unit: nil, ref_low: nil, ref_high: nil, id: "r1")
        XCTAssertEqual(sortTrendPoints([newer, older]).map(\.id), ["r1", "r2"])
    }

    func testTheCopyAndBudgetsAreExact() {
        XCTAssertEqual(HISTORY_LOAD_MORE, "Load more")
        XCTAssertEqual(HISTORY_LOADING, "Loading…")
        XCTAssertEqual(HISTORY_LOAD_FAILED, "Could not load more history. Try again.")
        XCTAssertEqual(HISTORY_TOTALS_INCOMPLETE, "Load the rest of this history to calculate totals.")
        XCTAssertEqual(historyPageLimit, 500)
        XCTAssertEqual(historyMaxPages, 20)
        XCTAssertEqual(historyMaxRows, 10_000)
        XCTAssertEqual(historyMaxBytes, 8_388_608)
        XCTAssertEqual(nextCursorHeader, "X-Next-Cursor")
    }
}
