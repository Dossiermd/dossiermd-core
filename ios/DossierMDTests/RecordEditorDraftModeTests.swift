import Foundation
import XCTest
@testable import DossierMD

/// The canonical record editors' Inbox draft mode and the Insurance "Attached file" link. The Inbox confirms a
/// claim, an expense or a medication in the editor its own page uses and files it with the email,
/// so nothing may be written before File. The editors are view code, so what the Inbox depends on is
/// pinned by reading their sources, as SupplementWriteSitesTests does. Twins: web
/// components/insurance/InsuranceClaimDialog.tsx + MedicalExpenseDialog.tsx +
/// components/AddSupplementDialog.tsx; Android ui/InsuranceScreen.kt + ui/SupplementsScreen.kt.
///
/// Xcode-only like the rest of DossierMDTests.
final class RecordEditorDraftModeTests: XCTestCase {
    private func source(_ path: String) throws -> String {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        return try String(contentsOf: root.appendingPathComponent("DossierMD/\(path)"), encoding: .utf8)
    }

    /// The text from `start` up to the first `end` after it.
    private func slice(_ text: String, from start: String, to end: String) throws -> String {
        let head = try XCTUnwrap(text.range(of: start), "missing \(start)")
        let tail = try XCTUnwrap(
            text.range(of: end, range: head.upperBound..<text.endIndex), "missing \(end) after \(start)"
        )
        return String(text[head.lowerBound..<tail.lowerBound])
    }

    /// Whether the code just before the first `needle` opens `block`, i.e. `needle` sits inside it.
    /// Comment lines between the two are not code.
    private func opens(_ text: String, _ block: String, before needle: String) throws -> Bool {
        let at = try XCTUnwrap(text.range(of: needle), "missing \(needle)")
        var lines = text[..<at.lowerBound].components(separatedBy: "\n").map { $0.trimmingCharacters(in: .whitespaces) }
        while let last = lines.last, last.isEmpty || last.hasPrefix("//") { lines.removeLast() }
        return lines.last?.hasSuffix(block) == true
    }

    /// A claim or expense filed from an email is for the Inbox's "File to" person, so in draft
    /// mode the editor shows no person picker and its body names nobody: an update that carried the
    /// record's own member_id would be refused ("That record is for someone else."). Save hands the
    /// body to `onDraft`, never to `onSave`, the Insurance page's write — the one body its fields
    /// build (`ClaimFields.body` / `ExpenseFields.body`). A reopened draft wins over the record field
    /// by field, so an update draft reopens on what was saved (Android's rule).
    func testClaimAndExpenseDraftsHideThePersonAndWriteNothing() throws {
        let dialogs = try source("Screens/InsuranceDialogs.swift")
        let claimFields = try slice(dialogs, from: "struct ClaimFields: Hashable {", to: "struct ClaimDialog: View {")
        let claim = try slice(dialogs, from: "struct ClaimDialog: View {", to: "// --- Expense dialog")
        let expenseFields = try slice(dialogs, from: "struct ExpenseFields: Hashable {", to: "struct ExpenseDialog: View {")
        let expense = try slice(dialogs, from: "struct ExpenseDialog: View {", to: "private func firstNonBlank(")
        for (name, value, kind, fields, editor) in [("ClaimDialog", "claim", "Claim", claimFields, claim),
                                                    ("ExpenseDialog", "expense", "Expense", expenseFields, expense)] {
            XCTAssertTrue(editor.contains("private var draftMode: Bool { onDraft != nil }"), "\(name) has no draft mode")
            XCTAssertEqual(editor.components(separatedBy: "MemberPicker(").count, 2, "\(name) must have one person picker")
            XCTAssertTrue(
                try opens(editor, "if !draftMode {", before: "MemberPicker("),
                "\(name) shows its person picker in draft mode"
            )
            XCTAssertTrue(
                fields.contains("member_id: (draftMode || memberId.isEmpty) ? nil : memberId"),
                "\(name)'s draft names a person; the Inbox files it for its File-to person"
            )
            XCTAssertTrue(
                editor.contains("let \(value) = fields.body(editing: existing != nil, draftMode: draftMode, policies: policies"),
                "\(name) must build its body in one place, its fields' builder"
            )
            XCTAssertTrue(
                editor.contains("if let onDraft { onDraft(\(value)) } else { prepare(\(value)) }"),
                "\(name) must hand a draft to onDraft, never to the page's write"
            )
            XCTAssertTrue(editor.contains("@State private var fields: \(kind)Fields"), "\(name) holds its fields as one value")
            XCTAssertTrue(
                fields.contains("notes = draft?.notes ?? existing?.notes ?? \"\""),
                "\(name) must reopen a saved draft over the record it edits, field by field"
            )
            // A policy the list doesn't offer shows as none and is sent as none.
            XCTAssertTrue(fields.contains("let policyId = offered(self.policyId, policies.map(\\.id))"))
            XCTAssertTrue(editor.contains("selected: offered(fields.policyId, policies.map(\\.id))"))
        }
        XCTAssertTrue(expenseFields.contains("claimId = offered(self.claimId, claims.map(\\.id))"))
        XCTAssertTrue(expense.contains("selected: offered(fields.claimId, claims.map(\\.id))"))
    }

