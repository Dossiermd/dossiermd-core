import XCTest
@testable import DossierMD

/// iOS half: the three catalogue typeaheads — food
/// (`Screens/NutritionDialogs.swift`), supplement / medication (`Screens/SupplementDialogs.swift`)
/// and exercise (`Screens/WorkoutEditor.swift`), all on `UI/CatalogueSearch.swift`.
///
/// Each read the catalogue once per keystroke as `(try? await …) ?? []`, so a catalogue that could
/// not be reached (a proxy's 503 while the server restarts, a dead link) was indistinguishable from
/// one with nothing to offer — and the screens ACTED on that false "nothing": the supplement picker
/// offered, and its Return key performed, "add it as custom", filing a coded UNII catalogue item as
/// uncoded free text (no UNII code, no default dose, no ingredient class for `classifySupplement`).
/// A cancelled keystroke's request settled too, as `URLError(.cancelled)` → `[]`, flashing the same
/// false "nothing" under the text still being typed.
///
/// Twin: Android `ui/CatalogueTypeaheadTest.kt`.
final class CatalogueTypeaheadTests: XCTestCase {

    private struct Item: Equatable {
        let name: String
    }

    private final class Asked: @unchecked Sendable {
        private let lock = NSLock()
        private var queries: [String] = []
        var all: [String] {
            lock.lock()
            defer { lock.unlock() }
            return queries
        }
        func record(_ query: String) {
            lock.lock()
            queries.append(query)
            lock.unlock()
        }
    }

