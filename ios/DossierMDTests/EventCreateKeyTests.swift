import XCTest
@testable import DossierMD

/// The event creates and resolves keyed by the `event` / `event_resolve` kinds: AddEventDialog
/// (Calendar add, Exercise class booking, one key per booked person), the Calendar reschedule and
/// the Exercise "Attended" button.
///
/// The failure these pin: each of those sent no key and closed behind `try?`, so a response lost to
/// a timeout either filed a second event on the retry or said nothing at all. A class booked for
/// three people whose second create failed was reported as booked for everyone.
///
/// Xcode-only like the rest of DossierMDTests (the pure helpers also run in the Linux harness).
final class EventCreateKeyTests: XCTestCase {
    func testPerMemberKeysDifferAndSurviveARetry() {
        let first = memberCreateKeys([:], for: ["m1", "m2"])
        XCTAssertEqual(Set(first.keys), ["m1", "m2"])
        XCTAssertNotEqual(first["m1"], first["m2"], "two people shared one key, so the server replays the first booking for the second")

        XCTAssertEqual(memberCreateKeys(first, for: ["m1", "m2"]), first, "the retry rotated a key, so a lost first response books that person twice")

        let widened = memberCreateKeys(first, for: ["m2", "m3"])
        XCTAssertEqual(Set(widened.keys), ["m2", "m3"], "a deselected person was still booked")
        XCTAssertEqual(widened["m2"], first["m2"])
        XCTAssertNotNil(widened["m3"])
        XCTAssertNotEqual(widened["m3"], first["m1"])
        XCTAssertNotEqual(widened["m3"], first["m2"])
        for key in widened.values {
            XCTAssertNotNil(key.range(of: "^[A-Za-z0-9_-]{8,64}$", options: .regularExpression), "\(key) is outside the backend's key pattern")
        }
    }

    /// The Attended button's bookkeeping, as ExerciseScreen does it: one key per event, kept by a
    /// failure (the retry replays it), dropped on success, and no second resolve while one is out.
    func testAFailedAttendedKeepsItsKeyForTheRetry() throws {
        var keys: [String: ResolveKey] = [:]
        let first = try XCTUnwrap(beginResolve("e1", held: keys["e1"], inFlight: nil))
        keys["e1"] = first
        XCTAssertNil(beginResolve("e1", held: keys["e1"], inFlight: first.key), "a second tap raced the first resolve")
        XCTAssertNil(beginResolve("e2", held: keys["e2"], inFlight: first.key), "another row resolved while one was out")
        // The first resolve failed: the key stays, and the retry sends it again.
        XCTAssertEqual(beginResolve("e1", held: keys["e1"], inFlight: nil), first)
        let other = try XCTUnwrap(beginResolve("e2", held: keys["e2"], inFlight: nil))
        XCTAssertNotEqual(other.key, first.key)
        // The retry landed: the key goes.
        keys["e1"] = nil
        XCTAssertNotEqual(beginResolve("e1", held: keys["e1"], inFlight: nil)?.key, first.key)
    }

    func testTheEventWriteSitesSendKeysAndSayWhenTheyFail() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        for name in ["CalendarScreen.swift", "ExerciseScreen.swift"] {
            let source = try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
            XCTAssertFalse(source.contains("try? await repo.api.createEvent"), "\(name) swallows a createEvent failure")
            XCTAssertFalse(source.contains("try? await repo.api.resolveEvent"), "\(name) swallows a resolveEvent failure")
        }
        let calendar = try String(contentsOf: screens.appendingPathComponent("CalendarScreen.swift"), encoding: .utf8)
        XCTAssertTrue(calendar.contains("repo.api.createEvent(fid, idempotencyKey:"), "the Calendar add or reschedule sends no key")
        let exercise = try String(contentsOf: screens.appendingPathComponent("ExerciseScreen.swift"), encoding: .utf8)
        XCTAssertTrue(exercise.contains("runFormWrite(snapshot:"), "Attended bypasses the frozen submit runner")
        XCTAssertTrue(exercise.contains("repo.api.createEvent(fid, idempotencyKey:"), "a class booking sends no key")
        XCTAssertTrue(exercise.contains("resolveEvent(snapshot.owner.familyId, snapshot.owner.subjectId,"), "Attended resolves a live target")
        XCTAssertTrue(exercise.contains("idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson"), "Attended rebuilds its request")
    }

    /// The one-tap reminder / booking creates and the hub and assessment event sheets:
    /// each used to `try?` the create with no key and close (or flip its toggle) either way, so a
    /// refused create said nothing and a lost response filed a second reminder on the retry. The
    /// assessment reading log was the same `try?` shape.
    func testTheReminderAndHubEventCreatesSendKeysAndSayWhenTheyFail() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let names = ["SleepScreen.swift", "CycleScreen.swift", "ScreeningScreen.swift",
                     "../UI/HubPanels.swift", "AssessmentsScreen.swift", "InsuranceScreen.swift"]
        for name in names {
            let source = try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
            XCTAssertFalse(source.contains("try? await repo.api.createEvent"), "\(name) swallows a createEvent failure")
            XCTAssertFalse(source.contains("try? await repo.log"), "\(name) swallows a quick-log failure")
            // Every call passes its key second: `createEvent(fid, idempotencyKey: …, body)`.
            var calls = 0
            var rest = source[...]
            while let call = rest.range(of: "createEvent(") {
                let args = rest[call.upperBound...]
                let afterFid = args.drop { $0 != "," }.dropFirst().drop { $0 == " " || $0 == "\n" }
                XCTAssertTrue(afterFid.hasPrefix("idempotencyKey:"), "\(name) calls createEvent without a key")
                calls += 1
                rest = args
            }
            XCTAssertGreaterThan(calls, 0, "\(name) no longer creates an event; update this tripwire")
        }
    }

    /// Another person's queued workouts are cleared before this person's snapshot is read (twin of
    /// Android's `key(fid, memberId)` around PendingWorkouts). The snapshot waits on the queue's
    /// actor, so the old rows used to stay on screen under the new person until it answered.
    func testPendingWorkoutsClearTheLastPersonsRowsFirst() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let pending = try String(contentsOf: screens.appendingPathComponent("OfflineWorkoutEntry.swift"), encoding: .utf8)
        let clear = try XCTUnwrap(pending.range(of: "if loadedFor != owner {\n                rows = []"), "PendingWorkouts keeps the last person's rows")
        let snapshot = try XCTUnwrap(pending.range(of: "await queue.snapshot()"))
        XCTAssertLessThan(clear.lowerBound, snapshot.lowerBound, "the rows are cleared only after the slow snapshot")
    }
}