    /// A new expense from an email opens on the email's date (`defaultDate`) with the amount
    /// left for the user. MedicalExpenseCreate requires an amount, so the Inbox passes no `draft` for
    /// a fresh expense; `draft` only reopens a saved one. A blank amount still blocks Save.
    func testANewExpenseFromAnEmailOpensOnItsDateWithTheAmountBlank() throws {
        let dialogs = try source("Screens/InsuranceDialogs.swift")
        let expense = try slice(dialogs, from: "struct ExpenseFields: Hashable {", to: "private func firstNonBlank(")
        XCTAssertTrue(expense.contains("defaultDate: String = today(),"), "the Inbox can't open an expense on the email's date")
        XCTAssertTrue(expense.contains("draft: MedicalExpenseCreate? = nil,"))
        XCTAssertTrue(expense.contains("expenseDate = draft?.expense_date ?? existing?.expense_date ?? defaultDate"))
        XCTAssertTrue(
            expense.contains("amount = (draft?.amount ?? existing?.amount).map { formatDecimalInput($0) } ?? \"\""),
            "a new expense must open with its amount blank"
        )
        XCTAssertTrue(expense.contains("return !t.isEmpty && (num(t).map { $0 >= 0 } ?? false)"), "a blank amount must block Save")
        XCTAssertTrue(expense.contains("valid: fields.valid,"))
    }

