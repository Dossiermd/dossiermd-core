import XCTest
@testable import DossierMD

// TWIN: web/src/lib/familyDeparture.test.ts ↔ Android ui/FamilyDepartureCopyTest.kt,
// all on tests/fixtures/family_departure_v1.json.
final class FamilyDepartureCopyTests: XCTestCase {
    func testTheCopyMatchesTheSharedFixture() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "family_departure_v1", withExtension: "json"),
                                "family_departure_v1.json is missing from the test bundle")
        XCTAssertEqual(try JSONDecoder().decode([String: String].self, from: Data(contentsOf: url)), [
            "no_owner_warning": noOwnerWarning("{family}"),
            "no_owner_left": ErasureCopy.noOwnerLeft,
            "moved_out_title": MOVED_OUT_TITLE,
            "moved_out_body": MOVED_OUT_BODY,
            "move_out_unconfirmed_title": MOVE_OUT_UNCONFIRMED_TITLE,
            "move_out_unconfirmed": MOVE_OUT_UNCONFIRMED,
            "recovery_prompt_title": RECOVERY_PROMPT_TITLE,
            "recovery_prompt_body": RECOVERY_PROMPT_BODY,
            "recovery_prompt_action": RECOVERY_PROMPT_ACTION,
        ])
    }

    func testALostMoveOutAnswerIsNotCalledAFailure() {
        XCTAssertEqual(moveOutFailureMessage(URLError(.timedOut)), MOVE_OUT_UNCONFIRMED)
        XCTAssertEqual(moveOutFailureMessage(KnownOfflineError()), OFFLINE_WRITE_MESSAGE)
        XCTAssertEqual(moveOutFailureMessage(OpaqueAccount.Refusal(message: "Not sent")), "Not sent")
        XCTAssertEqual(moveOutFailureMessage(ApiError.http(status: 503, body: "{}")), MOVE_OUT_UNCONFIRMED)
        XCTAssertEqual(moveOutFailureMessage(ApiError.http(status: 403, body: #"{"detail":"no"}"#, contentType: "application/json")),
                       "You don't have permission to move this person out.")
    }

    func testOnlyTheActiveFamilyAsksItsOwnerForAPhrase() throws {
        let old = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u","email":"a@b.test","display_name":"A","units":[]}"#.utf8))
        XCTAssertEqual(old.recovery_phrase_needed, [], "an old snapshot asks for nothing")
        var me = old
        me.recovery_phrase_needed = ["fam-1"]
        XCTAssertTrue(showsRecoveryPhrasePrompt(Session(me: me, activeFamilyId: "fam-1", selfMemberId: nil)))
        XCTAssertFalse(showsRecoveryPhrasePrompt(Session(me: me, activeFamilyId: "fam-2", selfMemberId: nil)))
        XCTAssertFalse(showsRecoveryPhrasePrompt(Session(me: old, activeFamilyId: "fam-1", selfMemberId: nil)))
    }

    func testAnOwnerlessFamilyIsWarnedAboutAndAccepted() {
        let preview = ClosePreviewOut(erase: [], shared: [
            ClosePreviewShared(family_id: "shared", name: "Family", is_last_owner: false, left_without_owner: true, candidates: []),
        ])
        var state = CloseAccountChoices()
        let request = state.begin(preview, mode: "keep", password: "secret", totpCode: "")
        XCTAssertEqual(request?.shared_families?.first?.accept_no_owner, true)
        let refused = ApiError.http(status: 409, body: #"{"detail":"no_owner_left"}"#, contentType: "application/json")
        XCTAssertTrue(state.failed(refused))
        XCTAssertEqual(state.error, ErasureCopy.noOwnerLeft)
        XCTAssertEqual(leaveFamilyFailureMessage(refused), ErasureCopy.noOwnerLeft)
    }
}
