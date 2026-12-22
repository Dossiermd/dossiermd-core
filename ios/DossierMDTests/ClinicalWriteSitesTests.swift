import XCTest

/// Source tripwires for the clinical write sites.
///
/// A lab panel is a clinical record typed row by row: `try? await repo.api.createLabPanel` closed the
/// sheet whatever happened and sent no create key, so a refused or lost save threw the whole panel
/// away, and a retry after a lost answer could record it twice. The quick-log sheets (a reading, a
/// dose) swallowed DossierMD's own refusal the same way and closed as if they had saved. These pin
/// that no screen goes back to that shape, and that the lab dialog keeps its keyed submit.
///
/// Xcode-only like the rest of DossierMDTests: a source scan, so it needs no simulator state.
final class ClinicalWriteSitesTests: XCTestCase {
    private static let screens = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("DossierMD/Screens")

    private static func source(_ name: String) throws -> String {
        try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
    }

    func testNoClinicalWriteSiteSwallowsItsFailure() throws {
        let files = ["LabsScreen.swift", "ParseDocumentScreen.swift", "PersonSections.swift", "MeasurementsScreen.swift"]
        let swallowed = [
            "try? await repo.api.createLabPanel",
            "try? await repo.api.updateLabPanel",
            "(try? await repo.api.createLabPanel",
            // MeasurementsScreen reaches the wrapper through `vm.repo`, which `repo.log` alone misses.
            "try? await repo.log",
            "try? await vm.repo.log",
        ]
        for name in files {
            let source = try Self.source(name)
            for pattern in swallowed {
                XCTAssertFalse(source.contains(pattern), "\(name) swallows a clinical write's answer: \(pattern)")
            }
        }
    }

    /// Every lab-panel create carries the form's key, so a retry after a lost answer is one panel.
    func testEveryLabPanelCreateIsKeyed() throws {
        for name in ["LabsScreen.swift", "ParseDocumentScreen.swift", "PersonSections.swift"] {
            let source = try Self.source(name)
            let creates = source.components(separatedBy: "repo.api.createLabPanel(").count - 1
            let keyed = source.components(separatedBy: "repo.api.createLabPanel(fid, idempotencyKey: createKey,").count - 1
            XCTAssertGreaterThan(creates, 0, "\(name) no longer creates a lab panel: update this tripwire")
            XCTAssertEqual(creates, keyed, "\(name) creates a lab panel without the form's create key")
        }
    }

    /// The dialog owns the key, the busy guard and the error line (the AddRecordDialog pattern).
    func testTheLabPanelDialogHoldsAKeyedSubmit() throws {
        let source = try Self.source("LabsScreen.swift")
        guard let start = source.range(of: "struct AddLabPanelDialog: View {") else {
            return XCTFail("AddLabPanelDialog moved: update this tripwire")
        }
        let rest = source[start.upperBound...]
        let end = rest.range(of: "\nprivate struct ")?.lowerBound ?? rest.endIndex
        let dialog = String(rest[..<end])
        XCTAssertTrue(dialog.contains("CreateSubmitStore.shared"), "AddLabPanelDialog lost its create key and busy guard")
        XCTAssertTrue(dialog.contains("runFormWrite("), "AddLabPanelDialog's save is not bounded")
        XCTAssertTrue(dialog.contains("FormActionMessage("), "AddLabPanelDialog no longer shows why a save failed")
    }

    // MARK: - Treatment cycles and immunisations (IOS-CLINICAL-B)

    /// The text of one declaration, from `start` to the next top-level `\nprivate struct ` (or the
    /// file's end), so an assertion about one dialog cannot be satisfied by another.
    private static func declaration(_ source: String, _ start: String) -> String? {
        guard let head = source.range(of: start) else { return nil }
        let rest = source[head.upperBound...]
        let end = rest.range(of: "\nprivate struct ")?.lowerBound ?? rest.endIndex
        return String(rest[..<end])
    }

    private static func count(_ pattern: String, in source: String) -> Int {
        let regex = try! NSRegularExpression(pattern: pattern)
        return regex.numberOfMatches(in: source, range: NSRange(source.startIndex..., in: source))
    }