    /// Draft mode writes nothing. The add dialog hands its body to `onDraft` before any write: no
    /// add, and no "Save to my … for next time" catalogue item, whose toggle is hidden. It keeps its
    /// person for the host to re-stamp. The edit dialog hands over the very PATCH it would send
    /// (explicit-null clears included) and hides Deactivate and Delete, which are writes of their own.
    func testMedicationDraftsWriteNothing() throws {
        let dialogs = try source("Screens/SupplementDialogs.swift")
        let add = try slice(dialogs, from: "struct AddSupplementDialog: View {", to: "struct EditSupplementDialog: View {")
        let edit = try slice(dialogs, from: "struct EditSupplementDialog: View {", to: "func intakeDayLevel(")

        XCTAssertTrue(add.contains("private var draftMode: Bool { onDraft != nil }"), "the add dialog has no draft mode")
        let beforeWrites = try slice(add, from: "private func save() {", to: "Task {")
        XCTAssertTrue(beforeWrites.contains("onDraft(request)"), "the draft is not handed over before the writes")
        // Only the draft branch's own return counts: save() opens with a guard that returns too.
        let handOver = try slice(beforeWrites, from: "if let onDraft {", to: "}")
        XCTAssertTrue(handOver.contains("onDraft(request)"), "the draft branch doesn't hand the draft over")
        XCTAssertTrue(handOver.contains("return"), "a draft falls through to the writes")
        XCTAssertTrue(beforeWrites.contains("member_id: memberId,"), "the draft lost its person")
        // The one write, keyed and frozen, is only reached past the draft branch above.
        XCTAssertTrue(add.contains("try await repo.api.addSupplement(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: body)"))
        let catalogue = try slice(add, from: "if mode == \"custom\" && !draftMode && !keepPrivate {", to: "private func save() {")
        XCTAssertTrue(catalogue.contains("Save to my \\(noun)s for next time"), "the catalogue toggle shows in draft mode")
        XCTAssertEqual(add.components(separatedBy: "Save to my \\(noun)s for next time").count, 2)

        XCTAssertTrue(edit.contains("private var draftMode: Bool { onDraft != nil }"), "the edit dialog has no draft mode")
        XCTAssertTrue(edit.contains("fields.update(supplement, today(), baseline: draftMode ? nil : baseline,"),
                      "the edit dialog must build its PATCH in one place, its fields' builder")
        // That one PATCH never carries supply in draft mode.
        XCTAssertTrue(edit.contains("supply: draftMode ? .Omit : supplyBody(supply, form: supplyForm, asNeeded: asNeeded))"),
                      "a draft's PATCH must never carry supply")
        XCTAssertTrue(edit.contains("if let onDraft { onDraft(update) } else {"),
                      "the edit dialog must hand a draft to onDraft, never to the page's write")
        XCTAssertTrue(edit.contains("write: onSave, onSaved: onSaved"), "outside draft mode the PATCH goes to the page's write")
        XCTAssertTrue(
            try opens(edit, "if !draftMode {", before: "Divider().overlay(Color.brandBorder)"),
            "Deactivate and Delete show in draft mode"
        )
    }

