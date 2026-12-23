import XCTest

/// Source tripwires for the voice "Confirm & log" and the intake submit.
///
/// Both writes awaited the server with no deadline and no Idempotency-Key while every way out of
/// the sheet was disabled, so a stalled link trapped it until URLSession gave up, and a retry after
/// a lost answer logged the reading (or the whole health history) twice. These pin that both go
/// through `runFormWrite` with the form's key. The deadline and the unconfirmed-outcome copy are
/// pinned in WriteSubmitTests. Twins: Android VoiceAssistant.kt / IntakeWizard.kt.
///
/// Xcode-only like the rest of DossierMDTests: a source scan, so it needs no simulator state.
final class VoiceIntakeSubmitTests: XCTestCase {
    private static let screens = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("DossierMD/Screens")

    private static func source(_ name: String) throws -> String {
        try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
    }

    /// Every `call` in `source` sits inside a `runFormWrite(` closure (one opened within the
    /// preceding few lines) and passes the closure's `key`.
    private func assertEveryCallIsBoundedAndKeyed(_ name: String, call: String, keyed: String) throws {
        let source = try Self.source(name)
        XCTAssertTrue(source.contains("runFormWrite("), "\(name) no longer bounds its submit with runFormWrite")
        let calls = source.components(separatedBy: call).count - 1
        XCTAssertGreaterThan(calls, 0, "\(name) no longer calls \(call): update this tripwire")
        XCTAssertEqual(calls, source.components(separatedBy: keyed).count - 1, "\(name) calls \(call) without the form's key")
        var searchFrom = source.startIndex
        while let hit = source.range(of: call, range: searchFrom..<source.endIndex) {
            let windowStart = source.index(hit.lowerBound, offsetBy: -300, limitedBy: source.startIndex) ?? source.startIndex
            XCTAssertTrue(
                source[windowStart..<hit.lowerBound].contains("runFormWrite("),
                "\(name) calls \(call) outside runFormWrite, so it has no deadline"
            )
            searchFrom = hit.upperBound
        }
    }

    func testVoiceApplyIsBoundedAndKeyed() throws {
        try assertEveryCallIsBoundedAndKeyed(
            "VoiceAssistant.swift",
            call: "voiceIntentApplyBatch(",
            keyed: "voiceIntentApplyBatch(snapshot.owner.familyId, snapshot.key, bodyJson: snapshot.bodyJson)"
        )
    }

    func testIntakeSubmitIsBoundedAndKeyed() throws {
        try assertEveryCallIsBoundedAndKeyed(
            "IntakeWizard.swift",
            call: "repo.api.submitIntake(",
            keyed: "idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)"
        )
    }

    /// A 409 for a journal day that changed keeps the card, and Confirm reads and seals the day again.
    /// The behaviour is tested on Android (JournalConflictTest) and web (VoiceAssistantDialog.test.tsx).
    func testVoiceConfirmAfterAJournalConflictSealsTheDayAgain() throws {
        let source = try Self.source("VoiceAssistant.swift")
        XCTAssertTrue(source.contains("catch where isJournalConflict(error)"))
        // The refusal unlocks the card: its own Confirm seals again, and Retry isn't offered. A day
        // that can't be opened gets its own words, since confirming again can't help.
        XCTAssertTrue(source.contains("throw LocalWriteRefusal(message: journalRefusalCode(error) == JOURNAL_UNREADABLE_CODE ? JournalUnreadableCopy.REFUSED : VOICE_JOURNAL_DAY_CHANGED)"))
    }

    /// The voice apply key is minted per parsed intent: a retry of the same card reuses it, a new
    /// card (or Start over) gets a fresh one.
    func testVoiceApplyKeyIsHeldPerIntent() throws {
        let source = try Self.source("VoiceAssistant.swift")
        XCTAssertTrue(source.contains("@State private var submit = CreateSubmit()"), "VoiceAssistant lost its canonical submit")
        XCTAssertTrue(source.contains("submit.begin(snapshot:"), "VoiceAssistant does not capture before dispatch")
        XCTAssertTrue(source.contains("onRetry: submit.canRetry"), "VoiceAssistant has no canonical recovery action")
    }

    /// The intake key is held once for the wizard; editing answers does NOT rotate it (the form-key rule).
    func testIntakeSubmitKeyIsHeldForTheWizard() throws {
        let source = try Self.source("IntakeWizard.swift")
        XCTAssertTrue(source.contains("@State private var write = CreateSubmit()"), "IntakeWizard lost its canonical submit")
        XCTAssertTrue(source.contains("write.begin(snapshot:"), "IntakeWizard does not freeze before dispatch")
        XCTAssertTrue(source.contains("onRetry: write.canRetry"), "IntakeWizard has no canonical recovery action")
    }
}