    /// Waits `seconds` and IGNORES cancellation, as a body read on a trickling link does.
    private static func hang(_ seconds: TimeInterval) async {
        await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
            DispatchQueue.global().asyncAfter(deadline: .now() + seconds) { done.resume() }
        }
    }

    private let proxy503 = ApiError.http(
        status: 503, body: "<h1>Service Unavailable</h1>", contentType: "text/html"
    , requestId: nil, retryAfterSeconds: nil)

    // --- what the picker may offer ------------------------------------------------------------

    func testAFailedCatalogueReadDoesNotOfferAddAsCustom() {
        var search = CatalogueSearch<Item>()
        let asked = search.begin("metformin")
        XCTAssertEqual(asked, "metformin")
        search.settle("metformin", .failed(proxy503))

        XCTAssertFalse(
            search.answeredNothingFor("metformin"),
            "a catalogue that could not be reached has not said \"nothing\" — offering custom files a coded item as free text"
        )
        XCTAssertFalse(search.answered("metformin"), "a failed read is not an answer, so the exercise picker offers no custom either")
        XCTAssertTrue(search.failed, "the failure is its own state (\"Couldn't reach the catalogue\"), never \"No matches\"")
        XCTAssertFalse(search.loading)
        XCTAssertTrue(search.items.isEmpty)
    }

    func testAnInFlightReadDoesNotOfferAddAsCustom() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("metformin")

        XCTAssertTrue(search.loading, "the picker says it is still searching")
        XCTAssertFalse(
            search.answeredNothingFor("metformin"),
            "a catalogue that has not answered YET has not said \"nothing\" either — Return must not switch to custom"
        )
        XCTAssertFalse(search.answered("metformin"))
        XCTAssertFalse(search.failed)

        // Text that WAS answered, typed again (a backspace), is being asked afresh: the earlier
        // "nothing" does not stand in for the answer still on its way.
        search.settle("metformin", .loaded([]))
        _ = search.begin("metformi")
        _ = search.begin("metformin")
        XCTAssertFalse(search.answeredNothingFor("metformin"))
    }

    func testACompletedEmptyReadOffersAddAsCustom() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("Grandma's tonic")
        search.settle("Grandma's tonic", .loaded([]))

        XCTAssertTrue(search.answeredNothingFor("Grandma's tonic"), "an ANSWERED empty search is the one time custom is honest")
        XCTAssertTrue(search.answered("Grandma's tonic"))
        XCTAssertFalse(search.loading)
        XCTAssertFalse(search.failed)
        // The field's surrounding whitespace is not part of the question asked.
        XCTAssertTrue(search.answeredNothingFor("  Grandma's tonic "))
    }

    func testAnAnswerWithMatchesIsAnsweredButNotNothing() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("bench")
        search.settle("bench", .loaded([Item(name: "Bench press")]))

        XCTAssertEqual(search.items, [Item(name: "Bench press")])
        XCTAssertTrue(search.answered("bench"), "the exercise picker offers custom beside real matches")
        XCTAssertFalse(search.answeredNothingFor("bench"), "the supplement and food pickers do not")
    }

    func testAnAnswerForEarlierTextDoesNotSpeakForTheTextNowTyped() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("metf")
        search.settle("metf", .loaded([]))

        XCTAssertFalse(search.answeredNothingFor("metfo"), "\"metf\" had nothing; nobody has asked about \"metfo\"")
        XCTAssertFalse(search.answered("metfo"))
    }

    func testAQueryBelowTheFloorAsksNothingAndOffersNothing() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("vit")
        search.settle("vit", .loaded([Item(name: "Vitamin C")]))

        XCTAssertNil(search.begin("v"), "one character is below the floor: the catalogue is not asked")
        XCTAssertNil(search.begin("   "), "nor is blank text")
        XCTAssertTrue(search.items.isEmpty, "the previous query's matches do not stay under text they don't match")
        XCTAssertFalse(search.loading)
        XCTAssertFalse(search.failed)
        XCTAssertFalse(search.answeredNothingFor("v"))
        XCTAssertEqual(CATALOGUE_MIN_QUERY, 2)
    }

    // --- a run replaced by a newer keystroke --------------------------------------------------

    func testASupersededRunWritesNothing() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("met")
        _ = search.begin("metf")
        // The "met" run was cancelled by the keystroke; however its request ended, it belongs to nobody.
        search.settle("met", .cancelled)

        XCTAssertTrue(search.loading, "the newer query is still being asked")
        XCTAssertFalse(search.answeredNothingFor("met"))
        XCTAssertFalse(search.answeredNothingFor("metf"))

        search.settle("metf", .loaded([Item(name: "Metformin")]))
        XCTAssertEqual(search.items, [Item(name: "Metformin")])
        XCTAssertTrue(search.answered("metf"))
    }

    func testAFailureDropsTheLastQuerysMatches() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("vit")
        search.settle("vit", .loaded([Item(name: "Vitamin C")]))
        _ = search.begin("vita")
        search.settle("vita", .failed(URLError(.notConnectedToInternet)))

        XCTAssertTrue(search.items.isEmpty, "matches for \"vit\" are not the answer for \"vita\"")
        XCTAssertTrue(search.failed)
    }

    // --- Retry -----------------------------------------------------------------------------

    func testRetryAsksAgainAndClearsTheFailureWhileItDoes() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("metformin")
        search.settle("metformin", .failed(proxy503))
        let before = search.attempt

        search.retry()
        XCTAssertEqual(search.attempt, before + 1, "Retry is a new run for the same text (the run's id changes)")
        XCTAssertEqual(search.begin("metformin"), "metformin")
        XCTAssertFalse(search.failed, "while the retry is on its way the picker says \"Searching…\", not the old failure")
        XCTAssertTrue(search.loading)
        XCTAssertFalse(
            search.answeredNothingFor("metformin"),
            "a retry still on its way has not said \"nothing\" — the failure it replaces never did either"
        )

        search.settle("metformin", .loaded([Item(name: "Metformin")]))
        XCTAssertEqual(search.items, [Item(name: "Metformin")])
        XCTAssertFalse(search.failed)
    }

    // --- the run: one request per pause in typing, bounded ----------------------------------

    func testTypingAWordAsksTheCatalogueOnceNotOncePerKeystroke() async {
        let asked = Asked()
        let read: @Sendable (String) async throws -> [Item] = { q in
            asked.record(q)
            return []
        }
        // What SwiftUI's `.task(id:)` does as the text changes: cancel the last run, start the next.
        // Typing at ~60 ms a key, each keystroke lands inside the previous one's pause.
        var run: Task<ReadOutcome<[Item]>, Never>?
        for text in ["me", "met", "metf", "metfo", "metfor"] {
            run?.cancel()
            run = Task { await catalogueRead(text, read) }
            try? await Task.sleep(nanoseconds: 60_000_000)
        }
        let last = await run?.value
        // Give any request an earlier keystroke already launched time to show up.
        try? await Task.sleep(nanoseconds: 300_000_000)

        XCTAssertEqual(asked.all, ["metfor"], "the catalogue is asked once, for the text the typing settled on")
        guard case .loaded(let items)? = last else { return XCTFail("the last run should answer, got \(String(describing: last))") }
        XCTAssertTrue(items.isEmpty)
    }

    func testARunCancelledDuringThePauseAsksNothing() async {
        let asked = Asked()
        let run = Task { () -> ReadOutcome<[Item]> in
            await catalogueRead("metformin") { q in
                asked.record(q)
                return []
            }
        }
        run.cancel()
        let outcome = await run.value

        guard case .cancelled = outcome else { return XCTFail("a superseded run is cancelled, not answered: got \(outcome)") }
        XCTAssertTrue(asked.all.isEmpty)
    }

    func testAStalledCatalogueReadFailsAtTheDeadlineRatherThanSearchingForever() async {
        let started = Date()
        let outcome = await catalogueRead("metformin", deadline: 0.3) { _ -> [Item] in
            await Self.hang(30)
            return []
        }

        XCTAssertLessThan(Date().timeIntervalSince(started), 15, "the read is bounded, not left \"Searching…\"")
        guard case .failed(let error) = outcome else { return XCTFail("expected a failure, got \(outcome)") }
        XCTAssertTrue(OfflinePolicy.isTransportFailure(error), "a read the picker gave up on reads as unreachable, got \(error)")
        var search = CatalogueSearch<Item>()
        _ = search.begin("metformin")
        search.settle("metformin", outcome)
        XCTAssertFalse(search.answeredNothingFor("metformin"))
    }

    func testTheRunIsBoundedByTheScreenReadDeadlineAndPausesLikeGlobalSearch() {
        XCTAssertEqual(CATALOGUE_DEBOUNCE_MS, 250, "global search's pause (Screens/SearchScreen.swift); Android CATALOGUE_DEBOUNCE_MS")
        XCTAssertEqual(OfflinePolicy.readDeadline, 20)
    }

    // --- X-Catalogue-Scope ----------------------------------------------------------------

    func testASuggestionsOnlyAnswerSaysHowToSearchTheFullCatalogue() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("me")
        search.settle("me", .loaded([]), scope: "suggestions")
        XCTAssertTrue(search.suggestionsOnlyFor("me"))
        // "add it as custom" is still allowed from an answered (suggestions) empty.
        XCTAssertTrue(search.answeredNothingFor("me"))
        XCTAssertEqual(CATALOGUE_SUGGESTIONS_NOTE, "Type 3 or more characters to search the full catalogue.")
        XCTAssertEqual(catalogueScopeHeader, "X-Catalogue-Scope")
    }

    func testAFullCatalogueAnswerShowsNoSuggestionsLine() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("metformin")
        search.settle("metformin", .loaded([]), scope: "full")
        XCTAssertFalse(search.suggestionsOnlyFor("metformin"))
    }

    func testBelowTheFloorAndAfterAFailureNothingIsClaimed() {
        var search = CatalogueSearch<Item>()
        _ = search.begin("ab")
        search.settle("ab", .loaded([]), scope: "suggestions")
        XCTAssertNil(search.begin("a"))
        XCTAssertFalse(search.suggestionsOnlyFor("a"))
        _ = search.begin("ab")
        search.settle("ab", .failed(proxy503))
        XCTAssertFalse(search.suggestionsOnlyFor("ab"))
    }
}
