import XCTest
@testable import DossierMD

// The server does not choose what a device shares: a prepare naming files other than the ones the
// person chose is refused before any file is read, anything is sealed or uploaded, or an activate
// is sent. TWIN: Android `OutwardSharesTest.kt` ↔ web `outwardSeal.test.ts` (same cases).
final class OutwardSharesTests: XCTestCase {
    private let b1 = "11111111-1111-4111-8111-111111111111"
    private let b2 = "22222222-2222-4222-8222-222222222222"
    private let d1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    private let d2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    private let link = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"

    private func prepared(blobs: [String], documents: [String]) -> OutwardPrepared {
        OutwardPrepared(purpose: "document", blob_id: blobs.first ?? b1, blob_ids: blobs, document_ids: documents,
                        as_of: "2026-12-05T10:00:00Z", expires_at: "2026-12-19T10:00:00Z", link_id: link)
    }

    /// Every network call fails the test: a refused prepare must send nothing after it.
    private func api() -> ApiService {
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { request in
            XCTFail("unexpected request \(request.httpMethod ?? "") \(request.url?.path ?? "")")
            return .init(status: 500, contentType: "application/json", body: "{}")
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        return ApiService(tokens: TokenStore(), session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
    }

    private func assertRefusedBeforeReading(_ answer: OutwardPrepared, chosen: OutwardScope, file: StaticString = #filePath, line: UInt = #line) async {
        defer { AuthStubURLProtocol.reset() }
        var reads = 0
        do {
            _ = try await OutwardShares.shareDocuments(
                api(), familyId: "family-1", scope: chosen, password: true,
                prepare: { answer },
                readFile: { _ in reads += 1; return OutwardShares.SealedFile(bytes: Data(), filename: nil, contentType: "text/plain") },
                origin: "https://app.example",
                onActivating: { XCTFail("activate reached", file: file, line: line) }
            )
            XCTFail("a mismatched prepare was sealed", file: file, line: line)
        } catch {
            XCTAssertEqual((error as? LocalWriteRefusal)?.message, OUTWARD_SCOPE_MISMATCH, file: file, line: line)
            XCTAssertFalse(mintOutcomeUnconfirmed(error), "a refusal before activate never latches", file: file, line: line)
        }
        XCTAssertEqual(reads, 0, "nothing read", file: file, line: line)
        XCTAssertTrue(AuthStubURLProtocol.requests.isEmpty, "nothing uploaded or activated", file: file, line: line)
    }

    func testAMismatchedDocumentIdIsRefusedBeforeAnythingIsRead() async {
        await assertRefusedBeforeReading(prepared(blobs: [b1], documents: [d2]), chosen: .document(documentId: d1))
    }

    func testAnExtraDocumentIdIsRefusedBeforeAnythingIsRead() async {
        await assertRefusedBeforeReading(prepared(blobs: [b1, b2], documents: [d1, d2]), chosen: .document(documentId: d1))
    }

    func testAMissingDocumentIdIsRefusedBeforeAnythingIsRead() async {
        await assertRefusedBeforeReading(prepared(blobs: [b1], documents: [d1]), chosen: .collection(documentIds: [d1, d2]))
    }

    func testADuplicateDocumentIdIsRefusedBeforeAnythingIsRead() async {
        await assertRefusedBeforeReading(prepared(blobs: [b1, b2], documents: [d1, d1]), chosen: .collection(documentIds: [d1, d2]))
    }

    func testAMatchingCollectionInAnotherOrderPasses() throws {
        XCTAssertNoThrow(try OutwardSeal.checkPreparedTargets(prepared(blobs: [b1, b2], documents: [d2, d1]), .collection(documentIds: [d1, d2])))
    }

    func testAPrepareForAnotherPersonOrPurposeIsRefused() {
        var other = prepared(blobs: [b1], documents: [d1])
        other.member_id = "99999999-9999-4999-8999-999999999999"
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(other, .document(documentId: d1, memberId: d2)))
        var wrongPurpose = prepared(blobs: [b1], documents: [d1])
        wrongPurpose.purpose = "report"
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(wrongPurpose, .document(documentId: d1)))
        var stray = prepared(blobs: [b1], documents: [d1])
        stray.grant_id = link
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(stray, .document(documentId: d1)))
    }

    func testAReportWiderThanTheReviewedSectionsIsRefused() {
        let p = OutwardPrepared(purpose: "report", member_id: d1, blob_id: b1, as_of: "t", expires_at: "t", link_id: link)
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(p, .reportLink(memberId: d1, sections: ["labs"]),
                                                      reportSections: ["labs", "documents"], hasReport: true))
        XCTAssertNoThrow(try OutwardSeal.checkPreparedTargets(p, .reportLink(memberId: d1, sections: ["labs", "profile"]),
                                                  reportSections: ["labs"], hasReport: true))
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(p, .reportLink(memberId: d2, sections: ["labs", "profile"]),
                                                      reportSections: ["labs"], hasReport: true))
    }

    func testAScheduleRunAndAnEmergencyCopyAreNotInterchangeable() {
        let run = OutwardPrepared(purpose: "schedule", schedule_id: d1, blob_id: b1, as_of: "t", expires_at: "t",
                                  run_id: link, wrapped_key: "AA")
        let emergency = OutwardPrepared(purpose: "emergency", grant_id: d2, blob_id: b1, as_of: "t", expires_at: "t",
                                        epoch: 1, wrapped_key: "AA")
        XCTAssertNoThrow(try OutwardSeal.checkPreparedTargets(run, .scheduleRun(scheduleId: d1), hasReport: true))
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(run, .scheduleRun(scheduleId: d2), hasReport: true))
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(run, .emergency(grantId: d2), hasReport: true))
        XCTAssertNoThrow(try OutwardSeal.checkPreparedTargets(emergency, .emergency(grantId: d2), hasReport: true))
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(emergency, .emergency(grantId: d1), hasReport: true))
        XCTAssertThrowsError(try OutwardSeal.checkPreparedTargets(emergency, .scheduleRun(scheduleId: d1), hasReport: true))
    }

    /// The collection list on screen is what is shared: a fresh read at Share that differs (a file
    /// added, removed or renamed) returns nil, so the dialog shows the new list and sends nothing.
    func testACollectionThatChangedSinceItWasShownNeedsAnotherConfirmation() {
        let shown = [SharedFile(id: d1, name: "a.dcm"), SharedFile(id: d2, name: "b.dcm")]
        XCTAssertEqual(sealedShareTargets(shown: shown, fresh: shown), [d1, d2])
        XCTAssertEqual(sealedShareTargets(shown: shown, fresh: [SharedFile(id: d1.uppercased(), name: "a.dcm"), shown[1]]), [d1, d2])
        XCTAssertNil(sealedShareTargets(shown: shown, fresh: shown + [SharedFile(id: b1, name: "c.dcm")]))
        XCTAssertNil(sealedShareTargets(shown: shown, fresh: [shown[0]]))
        XCTAssertNil(sealedShareTargets(shown: shown, fresh: [shown[0], SharedFile(id: d2, name: "renamed.dcm")]))
        XCTAssertNil(sealedShareTargets(shown: [], fresh: []))
        XCTAssertEqual(OutwardSharingCopy.COLLECTION_CHANGED, "The files in this study changed. Check the list and press Create link again.")
    }

    // Schedule keys are bound to their schedule: the server cannot move one schedule's key to
    // another, and there is no placeholder id a key could be wrapped for before the schedule exists.
    private let dk = Data(repeating: 7, count: 32)
    private let fam = "f0f0f0f0-0000-4000-8000-000000000000"
    private let scheduleA = "a0a0a0a0-0000-4000-8000-000000000000"
    private let scheduleB = "b0b0b0b0-0000-4000-8000-000000000000"
    private let salt = Data(repeating: 3, count: 16)

    func testAKeyWrappedForScheduleAIsRefusedForScheduleB() throws {
        let keys = try OutwardSeal.scheduleKeys(dk: dk, familyId: fam, scheduleId: scheduleA, password: "ABCD-EFGH-JKMN", salt: salt)
        let wrapped = try TnoCrypto.b64uDecode(keys.wrapped_schedule_key)
        XCTAssertEqual(try OutwardSeal.openScheduleKey(dk: dk, familyId: fam, scheduleId: scheduleA, wrapped: wrapped),
                       try OutwardSeal.passwordKeys("ABCD-EFGH-JKMN", salt: salt).pwRoot)
        XCTAssertThrowsError(try OutwardSeal.openScheduleKey(dk: dk, familyId: fam, scheduleId: scheduleB, wrapped: wrapped))
    }

    /// A schedule is created with NO keys: the create body has no `sealed_keys` member at all, so
    /// no key exists until the update binds one to the real id.
    func testAScheduleIsCreatedWithNoKeysAndNoPlaceholderId() throws {
        let body = try JSONEncoder().encode(ReportScheduleCreate(template_id: "t", recipient_email: "a@b.c",
                                                                 cadence: "monthly", shows_password: true))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertNil(object["sealed_keys"])
        XCTAssertEqual(Set(object.keys), ["template_id", "recipient_email", "cadence", "shows_password"])
    }

    // The contact's vault key must belong to another family and be an X-Wing key; a release must
    // name the connection's owner family.
    func testTheContactKeyOfThisFamilyItselfIsRefused() {
        let pub = TnoCrypto.b64uEncode(Data(repeating: 1, count: TnoCrypto.xwingPkLen))
        XCTAssertThrowsError(try OutwardSeal.contactPubVault(
            EmergencyContactKeyOut(family_id: fam.uppercased(), key_epoch: 1, pub_vault: pub), ownFamilyId: fam))
        XCTAssertThrowsError(try OutwardSeal.contactPubVault(
            EmergencyContactKeyOut(family_id: scheduleA, key_epoch: 1, pub_vault: TnoCrypto.b64uEncode(Data(count: 32))),
            ownFamilyId: fam))
        XCTAssertEqual(try OutwardSeal.contactPubVault(EmergencyContactKeyOut(family_id: scheduleA, key_epoch: 1, pub_vault: pub),
                                                       ownFamilyId: fam).count, TnoCrypto.xwingPkLen)
    }

    func testAReleaseNamingAnotherOwnerFamilyIsRefused() throws {
        let release = try JSONDecoder().decode(EmergencyReleaseOut.self,
                                               from: Data(#"{"request_id":"r","owner_family_id":"\#(scheduleA)"}"#.utf8))
        XCTAssertTrue(OutwardSeal.releaseOwnerMatches(release, ownerFamilyId: scheduleA.uppercased()))
        XCTAssertFalse(OutwardSeal.releaseOwnerMatches(release, ownerFamilyId: scheduleB))
        XCTAssertThrowsError(try OutwardShares.contactReleaseUrl(myFamilyId: fam, ownerFamilyId: scheduleB, grantId: "g",
                                                                 release: release, origin: "https://app.example"))
    }

    /// A recovery key this device has not pinned is refused before anything is wrapped or sent.
    func testAnUnpinnedRecoveryKeyIsRefusedBeforeTheGrantIsUpdated() async throws {
        defer { AuthStubURLProtocol.reset() }
        let pub = TnoCrypto.b64uEncode(Data(repeating: 1, count: TnoCrypto.xwingPkLen))
        let contactFamily = scheduleA
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if path.hasSuffix("/key") {
                return .init(status: 200, contentType: "application/json",
                             body: #"{"family_id":"\#(contactFamily)","key_epoch":1,"pub_vault":"\#(pub)"}"#)
            }
            if path.hasSuffix("auth/vault-epoch") {
                return .init(status: 200, contentType: "application/json", body: #"{"epoch":{},"pub_recovery":"\#(pub)"}"#)
            }
            XCTFail("unexpected request \(request.httpMethod ?? "") \(path)")
            return .init(status: 500, contentType: "application/json", body: "{}")
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: TokenStore(), session: URLSession(configuration: config),
                             baseURL: { URL(string: "http://unpinned.invalid/")! })
        let grant = try JSONDecoder().decode(BreakGlassGrantOut.self, from: Data(#"""
            {"id":"g","member_id":"m","connection_id":"c","delay_hours":24,"include_private":false,"link_expires_days":7,"active":true}
            """#.utf8))
        do {
            _ = try await OutwardShares.rekeyEmergencyGrant(api, familyId: fam, grant: grant,
                                                            owner: .init(userId: "u", email: "u@example.com"),
                                                            knownContactFamilyId: contactFamily,
                                                            submitted: OutwardShares.settings(of: grant),
                                                            shownContactKeySha256: OutwardSeal.contactKeySha256(Data(repeating: 1, count: TnoCrypto.xwingPkLen)))
            XCTFail("an unpinned recovery key was used")
        } catch {}
        XCTAssertFalse(AuthStubURLProtocol.requests.contains { $0.httpMethod == "PATCH" }, "no grant update sent")
    }

    // MARK: - Keys only against approved settings

    private let grantId = "c0c0c0c0-0000-4000-8000-000000000000"
    private let connectionId = "d0d0d0d0-0000-4000-8000-000000000000"
    private let memberId = "e0e0e0e0-0000-4000-8000-000000000000"
    private var contactPub: Data { Data(repeating: 1, count: TnoCrypto.xwingPkLen) }

    private func approvedSettings(delay: Int = 24, includePrivate: Bool = false, member: String? = nil) -> OutwardSeal.GrantSettings {
        OutwardSeal.GrantSettings(grantId: grantId, connectionId: connectionId, memberId: member ?? memberId,
                                  delayHours: delay, includePrivate: includePrivate)
    }

    private func approval(key: Data? = nil, contactFamily: String? = nil, seq: Int = 1) -> OutwardSeal.EmergencyApproval {
        OutwardSeal.EmergencyApproval(seq: seq, grantId: grantId, connectionId: connectionId, contactFamilyId: contactFamily ?? scheduleA,
                                      contactKeySha256: OutwardSeal.contactKeySha256(key ?? contactPub),
                                      memberId: memberId, delayHours: 24, includePrivate: false)
    }

    private func check(_ approval: OutwardSeal.EmergencyApproval?, grant: OutwardSeal.GrantSettings? = nil,
                       contactFamily: String? = nil, known: String? = nil, pub: Data? = nil, remembered: Int = 0) -> Bool {
        OutwardSeal.checkEmergencyApproval(familyId: fam, knownContactFamilyId: known ?? scheduleA,
                                           contactFamilyId: contactFamily ?? scheduleA, contactPubVault: pub ?? contactPub,
                                           grant: grant ?? approvedSettings(), approval: approval, rememberedSeq: remembered)
    }

    /// An approval older than the one this device has sealed or accepted is a replay.
    func testAnApprovalOlderThanTheRememberedSeqMakesNoKeys() {
        XCTAssertFalse(check(approval(seq: 2), remembered: 3))
        XCTAssertTrue(check(approval(seq: 3), remembered: 3), "the same approval again is fine")
        XCTAssertTrue(check(approval(seq: 4), remembered: 3))
    }

    /// The remembered seq is per signed-in user and grant, only ever rises, and goes at sign-out.
    func testTheRememberedSeqRisesPerUserAndGrantAndIsClearedWithLocalState() {
        EmergencyApprovalSeqs.clear()
        defer { EmergencyApprovalSeqs.clear() }
        XCTAssertEqual(EmergencyApprovalSeqs.remembered(userId: "u", grantId: grantId), 0)
        EmergencyApprovalSeqs.remember(userId: "u", grantId: grantId, seq: 3)
        EmergencyApprovalSeqs.remember(userId: "u", grantId: grantId, seq: 2)
        XCTAssertEqual(EmergencyApprovalSeqs.remembered(userId: "U", grantId: grantId.uppercased()), 3, "never lowered; ids without case")
        XCTAssertEqual(EmergencyApprovalSeqs.remembered(userId: "other", grantId: grantId), 0)
        XCTAssertEqual(EmergencyApprovalSeqs.remembered(userId: "u", grantId: d2), 0)
        LocalPHI.clearAll()
        XCTAssertEqual(EmergencyApprovalSeqs.remembered(userId: "u", grantId: grantId), 0, "cleared with the session's local state")
    }

    /// The remembered key epoch rises per user and grant and goes at sign-out, like the seq.
    func testTheRememberedEpochRisesPerUserAndGrantAndIsClearedWithLocalState() {
        EmergencyApprovalSeqs.clear()
        defer { EmergencyApprovalSeqs.clear() }
        XCTAssertEqual(EmergencyApprovalSeqs.rememberedEpoch(userId: "u", grantId: grantId), 0)
        EmergencyApprovalSeqs.rememberEpoch(userId: "u", grantId: grantId, epoch: 5)
        EmergencyApprovalSeqs.rememberEpoch(userId: "u", grantId: grantId, epoch: 4)
        XCTAssertEqual(EmergencyApprovalSeqs.rememberedEpoch(userId: "U", grantId: grantId.uppercased()), 5, "never lowered")
        XCTAssertEqual(EmergencyApprovalSeqs.rememberedEpoch(userId: "other", grantId: grantId), 0)
        XCTAssertEqual(EmergencyApprovalSeqs.remembered(userId: "u", grantId: grantId), 0, "the epoch is not the seq")
        LocalPHI.clearAll()
        XCTAssertEqual(EmergencyApprovalSeqs.rememberedEpoch(userId: "u", grantId: grantId), 0)
    }

    /// A snapshot prepare at an epoch older than this device has keyed or accepted seals nothing:
    /// the server may have kept that epoch's wrapped key, one a contact may already hold.
    func testASnapshotPrepareBelowTheRememberedEpochSealsNothing() async throws {
        EmergencyApprovalSeqs.clear()
        defer { EmergencyApprovalSeqs.clear(); AuthStubURLProtocol.reset() }
        EmergencyApprovalSeqs.rememberEpoch(userId: "u", grantId: grantId, epoch: 5)
        let prepare = #"{"purpose":"emergency","grant_id":"\#(grantId)","epoch":4,"wrapped_key":"AQID","blob_id":"\#(b1)","blob_ids":["\#(b1)"],"document_ids":[],"as_of":"2026-12-05T10:00:00Z","expires_at":"2027-01-01T00:00:00Z","report":{"member_name":"Alex","sections":[]}}"#
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if path.hasSuffix("/snapshot/prepare") {
                return .init(status: 200, contentType: "application/json", body: prepare)
            }
            XCTFail("unexpected request \(request.httpMethod ?? "") \(path)")
            return .init(status: 500, contentType: "application/json", body: "{}")
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: TokenStore(), session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        do {
            try await OutwardShares.refreshEmergencySnapshot(api, familyId: fam, grantId: grantId, userId: "u")
            XCTFail("sealed under an epoch older than this device has seen")
        } catch {
            XCTAssertEqual((error as? OutwardShares.EmergencyReviewRequired)?.reason, "stale_epoch", "\(error)")
        }
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 1, "nothing uploaded or activated")
        XCTAssertEqual(EmergencyApprovalSeqs.rememberedEpoch(userId: "u", grantId: grantId), 5)
    }

    /// A released link or sealed block is sent once: a later read that no longer carries it keeps
    /// it, and a request no longer released drops it. TWIN: Android `keepReleases`.
    func testAReleasedCopySurvivesALaterReadThatNoLongerCarriesIt() throws {
        func req(_ id: String, _ status: String, url: String? = nil, emergency: String? = nil) throws -> BreakGlassRequestOut {
            let extra = (url.map { #","url":"\#($0)""# } ?? "") + (emergency.map { #","emergency":\#($0)"# } ?? "")
            let json = #"{"id":"\#(id)","grant_id":"g","member_id":"m-\#(id)","status":"\#(status)","veto_deadline":"2026-12-06T00:00:00Z","created_at":"2026-12-05T00:00:00Z"\#(extra)}"#
            return try JSONDecoder().decode(BreakGlassRequestOut.self, from: Data(json.utf8))
        }
        let kept = KeptReleases()
        let sealed = #"{"request_id":"r1","owner_family_id":"fam","epoch":2,"wrapped_share_a":"AA","wrapped_share_b_release":"BB"}"#
        _ = keepReleases(kept, [try req("r1", "released", emergency: sealed), try req("r2", "released", url: "https://x/report#token=t")])
        let later = keepReleases(kept, [try req("r1", "released"), try req("r2", "released"), try req("r3", "pending")])
        XCTAssertEqual(later[0].emergency?.epoch, 2)
        XCTAssertEqual(later[1].url, "https://x/report#token=t")
        XCTAssertNil(later[2].emergency)
        let after = keepReleases(kept, [try req("r1", "cancelled"), try req("r2", "released")])
        XCTAssertNil(after[0].emergency)
        XCTAssertEqual(Set(kept.byId.keys), ["r2"])
    }

    /// A grant saved but whose copy failed says `EMERGENCY_COPY_NOT_PREPARED`, never a plain
    /// success; a settings mismatch keeps its own refusal. TWIN: Android `emergencyCopyNotice`.
    @MainActor
    func testASavedGrantWhoseCopyFailsSaysNotPrepared() async throws {
        let ok = try await emergencyCopyNotice {}
        XCTAssertNil(ok)
        let lost = try await emergencyCopyNotice { throw URLError(.timedOut) }
        XCTAssertEqual(lost, OutwardSharingCopy.EMERGENCY_COPY_NOT_PREPARED)
        let stale = try await emergencyCopyNotice { throw OutwardShares.EmergencyReviewRequired(reason: OutwardShares.staleEpoch) }
        XCTAssertEqual(stale, OutwardSharingCopy.EMERGENCY_COPY_NOT_PREPARED)
        do {
            _ = try await emergencyCopyNotice { throw LocalWriteRefusal(message: OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH) }
            XCTFail("a mismatch was swallowed")
        } catch {
            XCTAssertEqual((error as? LocalWriteRefusal)?.message, OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH)
        }
    }

    /// `can_set_keys` is read-only and absent reads as false (an older server).
    func testCanSetKeysDefaultsToFalse() throws {
        XCTAssertFalse(try grantJson().can_set_keys)
        XCTAssertTrue(try grantJson(canSetKeys: true).can_set_keys)
    }

    /// The key shown is the key used: a human save whose fetched contact key is not
    /// the one the form showed (or with none shown) seals nothing and sends nothing past the read.
    func testAHumanSaveForAKeyOtherThanTheOneShownSealsNothing() async throws {
        defer { AuthStubURLProtocol.reset() }
        for shown in [Optional(OutwardSeal.contactKeySha256(Data(repeating: 9, count: TnoCrypto.xwingPkLen))), nil] {
            let api = contactOnlyApi(family: scheduleA)
            do {
                _ = try await OutwardShares.rekeyEmergencyGrant(api, familyId: fam, grant: try grantJson(), owner: .init(userId: "u", email: "u@e.x"),
                                                                knownContactFamilyId: scheduleA, submitted: approvedSettings(),
                                                                shownContactKeySha256: shown)
                XCTFail("keys made for a key nobody was shown")
            } catch {
                XCTAssertEqual((error as? LocalWriteRefusal)?.message, OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH)
            }
            XCTAssertEqual(AuthStubURLProtocol.requests.map { $0.url?.path ?? "" }.filter { !$0.hasSuffix("/key") }, [],
                           "only the one contact-key read")
            XCTAssertLessThanOrEqual(AuthStubURLProtocol.requests.count, 1, "never refetched")
        }
    }

    func testMatchingApprovedSettingsPass() {
        XCTAssertTrue(check(approval()))
        XCTAssertTrue(check(approval(), contactFamily: scheduleA.uppercased()), "ids compare without case")
    }

    func testASwappedContactKeyMakesNoKeys() {
        XCTAssertFalse(check(approval(), pub: Data(repeating: 9, count: TnoCrypto.xwingPkLen)))
    }

    func testAChangedDelayPrivateScopeOrPersonMakesNoKeys() {
        XCTAssertFalse(check(approval(), grant: approvedSettings(delay: 1)))
        XCTAssertFalse(check(approval(), grant: approvedSettings(includePrivate: true)))
        XCTAssertFalse(check(approval(), grant: approvedSettings(member: d1)))
        XCTAssertFalse(check(approval(), grant: OutwardSeal.GrantSettings(grantId: grantId, connectionId: d2, memberId: memberId,
                                                                           delayHours: 24, includePrivate: false)))
        XCTAssertFalse(check(approval(), grant: OutwardSeal.GrantSettings(grantId: d2, connectionId: connectionId, memberId: memberId,
                                                                           delayHours: 24, includePrivate: false)))
    }

    func testAMissingApprovalMakesNoKeys() {
        XCTAssertFalse(check(nil))
    }

    func testAContactKeyNamingThisFamilyOrAnotherFamilyMakesNoKeys() {
        // The answer names this family: refused even when the "known" family is (wrongly) this one.
        XCTAssertFalse(check(approval(contactFamily: fam), contactFamily: fam, known: fam))
        // The answer names a family other than the connection's other family as this device knows it.
        XCTAssertFalse(check(approval(contactFamily: scheduleB), contactFamily: scheduleB))
        XCTAssertFalse(OutwardSeal.checkEmergencyApproval(familyId: fam, knownContactFamilyId: nil, contactFamilyId: scheduleA,
                                                          contactPubVault: contactPub, grant: approvedSettings(), approval: approval()))
    }

    func testTheContactSafetyCodeShowsOnlyForTheKnownOtherFamily() {
        let pub = TnoCrypto.b64uEncode(contactPub)
        let contact = EmergencyContactKeyOut(family_id: scheduleA, key_epoch: 1, pub_vault: pub)
        XCTAssertEqual(OutwardShares.contactSafetyCode(contact, familyId: fam, knownContactFamilyId: scheduleA),
                       OutwardSeal.safetyCode(familyId: scheduleA, pubVault: contactPub))
        XCTAssertNil(OutwardShares.contactSafetyCode(contact, familyId: fam, knownContactFamilyId: scheduleB))
        XCTAssertNil(OutwardShares.contactSafetyCode(EmergencyContactKeyOut(family_id: fam, key_epoch: 1, pub_vault: pub),
                                                     familyId: fam, knownContactFamilyId: fam))
    }

    private func grantJson(delay: Int = 24, approval: String? = nil, canSetKeys: Bool? = nil) throws -> BreakGlassGrantOut {
        let sealed = (approval.map { #","sealed_approval":"\#($0)""# } ?? "") + (canSetKeys.map { #","can_set_keys":\#($0)"# } ?? "")
        return try JSONDecoder().decode(BreakGlassGrantOut.self, from: Data(#"""
            {"id":"\#(grantId)","member_id":"\#(memberId)","connection_id":"\#(connectionId)","delay_hours":\#(delay),"include_private":false,"link_expires_days":7,"active":true,"rekey_required":true,"key_epoch":1\#(sealed)}
            """#.utf8))
    }

    /// Answers the contact-key read only; anything else fails the test.
    private func contactOnlyApi(family: String) -> ApiService {
        let pub = TnoCrypto.b64uEncode(contactPub)
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if path.hasSuffix("/key") {
                return .init(status: 200, contentType: "application/json",
                             body: #"{"family_id":"\#(family)","key_epoch":1,"pub_vault":"\#(pub)"}"#)
            }
            XCTFail("unexpected request \(request.httpMethod ?? "") \(path)")
            return .init(status: 500, contentType: "application/json", body: "{}")
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        return ApiService(tokens: TokenStore(), session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
    }

    /// A human save whose returned grant differs from what the person submitted seals nothing and
    /// sends nothing — not even the contact-key read.
    func testAHumanSaveWhoseGrantDiffersFromTheFormSealsNothing() async throws {
        defer { AuthStubURLProtocol.reset() }
        let api = contactOnlyApi(family: scheduleA)
        let returned = try grantJson(delay: 1) // the person asked for 24 hours
        do {
            _ = try await OutwardShares.rekeyEmergencyGrant(api, familyId: fam, grant: returned, owner: .init(userId: "u", email: "u@e.x"),
                                                            knownContactFamilyId: scheduleA, submitted: approvedSettings())
            XCTFail("keys made for settings nobody submitted")
        } catch {
            XCTAssertEqual((error as? LocalWriteRefusal)?.message, OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH)
        }
        XCTAssertTrue(AuthStubURLProtocol.requests.isEmpty, "nothing read or sent")
    }

    /// The automatic pass makes no keys for a grant with no stored approval: it reads the contact
    /// key and stops — no recovery-key read, no update.
    func testTheAutomaticPassMakesNoKeysWithoutAnApproval() async throws {
        defer { AuthStubURLProtocol.reset() }
        let api = contactOnlyApi(family: scheduleA)
        do {
            _ = try await OutwardShares.rekeyEmergencyGrant(api, familyId: fam, grant: try grantJson(), owner: .init(userId: "u", email: "u@e.x"),
                                                            knownContactFamilyId: scheduleA)
            XCTFail("keys made without an approval")
        } catch {
            XCTAssertTrue(error is OutwardShares.EmergencyReviewRequired, "\(error)")
        }
        XCTAssertFalse(AuthStubURLProtocol.requests.contains { $0.httpMethod == "PATCH" })
        XCTAssertTrue(OutwardShares.needsReview(try grantJson(), familyId: fam, contact: nil, knownContactFamilyId: scheduleA, userId: nil))
    }

    /// An approval this device cannot open (sealed under a key it does not hold, or garbage) is
    /// the same as none.
    func testTheAutomaticPassMakesNoKeysForAnUnopenableApproval() async throws {
        defer { AuthStubURLProtocol.reset() }
        let api = contactOnlyApi(family: scheduleA)
        let foreign = try OutwardSeal.sealEmergencyApproval(dk: Data(repeating: 5, count: 32), slot: OutwardSeal.slotStandard,
                                                            familyId: fam, approval: approval())
        let grant = try grantJson(approval: TnoCrypto.b64uEncode(foreign))
        do {
            _ = try await OutwardShares.rekeyEmergencyGrant(api, familyId: fam, grant: grant, owner: .init(userId: "u", email: "u@e.x"),
                                                            knownContactFamilyId: scheduleA)
            XCTFail("keys made against an approval that does not open")
        } catch {
            XCTAssertTrue(error is OutwardShares.EmergencyReviewRequired, "\(error)")
        }
        XCTAssertFalse(AuthStubURLProtocol.requests.contains { $0.httpMethod == "PATCH" })
    }

    /// The contact key read names THIS family: refused before any key is made, in both modes.
    func testAnOwnFamilyContactKeyIsRefusedInBothModes() async throws {
        defer { AuthStubURLProtocol.reset() }
        for submitted in [Optional(approvedSettings()), nil] {
            let api = contactOnlyApi(family: fam)
            do {
                _ = try await OutwardShares.rekeyEmergencyGrant(api, familyId: fam, grant: try grantJson(), owner: .init(userId: "u", email: "u@e.x"),
                                                                knownContactFamilyId: scheduleA, submitted: submitted,
                                                                shownContactKeySha256: OutwardSeal.contactKeySha256(contactPub))
                XCTFail("own-family key used")
            } catch {
                XCTAssertEqual((error as? LocalWriteRefusal)?.message, OUTWARD_SCOPE_MISMATCH)
            }
            XCTAssertFalse(AuthStubURLProtocol.requests.contains { $0.httpMethod == "PATCH" })
        }
    }

    /// Every key epoch carries its approval on the wire (`EmergencyKeys.approval`, required).
    func testEmergencyKeysCarryTheApproval() throws {
        let body = try JSONEncoder().encode(EmergencyKeys(epoch: 2, wrapped_share_a: "a", wrapped_share_b: "b",
                                                          wrapped_emergency_key: "k", approval: "p"))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(object["approval"] as? String, "p")
        let grant = try grantJson(approval: "AQID")
        XCTAssertEqual(grant.sealed_approval, "AQID")
        XCTAssertNil(try grantJson().sealed_approval)
    }

    func testAFileIsReadWithItsLocationRemovedBeforeItIsSealed() async throws {
        defer { AuthStubURLProtocol.reset() }
        let client = api()
        AuthStubURLProtocol.respond { [d1] request in
            request.url?.path.hasSuffix("/content") == true
                ? .init(status: 200, contentType: "image/jpeg", body: "cleaned")
                : .init(status: 200, contentType: "application/json",
                        body: #"{"id":"\#(d1)","member_id":"m","filename":"photo.jpg","content_type":"image/jpeg","document_type":"other","scan_status":"clean"}"#)
        }
        let file = try await OutwardShares.readDocument(client, familyId: "family-1", documentId: d1)
        XCTAssertEqual(file.bytes, Data("cleaned".utf8))
        let read = AuthStubURLProtocol.requests.compactMap(\.url).filter { $0.path.hasSuffix("/content") }
        XCTAssertEqual(read.map(\.query), ["for_sharing=true"])
        // Cleaning can take longer than an ordinary read may wait for its first byte.
        XCTAssertEqual(AuthStubURLProtocol.requests.last?.timeoutInterval, OfflinePolicy.longRequestDeadline)
    }

    @MainActor func testABusyPhotoCleanerSaysWhenToRetry() {
        let response = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: 503, httpVersion: nil,
                                       headerFields: ["Content-Type": "application/json", "Retry-After": "5"])!
        let busy = authHTTPError(response, Data(#"{"detail":{"code":"parser_busy","message":"Busy."}}"#.utf8), nowEpochSeconds: 100)
        let retries = AuthRetryState()
        XCTAssertFalse(retries.record("share", OutwardShares.NotActivated(underlying: busy), now: 100), "the wrapper hides the wait")
        XCTAssertTrue(retries.record("share", OutwardShares.userFacing(OutwardShares.NotActivated(underlying: busy)), now: 100))
        XCTAssertEqual((OutwardShares.userFacing(URLError(.timedOut)) as? URLError)?.code, .timedOut)
    }

    func testANotActivatedFailureNeverLatches() {
        XCTAssertFalse(mintOutcomeUnconfirmed(OutwardShares.NotActivated(underlying: URLError(.timedOut))))
        XCTAssertTrue(mintOutcomeUnconfirmed(URLError(.timedOut)))
    }
}
