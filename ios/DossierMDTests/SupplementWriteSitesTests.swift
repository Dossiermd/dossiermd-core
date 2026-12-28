import XCTest
@testable import DossierMD

/// Source tripwires for the supplement-side writes on a bad network.
/// Both are view code, so what the fix depends on is pinned by reading the screen
/// sources, as WriteSiteOutcomeTests does for the other quick-log screens. The seed's decision itself
/// (`keepPrivateAfterSeed`) is pinned in WriteSubmitTests.
///
/// Xcode-only like the rest of DossierMDTests.
final class SupplementWriteSitesTests: XCTestCase {
    private func screen(_ name: String) throws -> String {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        return try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
    }

    /// A dose change and a diary episode are logged through the repository's capturing wrapper. The
    /// dose change used to close its sheet first and `try?` the raw create, so an offline or 5xx save
    /// vanished with no message; the diary's raw create showed an error but never captured offline.
    /// Twins: Android SupplementsScreen.kt `DoseChangeDialog` and EpisodesScreen.kt `AddEpisodeDialog`.
    func testEpisodeLogsGoThroughTheCapturingWrapper() throws {
        for name in ["SupplementsScreen.swift", "EpisodesScreen.swift"] {
            let source = try screen(name)
            XCTAssertTrue(source.contains("repo.logEpisode("), "\(name) does not log its episode through repo.logEpisode")
            XCTAssertFalse(source.contains("api.createEpisode("), "\(name) calls api.createEpisode — offline saves are lost")
            XCTAssertFalse(source.contains("try? await repo.logEpisode"), "\(name) swallows the episode log's answer")
        }
    }

    /// "Keep private" on a new supplement fails CLOSED: it starts on, Save waits for the unit's
    /// `default_private` read to settle, and a late answer never flips the user's own choice. It used to
    /// start off and seed from an unbounded `try?`, so a failing /usage saved birth control or HRT
    /// non-private. Twin: Android SupplementsScreen.kt AddSupplementDialog (`privacyReady`).
    func testKeepPrivateOnANewSupplementFailsClosed() throws {
        let source = try screen("SupplementDialogs.swift")
        XCTAssertTrue(source.contains("@State private var keepPrivate = true"), "a new supplement's Keep private must start on")
        XCTAssertTrue(source.contains("privacyReady"), "Save must wait for the default_private read to settle")
        XCTAssertTrue(source.contains("privacyTouched"), "a late default_private answer must not overwrite the user's toggle")
        XCTAssertTrue(source.contains("keepPrivateAfterSeed("), "the seed must go through keepPrivateAfterSeed")
        XCTAssertFalse(
            source.contains("(try? await repo.api.usage(familyId))?.default_private"),
            "the default_private seed is unbounded and fails open"
        )
    }

    /// The family's catalogue is readable by every member, so a private item offers and sends no copy.
    /// The server ignores one too. Twin: web AddSupplementDialog.test.tsx, Android DecimalMedicationFormsTest.
    func testAPrivateItemLeavesNoCatalogueCopy() throws {
        let source = try screen("SupplementDialogs.swift")
        XCTAssertTrue(source.contains("if mode == \"custom\" && !draftMode && !keepPrivate {"))
        XCTAssertTrue(source.contains("save_to_catalog: saveToCatalog && mode == \"custom\" && !draftMode && !keepPrivate ? true : nil"))
    }

    /// The edit parent awaits the real PATCH and lets the form keep itself open on a
    /// failure; it used to `try?` the write and then close and refresh regardless, so a typed timing
    /// refusal (or any failure) vanished with the user's edits. A tripwire only — the runtime proof is
    /// RegimenSaveFlowTests.
    func testEditParentAwaitsTheWriteAndClosesOnlyOnSuccess() throws {
        let screen = try screen("SupplementsScreen.swift")
        XCTAssertFalse(screen.contains("try? await repo.api.updateSupplement(familyId, supplement.id, idempotencyKey:"),
                       "the edit save swallows its answer")
        XCTAssertTrue(screen.contains("_ = try await repo.api.updateSupplement(familyId, supplement.id, idempotencyKey: idempotencyKey, update)"))
        let dialogs = try self.screen("SupplementDialogs.swift")
        XCTAssertTrue(dialogs.contains("submitState.submitEdit(update"), "the edit form must submit through RegimenSubmitState (keyed)")
        XCTAssertTrue(dialogs.contains("submitState.record(error, slots:"), "the add form must record a typed timing refusal")
    }
}
