import XCTest
@testable import DossierMD

// TWIN: Android ui/CycleDayConflictTest.kt ↔ web src/pages/CyclePage.test.tsx; the copy is
// pinned against the server's message by tests/test_cycle_day_conflict.py.
final class CycleDayConflictTests: XCTestCase {
    private let conflict = #"{"detail":{"code":"cycle_day_conflict","message":"x"}}"#

    private func http(_ status: Int, _ body: String, contentType: String = "application/json") -> ApiError {
        .http(status: status, body: body, contentType: contentType, requestId: nil, retryAfterSeconds: nil)
    }

    func testOnlyDossierMDsOwnCycleDayConflictIsOne() {
        XCTAssertTrue(isCycleDayConflict(http(409, conflict)))
        XCTAssertFalse(isCycleDayConflict(http(409, conflict, contentType: "text/html")))
        XCTAssertFalse(isCycleDayConflict(http(422, conflict)))
        XCTAssertFalse(isCycleDayConflict(http(409, #"{"detail":"idempotency key reused"}"#)))
        XCTAssertFalse(isCycleDayConflict(URLError(.notConnectedToInternet)))
    }

    func testADayWithAnUnreadablePrivateEntryIsNotAChangeElsewhere() {
        let locked = http(409, #"{"detail":{"code":"cycle_day_private","message":"x"}}"#)
        XCTAssertTrue(isCycleDayPrivate(locked))
        XCTAssertFalse(isCycleDayConflict(locked))
        XCTAssertFalse(isCycleDayPrivate(http(409, conflict)))
    }

    func testADamagedDayIsItsOwnRefusal() throws {
        let damaged = http(409, #"{"detail":{"code":"cycle_day_unreadable","message":"x"}}"#)
        XCTAssertTrue(isCycleDayUnreadable(damaged))
        XCTAssertFalse(isCycleDayConflict(damaged))
        XCTAssertFalse(isCycleDayPrivate(damaged))
        var day = try JSONDecoder().decode(CycleLogOut.self, from: Data(
            #"{"id":"c1","member_id":"m1","logged_on":"2026-09-07","symptoms":[],"exclude_from_processing":false,"updated_at":"r2","unreadable":"damaged"}"#.utf8))
        XCTAssertEqual(unreadableNote(day), "The entry saved for this day is damaged and can't be opened.")
        // It never passes for an empty save that has landed.
        let empty = UnsentCycleDay(key: "k1", body: CycleLogCreate(member_id: "m1", logged_on: "2026-09-07", expected_updated_at: "r1"))
        XCTAssertEqual(unsentDayChange(empty, [], day), UnsentDayChange(replaces: nil, revision: "r1"))
        day.unreadable = "a later server's word"
        XCTAssertEqual(unreadableNote(day), JournalUnreadableCopy.LOCKED)
    }

    func testTheCopyIsByteIdentical() {
        XCTAssertEqual(CYCLE_DAMAGED_DELETE, "What it says can't be shown. Deleting it removes it for good.")
        XCTAssertEqual(CYCLE_DAY_CONFLICT, "This day changed on another device. Review it before saving.")
        XCTAssertEqual(CYCLE_DAY_DELETE_CONFLICT, "This day changed on another device. Review it before deleting.")
        XCTAssertEqual(CYCLE_DAY_ENTRY_OPEN, "An unfinished cycle day is open above. Finish it first, or open another day.")
        XCTAssertEqual(CYCLE_DAY_SENDING, "Your last save of this day hasn't sent yet.")
        XCTAssertEqual(CYCLE_DAY_BEING_SENT, "Your last save of this day is being sent. Try again in a moment.")
        XCTAssertEqual(CYCLE_DAY_EDIT_UNSENT, "Edit unsent save")
        XCTAssertEqual(CYCLE_DAY_REPLACES, "This day is already saved. If you update it, this is replaced:")
    }

    /// TWIN: Android a_saved_day_lists_every_field_a_save_replaces.
    func testASavedDayListsEveryFieldASaveReplaces() throws {
        let previousUnit = TempUnitPrefs.unit
        TempUnitPrefs.unit = "c"
        defer { TempUnitPrefs.unit = previousUnit }
        let day = try JSONDecoder().decode(CycleLogOut.self, from: Data("""
            {"id":"c1","member_id":"m1","logged_on":"2026-09-07","flow":"heavy","symptoms":["cramps","bloating"],"mood":"tired",
             "notes":"Saved note","bbt":36.5,"lh_test":"negative","cervical_mucus":"eggwhite","sexual_activity":"none","updated_at":"r1"}
            """.utf8))
        XCTAssertEqual(savedDayLines(day), [
            "Flow: Heavy", "Symptoms: cramps, bloating", "Mood: tired", "Basal temp: 36.5°C",
            "Ovulation (LH) test: Negative", "Cervical mucus: Egg-white", "Sex: None", "Notes: Saved note",
        ])
        let bare = try JSONDecoder().decode(CycleLogOut.self,
            from: Data(#"{"id":"c1","member_id":"m1","logged_on":"2026-09-07","symptoms":[],"notes":" "}"#.utf8))
        XCTAssertEqual(savedDayLines(bare), ["No details"])
    }

    /// TWIN: Android a_change_to_an_unsent_save_names_the_revision_it_was_made_against.
    func testAChangeToAnUnsentSaveNamesTheRevisionItWasMadeAgainst() throws {
        func day(_ flow: String, _ notes: String?, _ revision: String) throws -> CycleLogOut {
            let text = notes.map { "\"\($0)\"" } ?? "null"
            return try JSONDecoder().decode(CycleLogOut.self, from: Data("""
                {"id":"c1","member_id":"m1","logged_on":"2026-09-07","flow":"\(flow)","symptoms":["bloating","cramps"],
                 "notes":\(text),"bbt":36.5,"exclude_from_processing":true,"updated_at":"\(revision)"}
                """.utf8))
        }
        var body = CycleLogCreate(member_id: "m1", logged_on: "2026-09-07")
        body.flow = "light"; body.symptoms = ["cramps", "bloating"]; body.notes = "tired "; body.bbt = 36.5
        body.expected_updated_at = "r1"
        let unsent = UnsentCycleDay(key: "k1", body: body)
        func entry(failure: Int? = nil, confirmed: String? = nil) -> OfflineQueue.PendingWrite {
            .init(idempotencyKey: "k1", kind: "cycle_log", familyId: "f1", pathSuffix: "cycle-logs", bodyJson: "{}",
                  capturedAtEpochMs: 1, failureStatus: failure, confirmedId: confirmed)
        }
        let before = try day("heavy", nil, "r1"), landed = try day("light", "tired", "r2")
        let inPlace = UnsentDayChange(replaces: "k1", revision: "r1"), asBefore = UnsentDayChange(replaces: nil, revision: "r1")
        // Waiting: it takes its place, and a day saved elsewhere since is refused for review.
        XCTAssertEqual(unsentDayChange(unsent, [entry()], before), inPlace)
        XCTAssertEqual(unsentDayChange(unsent, [entry()], try day("light", "other", "r2")), inPlace)
        XCTAssertEqual(unsentDayChange(unsent, [entry()], nil), inPlace)
        // It arrived and only its answer was lost: the change replaces the day it created.
        XCTAssertEqual(unsentDayChange(unsent, [entry()], landed), UnsentDayChange(replaces: "k1", revision: "r2"))
        // Refused: saved for review against the revision it named.
        XCTAssertEqual(unsentDayChange(unsent, [entry(failure: 409)], before), asBefore)
        // Sent, and the day not read since.
        XCTAssertNil(unsentDayChange(unsent, [entry(confirmed: "c1")], before))
        var first = body; first.expected_updated_at = nil
        XCTAssertNil(unsentDayChange(UnsentCycleDay(key: "k1", body: first), [entry(confirmed: "c1")], nil, read: false))
        XCTAssertEqual(unsentDayChange(UnsentCycleDay(key: "k1", body: first), [entry(confirmed: "c1")], nil), UnsentDayChange(replaces: nil, revision: nil))
        // Sent, and read back as sent.
        XCTAssertEqual(unsentDayChange(unsent, [], landed), UnsentDayChange(replaces: nil, revision: "r2", landed: true))
        // Changed elsewhere: never the newer revision, so DossierMD refuses it for review.
        XCTAssertEqual(unsentDayChange(unsent, [], try day("light", "other", "r2")), asBefore)
        // Not read, or answered from an offline copy without that day: nothing is known yet.
        XCTAssertNil(unsentDayChange(unsent, [entry(confirmed: "c1")], nil, read: false))
        // Sent, then the day was cleared elsewhere: never waits for a read that can't come.
        XCTAssertEqual(unsentDayChange(unsent, [entry(confirmed: "c1")], nil), asBefore)
        // Discarded: it was never saved, so the change is made against the same day.
        XCTAssertEqual(unsentDayChange(unsent, [], before), asBefore)
        // A privacy the person chose is part of the day.
        var open = body; open.exclude_from_processing = false
        XCTAssertEqual(unsentDayChange(UnsentCycleDay(key: "k1", body: open), [], landed), asBefore)
    }
}