    /// A treatment regimen and a vaccine dose are clinical records: `try?` closed the sheet (or
    /// bumped the list) whatever happened, so a refused or lost save threw the entry away, and an
    /// unkeyed retry after a lost answer could file it twice.
    func testNoTreatmentOrImmunisationWriteSwallowsItsFailure() throws {
        let treatment = try Self.source("TreatmentScreen.swift")
        let immunisations = try Self.source("ImmunizationsScreen.swift")
        XCTAssertFalse(treatment.contains("try? await repo.api.createTreatmentCycle"), "a treatment create swallows its answer")
        XCTAssertFalse(immunisations.contains("try? await repo.createImmunization("), "an immunisation create swallows its answer")
        XCTAssertTrue(treatment.contains("onSave: { snapshot in"))
        // The add and edit sheets are separate dialogs now; each closes only on its own save.
        XCTAssertTrue(treatment.contains("onSaved: { addOpen = false; refresh += 1 }"))
        XCTAssertTrue(treatment.contains("onSaved: { editing = nil; refresh += 1 }"))

    }

    /// Every create carries a key, so a retry after a lost answer replays instead of duplicating.
    func testEveryTreatmentAndImmunisationCreateIsKeyed() throws {
        let treatment = try Self.source("TreatmentScreen.swift")
        let creates = Self.count(#"repo\.api\.createTreatmentCycle\("#, in: treatment)
        XCTAssertGreaterThan(creates, 0, "TreatmentScreen no longer creates a cycle: update this tripwire")
        XCTAssertEqual(creates, Self.count(#"repo\.api\.createTreatmentCycle\(snapshot\.owner\.familyId, idempotencyKey: snapshot\.key"#, in: treatment), "a treatment cycle is created without the form's key")

        let immunisations = try Self.source("ImmunizationsScreen.swift")
        let doses = Self.count(#"repo\.api\.createImmunization\("#, in: immunisations)
        // Record a dose, and Mark given.
        XCTAssertEqual(doses, 2, "ImmunizationsScreen's dose creates changed: update this tripwire")
        XCTAssertEqual(doses, Self.count(#"repo\.api\.createImmunization\([^()]*idempotencyKey: "#, in: immunisations), "an immunisation is created without a key")
    }

    /// Each form owns its key, busy guard and error line; Mark given keys each dose it targets.
    func testTheTreatmentAndDoseFormsHoldAKeyedSubmit() throws {
        let treatment = try Self.source("TreatmentScreen.swift")
        guard let dialog = Self.declaration(treatment, "private struct CycleDialog: View {") else {
            return XCTFail("CycleDialog moved: update this tripwire")
        }
        XCTAssertTrue(dialog.contains("CreateSubmitStore.shared"), "CycleDialog lost its create key and busy guard")
        XCTAssertTrue(dialog.contains("runFormWrite("), "CycleDialog's save is not bounded")
        XCTAssertTrue(dialog.contains("FormActionMessage("), "CycleDialog no longer shows why a save failed")

        let immunisations = try Self.source("ImmunizationsScreen.swift")
        guard let card = Self.declaration(immunisations, "private struct RecordDoseCard: View {") else {
            return XCTFail("RecordDoseCard moved: update this tripwire")
        }
        XCTAssertTrue(card.contains("@Binding var submit: CreateSubmit"), "RecordDoseCard lost its create key and busy guard")
        XCTAssertTrue(card.contains("runFormWrite("), "RecordDoseCard's save is not bounded")
        XCTAssertTrue(card.contains("FormActionMessage("), "RecordDoseCard no longer shows why a save failed")
        // Each Mark given keeps its own attempt in the session store, one row per targeted dose.
        XCTAssertTrue(immunisations.contains("submitStore[owner, row: row]"), "Mark given no longer keys each dose it targets")
        XCTAssertTrue(immunisations.contains("$0.key.hasPrefix(\"mark|\")"), "Mark given no longer keys each dose it targets")
    }

    /// A read-error Try again arms the offline retry before re-reading, or a known-offline
    /// app answers it from the short-circuit exactly as a moment earlier.
    func testTheImmunisationsRetryArmsTheReread() throws {
        let immunisations = try Self.source("ImmunizationsScreen.swift")
        XCTAssertTrue(immunisations.contains("retryRead {"), "the immunisations Try again does not arm the retry")
    }
}