    /// One Keep private per filing. In draft mode neither medication editor offers Keep private —
    /// the filing's own decides for everything in it, and a private filing adds no records — so a new
    /// medication's body is never private, whatever the family's default, and draft mode never waits
    /// on that default. Outside draft mode a new item still starts private and fails closed
    /// (SupplementWriteSitesTests pins that path). Twin: Android RegimenDraftEditorsTest.
    func testDraftModeOffersNoKeepPrivateAndFilesNothingPrivate() throws {
        let dialogs = try source("Screens/SupplementDialogs.swift")
        let add = try slice(dialogs, from: "struct AddSupplementDialog: View {", to: "struct EditSupplementFields: Hashable {")
        let edit = try slice(dialogs, from: "struct EditSupplementDialog: View {", to: "func intakeDayLevel(")
        XCTAssertTrue(try opens(add, "if !draftMode {", before: #"ToggleRow(label: "Keep private""#),
                      "the add dialog offers Keep private in draft mode")
        XCTAssertTrue(try opens(edit, "if !draftMode {", before: #"ToggleRow(label: "Keep private""#),
                      "the edit dialog offers Keep private in draft mode")
        XCTAssertTrue(add.contains("exclude_from_processing: draftMode ? false : (keepPrivate || privacyTouched ? keepPrivate : nil),"),
                      "a draft's body must never be private, and an \"off\" nobody chose is left to the server")
        XCTAssertTrue(add.contains("if onDraft != nil { _privacyReady = State(initialValue: true) }"),
                      "draft mode must not wait on the family's default")
        XCTAssertTrue(add.contains("guard !draftMode else { return }"), "draft mode must not read the family's default")
        XCTAssertFalse(add.contains("_keepPrivate = State(initialValue: d.exclude_from_processing)"))
        XCTAssertTrue(add.contains("@State private var keepPrivate = true"), "a new item must start private")
    }

    /// In draft mode neither medication editor shows
    /// Track supply, neither body carries `supply`, and the hidden section never gates Save — a filing
    /// never starts, changes or stops tracking, and a stored amount above what a person may type can't
    /// block an Inbox change. Outside draft mode both editors show it. Twin: Android
    /// RegimenDraftEditorsTest (the draft dialogs hide Track supply; Save is not gated).
    func testDraftModeHidesTrackSupplyAndNeverSendsOrGatesOnIt() throws {
        let dialogs = try source("Screens/SupplementDialogs.swift")
        let add = try slice(dialogs, from: "struct AddSupplementDialog: View {", to: "struct EditSupplementFields: Hashable {")
        let edit = try slice(dialogs, from: "struct EditSupplementDialog: View {", to: "func intakeDayLevel(")
        XCTAssertTrue(try opens(add, "if !draftMode {", before: "SupplyFields(value: supply"),
                      "the add dialog shows Track supply in draft mode")
        XCTAssertTrue(try opens(edit, "if !draftMode {", before: "SupplyFields(value: supply"),
                      "the edit dialog shows Track supply in draft mode")
        XCTAssertTrue(add.contains("supply: draftMode ? nil : supplyBody(supply, form: supplyForm, asNeeded: asNeeded).tracked"),
                      "a new medication's draft must never carry supply")
        XCTAssertTrue(add.contains("(draftMode || !supplyBlocksSave(supply, form: supplyForm, asNeeded: asNeeded))"),
                      "a hidden section must not gate the add dialog's Save")
        XCTAssertTrue(edit.contains("supply: draftMode ? .Omit : supplyBody(supply, form: supplyForm, asNeeded: asNeeded)"),
                      "a medication change's draft must never carry supply")
        XCTAssertTrue(edit.contains("private var supplyBlocked: Bool { !draftMode && supplyBlocksSave("),
                      "a hidden section must not gate the edit dialog's Save")
        XCTAssertTrue(edit.contains("&& !supplyBlocked"), "a visible section's problem must gate Save")
    }

    /// A reopened new-medication draft keeps the day it started on, and so its course
    /// end — reopening never re-dates it to today. Twin: Android RegimenDraftEditorsTest.
    func testAReopenedMedicationDraftKeepsItsStartAndCourseEnd() throws {
        let dialogs = try source("Screens/SupplementDialogs.swift")
        let add = try slice(dialogs, from: "struct AddSupplementDialog: View {", to: "struct EditSupplementFields: Hashable {")
        XCTAssertTrue(add.contains("draftStartedOn = draft?.started_on"))
        let save = try slice(add, from: "private func save() {", to: "Task {")
        XCTAssertTrue(save.contains("let startedOn = draftStartedOn ?? today()"))
        XCTAssertTrue(save.contains("started_on: startedOn,"))
        XCTAssertTrue(save.contains("ended_on: isCourse ? courseEnd(startedOn, courseDays) : nil,"))
        XCTAssertFalse(save.contains("started_on: today()"), "a reopened draft is re-dated to today")
    }

    /// A reopened medication draft opens on its saved fields and offers neither the catalogue Search
    /// chip nor "Back to search", which would empty the name it was saved with. A fresh one keeps both.
    /// Twin: Android RegimenDraftEditorsTest `aReopenedMedicationDraftOpensOnItsFieldsWithoutTheCatalogueSearch`.
    func testAReopenedMedicationDraftOpensOnItsFieldsWithoutTheCatalogueSearch() throws {
        let dialogs = try source("Screens/SupplementDialogs.swift")
        let add = try slice(dialogs, from: "struct AddSupplementDialog: View {", to: "struct EditSupplementDialog: View {")
        XCTAssertTrue(add.contains("reopened = !(draft?.name.trimmed.isEmpty ?? true)"), "only a saved, named body reopens")
        XCTAssertTrue(add.contains("ui/SupplementsScreen.kt AddSupplementDialog `reopened` ↔ web components/AddSupplementDialog.tsx"),
                      "the twin note names all three halves")
        XCTAssertTrue(try opens(add, "if !reopened {", before: "ChipRow("), "a reopened draft still shows Search / Custom")
        XCTAssertTrue(add.contains(#"options: [("search", "Search"), ("custom", "Custom")],"#))
        XCTAssertTrue(add.contains("if mode == \"search\" && picked && !reopened {"),
                      "a reopened draft still offers \"Back to search\"")
        XCTAssertEqual(add.components(separatedBy: "‹ Back to search").count, 2)
    }

    /// The Insurance rows and the Inbox (its pickers, an update card's summary) name a claim or an
    /// expense with the one label pair beside formatMoney. Twin: Android ui/InsuranceScreen.kt.
    func testInsuranceRowsAndTheInboxNameARecordWithOneLabel() throws {
        let logic = try source("Screens/InsuranceLogic.swift")
        XCTAssertTrue(logic.contains("func claimLabel(_ c: InsuranceClaimOut) -> String {"))
        XCTAssertTrue(logic.contains("func expenseLabel(_ e: MedicalExpenseOut) -> String { formatMoney(e.amount, e.currency) }"))
        // One trim-to-nil beside them, which the label, the rows and the Inbox's pickers share.
        XCTAssertTrue(logic.contains("func filled(_ s: String?) -> String? {"))
        XCTAssertTrue(logic.contains("filled(c.provider) ?? \"Claim\""))
        let screen = try source("Screens/InsuranceScreen.swift")
        XCTAssertTrue(screen.contains("Text(claimLabel(c))"), "the claim rows re-derive their label")
        XCTAssertTrue(screen.contains("Text(expenseLabel(e))"), "the expense rows re-derive their label")
        XCTAssertFalse(screen.contains("filled(c.provider) ?? \"Claim\""))
        XCTAssertFalse(screen.contains("nonBlank"), "a second trim-to-nil beside filled")
        let inbox = try source("Screens/InboxScreen.swift")
        XCTAssertFalse(inbox.contains("func claimLabel("), "a second claimLabel")
        XCTAssertFalse(inbox.contains("func expenseLabel("), "a second expenseLabel")
        XCTAssertFalse(inbox.contains("func filled("), "a second filled")
    }

    /// A claim or expense with a document_id shows "Attached file" (icon and text), named "Open
    /// attached file" for VoiceOver, and opens the document detail route Documents uses. It is a read,
    /// so it sits in the row's text column, not behind `editable`: viewers see it too.
    func testInsuranceRowsLinkTheirAttachedFile() throws {
        let screen = try source("Screens/InsuranceScreen.swift")
        let link = try slice(screen, from: "private struct AttachedFileLink: View {", to: "\n}\n")
        XCTAssertTrue(link.contains("Label(\"Attached file\", systemImage: \"paperclip\")"))
        XCTAssertTrue(link.contains(".accessibilityLabel(\"Open attached file\")"))
        XCTAssertTrue(link.contains("onOpen(documentId)"))
        let claims = try slice(screen, from: "private struct ClaimsTab: View {", to: "private struct ExpensesTab: View {")
        let expenses = try slice(screen, from: "private struct ExpensesTab: View {", to: "\n}\n")
        for (name, row, tab) in [("ClaimsTab", "c", claims), ("ExpensesTab", "e", expenses)] {
            let column = try slice(
                tab,
                from: "if let notes = filled(\(row).notes) { MutedText(notes) }",
                to: ".frame(maxWidth: .infinity, alignment: .leading)"
            )
            XCTAssertTrue(column.contains("if let documentId = filled(\(row).document_id) {"), "\(name) rows don't link their file")
            XCTAssertTrue(
                column.contains("AttachedFileLink(documentId: documentId, onOpen: onOpenDocument)"),
                "\(name) rows don't link their file"
            )
        }
        let routes = try source("App/RouteBuilder.swift")
        let insurance = try slice(routes, from: "case \"insurance\":", to: "case \"genetics\":")
        XCTAssertTrue(
            insurance.contains("onOpenDocument: { navigate(\"document/\\($0)\") }"),
            "the link must open the document detail route"
        )
    }
}
