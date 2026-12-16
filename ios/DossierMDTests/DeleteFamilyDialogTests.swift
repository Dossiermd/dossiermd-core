import XCTest
@testable import DossierMD

/// Whole-family erasure client UI. No XCUITest harness here, so the pure
/// copy/gating functions `DeleteFamilyDialog`/`CloseAccountDialog` call are tested directly, plus a
/// source-wiring check for the parts a pure-function test can't reach (the local wipe on success,
/// the owner-only gate, the reactive password-required retry). TWIN: Android
/// `DeleteFamilyDialogTest.kt` / the `CloseAccountRedesignTest.kt` password-required cases.
final class DeleteFamilyDialogTests: XCTestCase {
    func testFactorRefusalsUseRequiredOrInvalidCopyWithoutRejectingSession() {
        for (detail, message) in [
            ("two-factor code is required", "Enter the 6-digit code from your app or a recovery code."),
            ("invalid two-factor code", "Invalid code. Try again."),
        ] {
            let failure = ApiError.http(status: 400, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertEqual(deleteFamilyFailureMessage(failure), message)
            XCTAssertFalse(outcomeUnknown(failure))
            XCTAssertFalse(OfflinePolicy.isSessionRejected(failure))
        }
    }

    private func preview(
        members: Int = 3, logins: Int = 1, records: Int = 20, documents: Int = 4, shares: Int = 2
    ) -> FamilyErasePreviewOut {
        FamilyErasePreviewOut(
            members: members, logins_affected: logins, records: records, documents: documents,
            shares_revoked: shares
        )
    }

    func testBodyCopyStatesTheCountsAndPluralizesOnePerson() {
        let copy = deleteFamilyBodyCopy(preview(members: 1, logins: 1, records: 20, documents: 4, shares: 2))
        XCTAssertTrue(copy.hasPrefix("This removes 1 person, 20 records, 4 documents and every share link (2)."))
        XCTAssertTrue(copy.hasSuffix("It cannot be undone, and support cannot recover it."))
    }

    func testBodyCopyPluralizesPeopleAndOmitsSharesWhenZero() {
        let copy = deleteFamilyBodyCopy(preview(members: 3, shares: 0))
        XCTAssertTrue(copy.contains("This removes 3 people, 20 records, 4 documents and every share link."))
        XCTAssertFalse(copy.contains("("))
    }

    func testBodyCopyMentionsOtherLoginsOnlyWhenMoreThanOne() {
        XCTAssertFalse(deleteFamilyBodyCopy(preview(logins: 1)).contains("other login"))
        XCTAssertTrue(deleteFamilyBodyCopy(preview(logins: 2)).contains("1 other login will lose access."))
        XCTAssertTrue(deleteFamilyBodyCopy(preview(logins: 3)).contains("2 other logins will lose access."))
    }

    func testConfirmEnabledRequiresTheTypedWordAndANonBlankPassword() {
        XCTAssertFalse(deleteFamilyConfirmEnabled(typed: "", password: "", busy: false))
        XCTAssertFalse(deleteFamilyConfirmEnabled(typed: "DELETE", password: "", busy: false))
        XCTAssertFalse(deleteFamilyConfirmEnabled(typed: "", password: "hunter2", busy: false))
        XCTAssertFalse(deleteFamilyConfirmEnabled(typed: "delete", password: "hunter2", busy: false))
        XCTAssertTrue(deleteFamilyConfirmEnabled(typed: "DELETE", password: "hunter2", busy: false))
        XCTAssertFalse(deleteFamilyConfirmEnabled(typed: "DELETE", password: "hunter2", busy: true))
    }

    // --- CloseAccountDialog's reactive password-required step ---

    func testCloseAccountNeedsPasswordMatchesOnlyTheExactRefusalShape() {
        XCTAssertTrue(closeAccountNeedsPassword(
            .http(status: 400, body: #"{"detail":"password_required"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        ))
        // Neither the status alone nor the detail alone is enough.
        XCTAssertFalse(closeAccountNeedsPassword(
            .http(status: 400, body: #"{"detail":"confirm mismatch"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        ))
        XCTAssertFalse(closeAccountNeedsPassword(
            .http(status: 403, body: #"{"detail":"password_required"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        ))
        XCTAssertFalse(closeAccountNeedsPassword(.http(status: 400, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)))
    }

    /// Dropping any of these compiles and brings its bug back: a hiccup after the server confirmed
    /// erasure reads as "did this fail?" (retry re-POSTs erase and 404s), the delete card leaks to a
    /// non-owner, or the confirm gate stops actually checking the typed word / password.
    func testTheScreensWireTheEraseCleanupAndOwnerGate() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let calls: [String: [String]] = [
            "AccountDialogs.swift": [
                "repo.wipeOfflineVault()",
                "WidgetRefresh.clear()",
                "try? await vm.adoptErasedFamilySession()",
                "closeAccountNeedsPassword(e)",
                "confirm: \"DELETE\"",
            ],
            "DataExportScreen.swift": [
                "if session.role == \"owner\"",
                "DeleteFamilyDialog(",
            ],
        ]
        for (name, needed) in calls {
            let source = try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
            for call in needed {
                XCTAssertTrue(source.contains(call), "\(name) no longer has `\(call)`")
            }
        }
    }
}
