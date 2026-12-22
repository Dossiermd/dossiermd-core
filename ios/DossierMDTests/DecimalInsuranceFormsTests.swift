import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

@MainActor final class DecimalInsuranceFormsTests: XCTestCase {
    private let valid: [(String, Double)] = [("6,2",6.2),("6.2",6.2),(" 6,2 ",6.2),(",5",0.5),(".5",0.5),("6,",6),("6.",6),("1,234",1.234)]
    private let invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u{00a0}234", "1\u{202f}234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"]
    private var repo: DossierMDRepository!
    override func setUp() async throws {
        CreateSubmitStore.shared.clearAll()
        try await super.setUp()
        let tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, health: CreateRetryFixtures.Health())
        OfflineState.shared.markOnline()
    }
    override func tearDown() async throws {
        repo.tokens.clear(); repo = nil
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline()
        try await super.tearDown()
    }
    private func json(_ snapshot: WriteSnapshot) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: Data(snapshot.bodyJson.utf8)) as? [String: Any])
    }
    private func check<C: View>(_ host: DecimalFormHost<C>, label: String, key: String, saveLabel: String,
                                saves: () -> [[String: Any]], required: Bool = false,
                                prepare: () async throws -> Void = {}) async throws {
        try await prepare()
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == label } }
        let before = saves().count
        for bad in invalid {
            try await host.paste(bad, into: host.field(label))
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == saveLabel && $0.accessibilityTraits.contains(.notEnabled) } }
            XCTAssertTrue(try host.field(label).accessibilityHint?.contains("Enter a number") == true)
            XCTAssertEqual(saves().count, before)
        }
        for (raw, expected) in valid + [("0", 0)] {
            try await prepare()
            try await host.paste(raw, into: host.field(label)); let count = saves().count
            try await host.activate(saveLabel); try await host.waitFor { saves().count == count + 1 }
            XCTAssertEqual(saves().last?[key] as? Double, expected)
        }
        if !required {
            try await prepare()
            try await host.paste("", into: host.field(label)); let count = saves().count
            try await host.activate(saveLabel); try await host.waitFor { saves().count == count + 1 }
            XCTAssertNil(saves().last?[key])
        }
    }
    // DECIMAL_FORM_CASE D22.deductible
    // DECIMAL_FORM_CASE D22.oopMax
    // DECIMAL_FORM_CASE D22.premium
    func testPolicyCommaAndDotReachTheRealSaveMalformedNonblankBlocksTheRealSaveAndBlankKeepsExistingMeaning() async throws {
        executionTimeAllowance = 600 // every amount × every vector, for a new record and an edit
        var saved: [[String: Any]] = []
        for editing in [false, true] {
        let existing = editing ? try JSONDecoder().decode(InsurancePolicyOut.self, from: Data(#"{"id":"p","insurer":"Synthetic insurer","deductible":0.0000001,"out_of_pocket_max":0.0000001,"premium":0.0000001,"currency":"GBP"}"#.utf8)) : nil
        var pending: [String: Any] = [:]
        let host = DecimalFormHost(PolicyDialog(repo: repo,
            writeOwner: formWriteOwner(repo, "family-1", "", "insurance-policies"), existing: existing,
            members: [], onDismiss: {}, onSave: { pending = try self.json($0) },
            onSaved: { saved.append(pending) }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Insurer" || $0.accessibilityLabel == "Insurer" } }
        let prepare = { try await host.paste("Synthetic insurer", into: host.field("Insurer")) }
        try await check(host, label: "Deductible (optional)", key: "deductible", saveLabel: editing ? "Save changes" : "Add policy", saves: { saved }, prepare: prepare)
        try await check(host, label: "Out-of-pocket max (optional)", key: "out_of_pocket_max", saveLabel: editing ? "Save changes" : "Add policy", saves: { saved }, prepare: prepare)
        try await check(host, label: "Premium (optional)", key: "premium", saveLabel: editing ? "Save changes" : "Add policy", saves: { saved }, prepare: prepare)
        host.close()
        }
    }
    // DECIMAL_FORM_CASE D23.billed
    // DECIMAL_FORM_CASE D23.allowed
    // DECIMAL_FORM_CASE D23.insurerPaid
    // DECIMAL_FORM_CASE D23.patientOwes
    func testClaimCommaAndDotReachTheRealSaveMalformedNonblankBlocksTheRealSaveAndBlankKeepsExistingMeaning() async throws {
        executionTimeAllowance = 600 // every amount × every vector, for a new record and an edit
        var saved: [[String: Any]] = []
        for editing in [false, true] {
        let existing = editing ? try JSONDecoder().decode(InsuranceClaimOut.self, from: Data(#"{"id":"c","status":"submitted","billed_amount":0.0000001,"allowed_amount":0.0000001,"insurer_paid":0.0000001,"patient_owes":0.0000001,"currency":"GBP"}"#.utf8)) : nil
        var pending: [String: Any] = [:]
        let host = DecimalFormHost(ClaimDialog(repo: repo,
            writeOwner: formWriteOwner(repo, "family-1", "", "insurance-claims"), existing: existing,
            policies: [], members: [], onDismiss: {}, onSave: { pending = try self.json($0) },
            onSaved: { saved.append(pending) }))
        defer { host.close() }
        try await check(host, label: "Billed (optional)", key: "billed_amount", saveLabel: editing ? "Save changes" : "Add claim", saves: { saved })
        try await check(host, label: "Allowed (optional)", key: "allowed_amount", saveLabel: editing ? "Save changes" : "Add claim", saves: { saved })
        try await check(host, label: "Insurer paid (optional)", key: "insurer_paid", saveLabel: editing ? "Save changes" : "Add claim", saves: { saved })
        try await check(host, label: "You owe (patient responsibility)", key: "patient_owes", saveLabel: editing ? "Save changes" : "Add claim", saves: { saved })
        host.close()
        }
    }
    // DECIMAL_FORM_CASE D24.amount
    // DECIMAL_FORM_CASE D24.reimbursed
    func testExpenseCommaAndDotReachTheRealSaveMalformedNonblankBlocksTheRealSaveAndBlankKeepsExistingMeaning() async throws {
        executionTimeAllowance = 600 // every amount × every vector, for a new record and an edit
        var saved: [[String: Any]] = []
        for editing in [false, true] {
        let existing = editing ? try JSONDecoder().decode(MedicalExpenseOut.self, from: Data(#"{"id":"e","expense_date":"2026-10-01","category":"copay","amount":0.0000001,"reimbursable":false,"reimbursed_amount":0.0000001,"currency":"GBP"}"#.utf8)) : nil
        var pending: [String: Any] = [:]
        let host = DecimalFormHost(ExpenseDialog(repo: repo,
            writeOwner: formWriteOwner(repo, "family-1", "", "medical-expenses"), existing: existing,
            policies: [], claims: [], members: [], onDismiss: {}, onSave: { pending = try self.json($0) },
            onSaved: { saved.append(pending) }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Amount" } }
        let prepare = { try await host.paste("1", into: host.field("Amount")) }
        let prepareReimbursed = {
            try await prepare()
            if !host.fields.contains(where: { $0.accessibilityLabel == "Reimbursed so far (optional)" }) {
                try await host.toggle("Claimable back (reimbursable)")
                try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Reimbursed so far (optional)" } }
            }
        }
        try await check(host, label: "Amount", key: "amount", saveLabel: editing ? "Save changes" : "Add expense", saves: { saved }, required: true, prepare: prepare)
        try await check(host, label: "Reimbursed so far (optional)", key: "reimbursed_amount", saveLabel: editing ? "Save changes" : "Add expense", saves: { saved }, prepare: prepareReimbursed)
        host.close()
        }
    }
}
