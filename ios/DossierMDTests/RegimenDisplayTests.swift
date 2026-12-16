import XCTest
@testable import DossierMD

// TWIN: web/src/lib/regimenDisplay.test.ts + useRegimenEventDisplay.test.tsx / Android ui/RegimenDisplayTest.kt.
final class RegimenDisplayTests: XCTestCase {
    private var item: SupplementOut {
        var row = SupplementOut(id: "m1", member_id: "self", name: "Zinnia private name")
        row.kind = "medication"; row.active = false
        row.dose = 7.5; row.dose_unit = "mg"; row.exclude_from_processing = true
        return row
    }
    private var event: EventOut {
        EventOut(id: "e1", member_id: "self", supplement_id: "m1", event_type: "supplement",
                 scheduled_for: "2026-09-07", status: "scheduled", title: "Medication reminder")
    }

    func testPrivatePolicyMatrixLeavesDTOsUnchanged() throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        for kind in ["medication", "supplement"] {
            let neutral = kind == "medication" ? "Medication reminder" : "Supplement reminder"
            var row = item; row.kind = kind
            var linked = event; linked.title = neutral
            let beforeRow = try encoder.encode(row), beforeEvent = try encoder.encode(linked)
            let cases: [(String?, Bool, Bool)] = [
                ("self", true, false), ("other", true, false), (nil, true, false),
                ("self", false, false), ("self", true, true)
            ]
            for (selfId, unlocked, countsOnly) in cases {
                let visible = selfId == "self" && unlocked && !countsOnly
                XCTAssertEqual(aggregateRegimenVisible(row, selfId, unlocked, countsOnly), visible)
                XCTAssertEqual(regimenEventDisplay(linked, row, selfId, unlocked, countsOnly),
                    RegimenEventDisplay(title: visible ? "Take Zinnia private name" : neutral, keptPrivate: visible))
            }
            for role in ["owner", "admin", "member", "viewer"] {
                var other = row; other.member_id = "other"
                var otherEvent = linked; otherEvent.member_id = "other"
                XCTAssertFalse(aggregateRegimenVisible(other, "self", true, false), role)
                XCTAssertEqual(regimenEventDisplay(otherEvent, other, "self", true, false),
                    RegimenEventDisplay(title: neutral, keptPrivate: false))
            }
            var wrongId = row; wrongId.id = "wrong"
            var wrongMember = row; wrongMember.member_id = "wrong"
            for candidate in [nil, wrongId, wrongMember] as [SupplementOut?] {
                XCTAssertEqual(regimenEventDisplay(linked, candidate, "self", true, false),
                    RegimenEventDisplay(title: neutral, keptPrivate: false))
            }
            var publicRow = row; publicRow.exclude_from_processing = false
            var publicEvent = linked; publicEvent.title = "Take public item"
            XCTAssertTrue(aggregateRegimenVisible(publicRow, nil, false, true))
            XCTAssertEqual(regimenEventDisplay(publicEvent, publicRow, nil, true, false),
                RegimenEventDisplay(title: "Take public item", keptPrivate: false))
            for (unlocked, countsOnly) in [(false, false), (true, true)] {
                XCTAssertEqual(regimenEventDisplay(publicEvent, publicRow, "self", unlocked, countsOnly),
                    RegimenEventDisplay(title: neutral, keptPrivate: false))
            }
            XCTAssertEqual(try encoder.encode(row), beforeRow)
            XCTAssertEqual(try encoder.encode(linked), beforeEvent)
        }
    }

    func testUnlinkedAppointmentRetainsItsTitle() {
        var appointment = event; appointment.supplement_id = nil; appointment.title = "Public appointment"
        XCTAssertEqual(regimenEventDisplay(appointment, item, "self", true, false),
            RegimenEventDisplay(title: "Public appointment", keptPrivate: false))
    }

    func testPrivacyCopyStatesTheFullScope() {
        XCTAssertEqual(REGIMEN_PRIVACY_COPY, "Kept private: you can see this in your own app. Reminders and widgets use a neutral title. It is excluded from the assistant, reports and sharing. People who already have access to this family record may still see it. Your own downloads and Emergency Medical Card can include it.")
    }

    @MainActor func testReadStateWithholdsOldOwnersAndRejectsLateAnswers() {
        let repository = NSObject(), replacement = NSObject()
        let scope = RegimenDisplayScope(repository: ObjectIdentifier(repository), userId: "user", familyId: "family",
            selfMemberId: "self", generation: 1, unlocked: true, countsOnly: false)
        var changes: [RegimenDisplayScope] = []
        var next = scope; next.repository = ObjectIdentifier(replacement); changes.append(next)
        next = scope; next.userId = "new-user"; changes.append(next)
        next = scope; next.familyId = "new-family"; changes.append(next)
        next = scope; next.selfMemberId = "new-self"; changes.append(next)
        next = scope; next.selfMemberId = nil; changes.append(next)
        next = scope; next.generation = 2; changes.append(next)
        next = scope; next.unlocked = false; changes.append(next)
        next = scope; next.countsOnly = true; changes.append(next)
        next = scope; next.refreshRevision = 1; changes.append(next)
        for next in changes {
            let state = RegimenEventDisplayState()
            let first = state.begin(scope)
            state.settle(scope, first, .loaded([item])) { _ in XCTFail("Unexpected authorization rejection"); return false }
            XCTAssertEqual(state.display(event, scope), RegimenEventDisplay(title: "Take Zinnia private name", keptPrivate: true))
            XCTAssertEqual(state.display(event, next), RegimenEventDisplay(title: "Medication reminder", keptPrivate: false))
            _ = state.begin(next)
            state.settle(scope, first, .loaded([item])) { _ in XCTFail("Unexpected authorization rejection"); return false }
            XCTAssertEqual(state.display(event, next), RegimenEventDisplay(title: "Medication reminder", keptPrivate: false))
            state.clear()
            state.settle(scope, first, .loaded([item])) { _ in XCTFail("Unexpected authorization rejection"); return false }
            XCTAssertEqual(state.display(event, scope), RegimenEventDisplay(title: "Medication reminder", keptPrivate: false))
        }
    }

    @MainActor func testReadStateFiltersAssociationsAndRetryClearsOldValueAndError() {
        let repository = NSObject()
        let scope = RegimenDisplayScope(repository: ObjectIdentifier(repository), userId: "user", familyId: "family",
            selfMemberId: "self", generation: 1, unlocked: true, countsOnly: false)
        let state = RegimenEventDisplayState()
        let first = state.begin(scope)
        var other = item; other.id = "other"; other.member_id = "other"
        state.settle(scope, first, .loaded([item, other])) { _ in XCTFail("Unexpected authorization rejection"); return false }
        var otherEvent = event; otherEvent.supplement_id = "other"; otherEvent.member_id = "other"
        XCTAssertFalse(state.display(otherEvent, scope).keptPrivate)
        let retry = state.begin(scope)
        XCTAssertFalse(state.display(event, scope).keptPrivate)
        state.settle(scope, first, .loaded([item])) { _ in XCTFail("Unexpected authorization rejection"); return false }
        XCTAssertFalse(state.display(event, scope).keptPrivate)
        state.settle(scope, retry, .failed(URLError(.notConnectedToInternet))) { _ in XCTFail("Unexpected authorization rejection"); return false }
        XCTAssertTrue(state.failed(scope))
        let recovered = state.begin(scope)
        XCTAssertFalse(state.failed(scope))
        state.settle(scope, recovered, .loaded([item])) { _ in XCTFail("Unexpected authorization rejection"); return false }
        XCTAssertTrue(state.display(event, scope).keptPrivate)
        var hidden = scope; hidden.selfMemberId = nil; XCTAssertFalse(hidden.canRead)
        hidden = scope; hidden.unlocked = false; XCTAssertFalse(hidden.canRead)
        hidden = scope; hidden.countsOnly = true; XCTAssertFalse(hidden.canRead)
    }

    @MainActor func testCurrentDenialsClearPrivateRowsAndInvokeOwningAuthorizationBoundaryOnce() {
        let repository = NSObject()
        let scope = RegimenDisplayScope(repository: ObjectIdentifier(repository), userId: "user", familyId: "family",
            selfMemberId: "self", generation: 1, unlocked: true, countsOnly: false)
        for status in [401, 403] {
            let state = RegimenEventDisplayState()
            let request = state.begin(scope)
            state.settle(scope, request, .loaded([item])) { _ in XCTFail("Unexpected rejection"); return false }
            var rejected: [Int] = []
            let boundary: (Error) -> Bool = { error in
                XCTAssertFalse(state.display(self.event, scope).keptPrivate)
                rejected.append((error as? ApiError)?.status ?? 0)
                return true
            }
            state.settle(scope, request, .failed(httpError(status)), onAuthorizationError: boundary)
            XCTAssertEqual(rejected, [status])
            XCTAssertFalse(state.failed(scope)) // The owning boundary handles denial, not local Retry.
            state.settle(scope, request, .failed(httpError(status)), onAuthorizationError: boundary)
            state.settle(scope, request, .loaded([item]), onAuthorizationError: boundary)
            XCTAssertEqual(rejected, [status])
            XCTAssertFalse(state.display(event, scope).keptPrivate)
        }
    }

    @MainActor func testRetiredDenialsCannotRejectNewOwnerRetryOrScopeRoundTrip() {
        let repository = NSObject(), replacement = NSObject()
        let scope = RegimenDisplayScope(repository: ObjectIdentifier(repository), userId: "user", familyId: "family",
            selfMemberId: "self", generation: 1, unlocked: true, countsOnly: false)
        var changes: [RegimenDisplayScope] = [scope]
        var next = scope; next.repository = ObjectIdentifier(replacement); changes.append(next)
        next = scope; next.userId = "new-user"; changes.append(next)
        next = scope; next.familyId = "new-family"; changes.append(next)
        next = scope; next.selfMemberId = "new-self"; changes.append(next)
        next = scope; next.selfMemberId = nil; changes.append(next)
        next = scope; next.generation = 2; changes.append(next)
        next = scope; next.unlocked = false; changes.append(next)
        next = scope; next.countsOnly = true; changes.append(next)
        next = scope; next.refreshRevision = 1; changes.append(next)
        for status in [401, 403] {
            for next in changes {
                let state = RegimenEventDisplayState()
                let old = state.begin(scope)
                let request = state.begin(next)
                state.settle(next, request, .loaded([item])) { _ in XCTFail("Unexpected rejection"); return false }
                let before = state.display(event, next)
                state.settle(scope, old, .failed(httpError(status))) { _ in XCTFail("Stale denial"); return false }
                XCTAssertEqual(state.display(event, next), before)
                XCTAssertFalse(state.failed(next))
                let fresh = state.begin(scope)
                state.settle(scope, fresh, .loaded([item])) { _ in XCTFail("Unexpected rejection"); return false }
                state.settle(scope, old, .failed(httpError(status))) { _ in XCTFail("Round-trip denial"); return false }
                XCTAssertTrue(state.display(event, scope).keptPrivate)
                state.clear()
                state.settle(scope, fresh, .failed(httpError(status))) { _ in XCTFail("Unmounted denial"); return false }
                XCTAssertFalse(state.display(event, scope).keptPrivate)
            }
        }
    }

    @MainActor func testTransportAndServerFailuresPreserveRetryWithoutRejectingAuthorization() {
        let repository = NSObject()
        let scope = RegimenDisplayScope(repository: ObjectIdentifier(repository), userId: "user", familyId: "family",
            selfMemberId: "self", generation: 1, unlocked: true, countsOnly: false)
        for failure in [URLError(.notConnectedToInternet), httpError(503)] as [Error] {
            let state = RegimenEventDisplayState()
            let request = state.begin(scope)
            state.settle(scope, request, .failed(failure)) { _ in XCTFail("Transient failure rejected access"); return false }
            XCTAssertTrue(state.failed(scope))
            XCTAssertFalse(state.display(event, scope).keptPrivate)
            let retry = state.begin(scope)
            state.settle(scope, retry, .loaded([item])) { _ in XCTFail("Unexpected rejection"); return false }
            XCTAssertFalse(state.failed(scope))
            XCTAssertTrue(state.display(event, scope).keptPrivate)
        }
    }

    private func httpError(_ status: Int) -> ApiError {
        .http(status: status, body: #"{"detail":"unavailable"}"#, contentType: "application/json",
              requestId: nil, retryAfterSeconds: nil)
    }
}
