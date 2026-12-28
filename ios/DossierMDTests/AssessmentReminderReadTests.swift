import Foundation
import XCTest
@testable import DossierMD

final class AssessmentReminderReadTests: XCTestCase {
    private let catalog = QuestionnaireCatalogOut(questionnaires: [], crisis_resources:
        CrisisResourcesOut(country: nil, fallback_url: "https://example.test/help", emergency_hint: "Synthetic guidance."))

    func testEveryCatalogueAndEventsStatePairBlocksUnknownSeries() {
        let catalogues: [LoadState<QuestionnaireCatalogOut>] = [.loading, .failed("Synthetic failure"), .loaded(catalog)]
        let events: [LoadState<[EventOut]>] = [.loading, .failed("Synthetic failure"), .loaded([])]
        for catalogue in catalogues {
            for events in events {
                let read = assessmentReminderRead(catalogue, events)
                if catalogue.error != nil {
                    XCTAssertEqual(read.error, "We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.")
                    XCTAssertNil(read.value)
                } else if events.error != nil {
                    XCTAssertEqual(read.error, "We can't tell you about this person's events yet — this didn't load. Nothing has been lost.")
                    XCTAssertNil(read.value)
                } else if catalogue.isLoading || events.isLoading {
                    XCTAssertTrue(read.isLoading)
                    XCTAssertNil(read.value)
                } else {
                    XCTAssertNotNil(read.value)
                }
            }
        }
    }

    func testRetryRecoversExistingSeriesAndRefreshFailureBlocksAgain() throws {
        let event = try JSONDecoder().decode(EventOut.self, from: Data(#"{"id":"event_fixture","member_id":"member_fixture","event_type":"assessment","scheduled_for":"2026-10-13","status":"scheduled","title":"Synthetic reminder","questionnaire_key":"fixture"}"#.utf8))
        XCTAssertNil(assessmentReminderRead(.loaded(catalog), .failed("Synthetic failure")).value)
        let recovered = try XCTUnwrap(assessmentReminderRead(.loaded(catalog), .loaded([event])).value)
        XCTAssertEqual(recovered.1.first?.questionnaire_key, "fixture")
        XCTAssertNil(assessmentReminderRead(.failed("Synthetic refresh failure"), .loaded([event])).value)
    }

    @MainActor
    func testHeldRecoveryReadsBlockWritesWithoutReplacingRetainedValues() async throws {
        let existing = try JSONDecoder().decode(EventOut.self, from: Data(#"{"id":"event_fixture","member_id":"member_fixture","event_type":"assessment","scheduled_for":"2026-10-13","status":"scheduled","title":"Synthetic reminder","questionnaire_key":"fixture"}"#.utf8))
        var events: LoadState<[EventOut]> = .loaded([])
        var eventsInFlight = false
        var catalogInFlight = false
        var creates = 0
        let started = expectation(description: "Recovery events read started")
        var release: CheckedContinuation<[EventOut], Never>?
        let read = Task { @MainActor in
            await LoadState<[EventOut]>.tracked({
                await withCheckedContinuation { continuation in
                    release = continuation
                    started.fulfill()
                }
            }, into: { events = $0 }, inFlight: { eventsInFlight = $0 })
        }
        defer { read.cancel(); release?.resume(returning: []); release = nil }
        await fulfillment(of: [started], timeout: 30)
        XCTAssertEqual(events.value?.count, 0, "Recovery retains the last display value")
        XCTAssertTrue(eventsInFlight)
        let waiting = assessmentReminderRead(.loaded(catalog), events, inFlight: catalogInFlight || eventsInFlight)
        XCTAssertTrue(waiting.isLoading)
        if waiting.value != nil { creates += 1 }
        XCTAssertEqual(creates, 0, "A retained empty events list must not offer a create")
        release?.resume(returning: [existing])
        release = nil
        await read.value
        XCTAssertFalse(eventsInFlight)
        let recovered = try XCTUnwrap(assessmentReminderRead(.loaded(catalog), events,
            inFlight: catalogInFlight || eventsInFlight).value)
        XCTAssertEqual(recovered.1.first?.questionnaire_key, "fixture")
        XCTAssertEqual(creates, 0)
        // Hold the catalogue's independent recovery read over its retained success too.
        var retainedCatalog: LoadState<QuestionnaireCatalogOut> = .loaded(catalog)
        let catalogStarted = expectation(description: "Recovery catalogue read started")
        var releaseCatalog: CheckedContinuation<QuestionnaireCatalogOut, Never>?
        let catalogRead = Task { @MainActor in
            await LoadState<QuestionnaireCatalogOut>.tracked({
                await withCheckedContinuation { continuation in
                    releaseCatalog = continuation
                    catalogStarted.fulfill()
                }
            }, into: { retainedCatalog = $0 }, inFlight: { catalogInFlight = $0 })
        }
        defer { catalogRead.cancel(); releaseCatalog?.resume(returning: catalog); releaseCatalog = nil }
        await fulfillment(of: [catalogStarted], timeout: 30)
        XCTAssertEqual(retainedCatalog.value, catalog)
        XCTAssertTrue(catalogInFlight)
        XCTAssertTrue(assessmentReminderRead(retainedCatalog, events,
            inFlight: catalogInFlight || eventsInFlight).isLoading)
        releaseCatalog?.resume(returning: catalog)
        releaseCatalog = nil
        await catalogRead.value
        XCTAssertFalse(catalogInFlight)
        XCTAssertNotNil(assessmentReminderRead(retainedCatalog, events,
            inFlight: catalogInFlight || eventsInFlight).value)
    }

    func testReminderSheetUsesCurrentReadsAndSharedRetry() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/AssessmentsScreen.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("catalogState: catalogState.state,"))
        XCTAssertTrue(source.contains("eventsState: eventsState,"))
        XCTAssertTrue(source.contains("inFlight: $catalogInFlight"))
        XCTAssertTrue(source.contains("inFlight: $eventsInFlight"))
        XCTAssertTrue(source.contains("inFlight: catalogInFlight || eventsInFlight,"))
        XCTAssertTrue(source.contains("switch assessmentReminderRead(catalogState, eventsState, inFlight: inFlight)"))
        XCTAssertTrue(source.contains("PollReadError(message: message, checking: false, retryLabel: \"Try again\", onRetry: onRetry)"))
    }
}
