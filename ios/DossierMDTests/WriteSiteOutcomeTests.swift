import XCTest
@testable import DossierMD

/// The screen-level half of the bad-network rules: what a failed write says when
/// its answer was lost, whose session a password change's new pair lands in, the key a resolve
/// retry carries and when one may start, the journal's save gate, and tripwires that the
/// quick-log screens go through the repository's offline-capturable wrappers and that the
/// screens still call these helpers.
///
/// Xcode-only like the rest of DossierMDTests. The TokenStore cases use the real store, as
/// ChangePasswordTests does.
final class WriteSiteOutcomeTests: XCTestCase {
    private let tokens = TokenStore()
    private let oldPair = TokenPair(access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer")
    /// What a password change answers: a pair minted with the bumped `token_version`.
    private let changedPair = TokenPair(access_token: "pw-access", refresh_token: "pw-refresh", token_type: "bearer")

    override func setUp() {
        tokens.clear()
    }

    override func tearDown() {
        tokens.clear()
    }

    private static func json(_ status: Int, _ detail: String = "refused") -> ApiError {
        .http(status: status, body: #"{"detail":"\#(detail)"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
    }

    /// Something in front of DossierMD: a captive portal, a WAF, a proxy or load balancer.
    private static func html(_ status: Int) -> ApiError {
        .http(status: status, body: "<html>blocked</html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)
    }

    /// A 2xx that was not DossierMD's body (a proxy auth gate's 200 sign-in page).
    private static let notTheBody = DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "html 200"))

    // MARK: - Lost answers

    func testOnlyDossierMDsOwn4xxIsARefusalUpFront() {
        XCTAssertFalse(outcomeUnknown(Self.json(403, "current password is incorrect")))
        XCTAssertFalse(outcomeUnknown(Self.json(422)))
        XCTAssertFalse(outcomeUnknown(Self.json(429)))
        XCTAssertTrue(outcomeUnknown(URLError(.timedOut)))
        XCTAssertTrue(outcomeUnknown(URLError(.networkConnectionLost)))
        XCTAssertTrue(outcomeUnknown(Self.json(500)))
        XCTAssertTrue(outcomeUnknown(Self.html(502)))
        XCTAssertTrue(outcomeUnknown(Self.html(403)), "an appliance's 403 never reached DossierMD")
        XCTAssertTrue(outcomeUnknown(Self.notTheBody))
        XCTAssertTrue(outcomeUnknown(CancellationError()))
    }

    /// The change commits before it answers, so a lost answer may have changed the password. Saying
    /// "check your current one" sent people back to a password the server had already retired.
    func testALostPasswordChangeAnswerNeverBlamesTheCurrentPassword() {
        let lost: [Error] = [URLError(.timedOut), URLError(.notConnectedToInternet), Self.json(503), Self.html(403), Self.notTheBody]
        for error in lost {
            let message = changePasswordFailureMessage(error)
            XCTAssertFalse(message.contains("check your current one"), "\(error)")
            XCTAssertTrue(message.contains("sign in with your new password"), "\(error)")
        }
    }

    func testAWrongCurrentPasswordStillSaysSo() {
        XCTAssertEqual(
            "Couldn't change password — check your current one.",
            changePasswordFailureMessage(Self.json(403, "current password is incorrect"))
        )
    }

    // TWIN: Android ChangePasswordSessionTest.aRateLimitedPasswordChangeShowsTheServerDetail.
    func testARateLimitedPasswordChangeShowsTheServerDetail() {
        let detail = "Too many attempts. Please wait a moment and try again."
        let error = Self.json(429, detail)
        XCTAssertEqual("Too many attempts. Try again in 1 minute.", changePasswordFailureMessage(error))
        XCTAssertFalse(outcomeUnknown(error))
    }

    /// The reissue voids the old phrase and commits before answering with the only copy of the new
    /// one, so a lost answer may have left the user with no working phrase. That is the sticky
    /// notice's to say; the attempt itself has no refusal to report.
    func testALostReissueAnswerSaysTheOldPhraseMayBeDead() {
        XCTAssertTrue(REISSUE_UNCONFIRMED_NOTICE.contains("previous recovery phrase may no longer work"))
        XCTAssertTrue(REISSUE_UNCONFIRMED_NOTICE.contains("Check your recovery phrase"))
        XCTAssertFalse(REISSUE_UNCONFIRMED_NOTICE.contains("check your password"))
        let lost: [Error] = [URLError(.timedOut), Self.json(502), Self.html(403), Self.notTheBody]
        for error in lost {
            XCTAssertEqual(["fam-1"], reissueUnconfirmed([], familyId: "fam-1", failure: error), "\(error)")
            XCTAssertNil(reissueFailureMessage(error), "\(error) is not a refusal")
        }
    }

    func testARefusedReissueStillSaysWhy() {
        XCTAssertEqual("Couldn't reissue — check your password.", reissueFailureMessage(Self.json(403, "invalid password")))
        XCTAssertEqual("Too many attempts. Try again in 1 minute.", reissueFailureMessage(Self.json(429)))
        XCTAssertEqual([], reissueUnconfirmed([], familyId: "fam-1", failure: Self.json(403, "invalid password")))
    }

    /// Twin of the web RecoveryPhraseCard `unconfirmed`: a retry refused with a mistyped password (or
    /// a 429) is only the RETRY being refused. Replacing the notice with "check your password" had
    /// the user cancel believing nothing changed, while the old phrase was already void.
    func testALostReissueStaysSaidUntilAReissueForThatUnitLands() {
        var unconfirmed = reissueUnconfirmed([], familyId: "fam-1", failure: URLError(.timedOut))
        unconfirmed = reissueUnconfirmed(unconfirmed, familyId: "fam-1", failure: Self.json(403, "invalid password"))
        XCTAssertEqual(["fam-1"], unconfirmed)
        unconfirmed = reissueUnconfirmed(unconfirmed, familyId: "fam-1", failure: Self.json(429))
        XCTAssertEqual(["fam-1"], unconfirmed)
        // Another unit's reissue landing says nothing about this unit's phrase.
        unconfirmed = reissueUnconfirmed(unconfirmed, familyId: "fam-2", failure: nil)
        XCTAssertEqual(["fam-1"], unconfirmed)
        unconfirmed = reissueUnconfirmed(unconfirmed, familyId: "fam-1", failure: nil)
        XCTAssertEqual([], unconfirmed)
    }

    // MARK: - The password change's pair

    func testThePasswordChangePairReplacesTheSessionThatSentIt() async throws {
        try! tokens.save(oldPair)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)

        let publication1 = try await tokens.publishCredentialPair(before: owner, pair: changedPair)

        XCTAssertTrue(publication1)

        XCTAssertEqual("pw-access", tokens.accessToken())
        XCTAssertEqual("pw-refresh", tokens.refreshToken())
        // Same session generation: a request still in flight under the old token that 401s retries
        // with this one (ApiService.refreshTokens), instead of surfacing the 401.
        XCTAssertEqual("pw-access", tokens.accessForOwner(owner))
    }

    /// A refresh that rotated the pair while the change was on the wire minted it under the old
    /// `token_version`: that pair is already dead, so it is the one to replace.
    func testARefreshThatRotatedThePairMeanwhileIsOverwritten() async throws {
        try! tokens.save(oldPair)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        let publication2 = try await tokens.saveRefreshed(owner, TokenPair(access_token: "rotated-access", refresh_token: "rotated-refresh", token_type: "bearer"))

        XCTAssertTrue(publication2)

        let publication3 = try await tokens.publishCredentialPair(before: owner, pair: changedPair)

        XCTAssertTrue(publication3)

        XCTAssertEqual("pw-access", tokens.accessToken())
        XCTAssertEqual("pw-refresh", tokens.refreshToken())
    }

    func testASignOutDuringTheChangeKeepsThePairOut() async throws {
        try! tokens.save(oldPair)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        tokens.clear()

        let publication4 = try await tokens.publishCredentialPair(before: owner, pair: changedPair)

        XCTAssertFalse(publication4)

        XCTAssertNil(tokens.accessToken())
        XCTAssertNil(tokens.refreshToken())
    }

    func testAnotherSignInDuringTheChangeKeepsThePairOut() async throws {
        try! tokens.save(oldPair)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        try! tokens.save(TokenPair(access_token: "other-access", refresh_token: "other-refresh", token_type: "bearer"))

        let publication5 = try await tokens.publishCredentialPair(before: owner, pair: changedPair)

        XCTAssertFalse(publication5)

        XCTAssertEqual("other-access", tokens.accessToken())
        XCTAssertEqual("other-refresh", tokens.refreshToken())
    }

    /// Locking starts a new session generation; the pair must not be written in behind it.
    func testALockDuringTheChangeKeepsThePairOut() async throws {
        try! tokens.save(oldPair)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        tokens.clearMemory()

        let publication6 = try await tokens.publishCredentialPair(before: owner, pair: changedPair)

        XCTAssertFalse(publication6)

        XCTAssertEqual("old-refresh", tokens.refreshToken())
    }

    /// With no session when the change started there is nowhere to seal the change ID: the repository
    /// sends nothing and saves nothing.
    func testNoSessionWhenTheChangeStartedSendsAndSavesNothing() async throws {
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        AuthStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json",
                  body: #"{"access_token":"pw-access","refresh_token":"pw-refresh","token_type":"bearer"}"#)
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let repo = DossierMDRepository(api: api, tokens: tokens)

        do {
            try await repo.changePasswordForTest()
            XCTFail("a password change was sent with no session to seal its ID in")
        } catch let error as URLError {
            XCTAssertEqual(.userAuthenticationRequired, error.code)
        }

        XCTAssertEqual(0, AuthStubURLProtocol.count(pathSuffix: CHANGE_PASSWORD_PATH))
        XCTAssertNil(tokens.refreshToken())
        XCTAssertNil(tokens.accessToken())
    }

    // MARK: - Resolve retries

    func testAResolveRetryFromTheSameSheetCarriesTheSameKey() {
        let first = resolveKeyFor("event-1", held: nil)

        XCTAssertEqual(first, resolveKeyFor("event-1", held: first))
        // The server's key shape; an invalid key fails open (no replay protection at all).
        XCTAssertNotNil(first.key.range(of: "^[A-Za-z0-9_-]{8,64}$", options: .regularExpression))
    }

    func testEachSheetAndEachEventGetsItsOwnKey() {
        let first = resolveKeyFor("event-1", held: nil)
        let other = resolveKeyFor("event-2", held: first)

        XCTAssertEqual("event-2", other.eventId)
        XCTAssertNotEqual(first.key, other.key)
        // A closed sheet drops its key (held == nil); the next open of the same event is a new resolve.
        XCTAssertNotEqual(first.key, resolveKeyFor("event-1", held: nil).key)
    }

    /// Twin of Android's screen-wide `mutating` gate. A per-key check let a close-and-reopen of the
    /// same stale row mint a fresh key while the first resolve was still unanswered; on a living
    /// reminder the first had already rolled to the next day, so the second logged a phantom dose.
    func testNoSecondResolveWhileOneIsOnTheWire() throws {
        let first = try XCTUnwrap(beginResolve("event-1", held: nil, inFlight: nil))

        XCTAssertNil(beginResolve("event-1", held: first, inFlight: first.key), "a second tap in the same sheet")
        XCTAssertNil(beginResolve("event-1", held: nil, inFlight: first.key), "the sheet was closed and reopened")
        XCTAssertNil(beginResolve("event-2", held: nil, inFlight: first.key), "another event's sheet")
        // Settled (failed): a retry from the same sheet replays the same key.
        XCTAssertEqual(first, beginResolve("event-1", held: first, inFlight: nil))
    }

    // MARK: - Archive / backup downloads

    func testABuildThatGotNoAnswerPointsEditorsAtTheBackgroundRoute() {
        let archive = syncBuildFailureMessage(URLError(.timedOut), "archive", canPrepare: true, passphraseSet: false)
        XCTAssertTrue(archive.hasPrefix("Could not build the archive."))
        XCTAssertTrue(archive.contains("use \u{201C}Prepare archive\u{201D}"))
        let backup = syncBuildFailureMessage(Self.html(504), "backup", canPrepare: true, passphraseSet: false)
        XCTAssertTrue(backup.contains("use \u{201C}Prepare backup\u{201D}"))
    }

    /// The background build takes no passphrase (`ExportRequest` is `{kind}` only): it is a plain ZIP
    /// of everyone's decrypted records. Sending someone who asked for an encrypted archive there
    /// without saying so left them holding an unprotected copy they believed was protected.
    func testAPassphraseArchiveIsNeverSentToTheUnprotectedRouteUnwarned() {
        let message = syncBuildFailureMessage(URLError(.timedOut), "archive", canPrepare: true, passphraseSet: true)
        XCTAssertTrue(message.hasPrefix("Could not build the archive."))
        XCTAssertFalse(message.contains("use \u{201C}Prepare archive\u{201D}"))
        XCTAssertTrue(message.contains("can't add a passphrase"))
    }

    func testNoPointerWithoutThePrepareButtonsOrForARefusal() {
        XCTAssertEqual(
            "Could not build the archive.",
            syncBuildFailureMessage(URLError(.timedOut), "archive", canPrepare: false, passphraseSet: false)
        )
        XCTAssertEqual(
            "Could not build the archive.",
            syncBuildFailureMessage(URLError(.timedOut), "archive", canPrepare: false, passphraseSet: true)
        )
        XCTAssertEqual(
            "Could not build the backup.",
            syncBuildFailureMessage(Self.json(403), "backup", canPrepare: true, passphraseSet: false)
        )
    }

    func testABackupOverTheLimitSaysSo() {
        let refusal = ApiError.http(status: 413, body: #"{"detail":{"code":"backup_too_large","message":"Too much."}}"#,
                                    contentType: "application/json")
        XCTAssertEqual(
            "This family has more data than one backup can hold. Ask your operator for help.",
            syncBuildFailureMessage(refusal, "backup", canPrepare: true, passphraseSet: false)
        )
    }

    /// The background route draws on the same hourly budget, so pointing there would not help.
    func testTheRateLimitMessagePassesThrough() {
        let limited = RepositoryError("You can export up to 6 times per hour — try again shortly.")
        XCTAssertEqual(limited.message, syncBuildFailureMessage(limited, "archive", canPrepare: true, passphraseSet: false))
    }

    // MARK: - The journal's save gate (twin of Android journalSaveEnabled)

    /// The save replaces the whole day, and a queued one replays it later: it is offered only over a
    /// day that was read.
    func testTheJournalSavesOnlyOverADayItHasRead() {
        let read = LoadState<[JournalEntryOut]>.loaded([])
        XCTAssertTrue(journalSaveEnabled(read, text: "A good day", hasOtherContent: false))
        XCTAssertTrue(journalSaveEnabled(read, text: "  ", hasOtherContent: true), "a mood-only day is savable")
        XCTAssertFalse(journalSaveEnabled(read, text: " \n", hasOtherContent: false))
        XCTAssertFalse(journalSaveEnabled(.failed("Couldn't reach DossierMD."), text: "A good day", hasOtherContent: true))
        XCTAssertFalse(journalSaveEnabled(.loading, text: "A good day", hasOtherContent: true))
    }

    // MARK: - Tripwire

    /// These screens log a quick-log kind only through the repository's wrapper, and never swallow its
    /// answer. `try? await repo.api.<create>` lost an entry made offline (no capture) and closed the
    /// sheet as if it had saved one DossierMD refused.
    func testTheQuickLogScreensGoThroughTheCapturingWrappers() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let files = [
            "AccountDialogs.swift", "CycleScreen.swift", "NewbornScreen.swift", "../UI/HubPanels.swift",
            "PregnancyScreen.swift", "NutritionScreen.swift", "LogMeasurementScreen.swift", "JournalScreen.swift",
            "MeasurementsScreen.swift", "PersonSections.swift", "AssessmentsScreen.swift", "Onboarding.swift",
            "EpisodesScreen.swift",
        ]
        let rawCreates = [
            "api.logIntimacy(", "api.createNewbornLog(", "api.createStandTest(", "api.createEpisode(",
            "api.createCheckin(", "api.logMealPreset(", "api.logFood(", "api.logCycle(", "api.createPregnancyLog(",
            "api.upsertJournalEntry(", "api.createMeasurement(", "repo.logCycle(", "repo.createPregnancyLog(",
        ]
        for name in files {
            let source = try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
            for raw in rawCreates {
                XCTAssertFalse(source.contains(raw), "\(name) calls \(raw) — log it through the repository's quick-log wrapper")
            }
            XCTAssertFalse(source.contains("try? await repo.log"), "\(name) swallows a quick log's answer")
            // MeasurementsScreen reaches the wrapper through its view model.
            XCTAssertFalse(source.contains("try? await vm.repo.log"), "\(name) swallows a quick log's answer")
        }
    }

    /// The keyed form creates keep their sheet open with the
    /// reason on a failure and retry under the same key. `try?` threw that away: the sheet closed as
    /// if the create had landed, and a lost answer left no way to retry it. Scoped to the sites the
    /// repair fixed — other screens still swallow writes outside it (tracked as an issue), so a scan
    /// of every screen would be red by construction.
    func testNoFormCreateSwallowsItsFailure() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let events = ["try? await repo.api.createEvent", "try? await repo.api.resolveEvent"]
        let labPanels = [
            "try? await repo.api.createLabPanel", "(try? await repo.api.createLabPanel",
            "try? await repo.api.updateLabPanel",
        ]
        let people = [
            "try? await repo.api.inviteMember", "try? await repo.api.createRelationship",
            "try? await repo.api.createMember", "(try? await repo.api.createRecord",
            "try? await repo.api.createRecord",
        ]
        var banned: [String: [String]] = [
            "TreatmentScreen.swift": ["try? await repo.api.createTreatmentCycle"],
            "ImmunizationsScreen.swift": ["try? await repo.createImmunization("],
            "SupplementsScreen.swift": ["api.createEpisode("],
            "EpisodesScreen.swift": ["api.createEpisode("],
            "IntakeWizard.swift": ["try? await repo.submitIntake"],
            "VoiceAssistant.swift": ["try? await repo.api.voiceIntentApply"],
        ]
        for name in [
            "CalendarScreen.swift", "ExerciseScreen.swift", "SleepScreen.swift", "CycleScreen.swift",
            "ScreeningScreen.swift", "../UI/HubPanels.swift", "AssessmentsScreen.swift", "InsuranceScreen.swift",
        ] { banned[name] = events }
        for name in ["LabsScreen.swift", "ParseDocumentScreen.swift", "PersonSections.swift"] { banned[name] = labPanels }
        for name in ["UsersScreen.swift", "PersonScreen.swift", "HubsScreen.swift", "Onboarding.swift"] { banned[name] = people }

        var offenders: [String] = []
        for (name, needles) in banned.sorted(by: { $0.key < $1.key }) {
            let source = try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
            for needle in needles where source.contains(needle) {
                offenders.append("\(name): \(needle)")
            }
        }
        XCTAssertEqual([], offenders, "these creates swallow their failure — keep the sheet open with the reason and retry under its key")
    }

    /// Deletes, one-tap changes and pins go through `ActionWrites`, edit sheets through `sendEdit`: a
    /// `try?` hides the failure, and the sheet closes or the row comes back with no word about why.
    func testNoScreenSwallowsAFailedChange() throws {
        // Background clean-up of a photo nobody kept.
        let allowed = ["FoodEstimateDialog.swift": 1]
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let swallowed = try NSRegularExpression(
            pattern: #"try\?\s+await\s+[\w.]*\brepo\.(api\.)?(delete|remove|update|set|mark)[A-Z]\w*\("#)
        for case let file as URL in try XCTUnwrap(FileManager.default.enumerator(at: screens, includingPropertiesForKeys: nil))
        where file.pathExtension == "swift" {
            let source = try String(contentsOf: file, encoding: .utf8)
            let found = swallowed.numberOfMatches(in: source, range: NSRange(source.startIndex..., in: source))
            XCTAssertEqual(allowed[file.lastPathComponent] ?? 0, found, file.lastPathComponent)
            XCTAssertNil(source.range(of: #"private struct \w*DialogSheet"#, options: .regularExpression),
                         "\(file.lastPathComponent): form sheets share UI/DialogSheet.swift")
            XCTAssertNil(source.range(of: #"\brepo\.(api\.)?(delete|remove|submit)[A-Z]\w*\([^{}]*\}\s*catch\s*\{\s*(return)?\s*\}"#,
                                      options: .regularExpression), "\(file.lastPathComponent): a caught failure is said")
        }
    }

    /// The tests above pin the helpers; this pins that the screens still call them, with the argument
    /// that makes each fix work. Dropping any of these compiles (at most an unused-result warning)
    /// and brings its bug back: a password change's pair dropped signs the user out and wipes the
    /// vault at the next 401; a keyless or ungated resolve logs a second dose; a
    /// replaced reissue notice hides a dead recovery phrase; the archive pointer ignores the
    /// passphrase or disappears; the journal replaces a day it never read.
    func testTheScreensStillCallTheirOutcomeHelpers() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let calls: [String: [String]] = [
            "AccountDialogs.swift": [
                "try await repo.changeOpaquePassword(",
                "self.error = changePasswordFailureMessage(error)",
            ],
            "CalendarScreen.swift": [
                // Per event, so closing and reopening the sheet can't mint a second key.
                "var write = actionWrites[target] ?? CreateSubmit()",
                "write.begin(snapshot: proposal)",
                "dispatchAction(try formWriteSnapshot(EventResolve(status: status, scheduled_for: e.scheduled_for), owner: owner, submit: write))",
                "idempotencyKey: snapshot.key",
                "actionWrites[target]?.end(outcome: result.outcome, error: result.error)",
            ],
            "EventDetailDialog.swift": [
                ".interactiveDismissDisabled(busy || unresolved)",
                "private var unresolved: Bool { write?.unconfirmed == true }",
            ],
            "SecurityScreen.swift": [
                "self.error = reissueFailureMessage(error)",
                "unconfirmed = reissueUnconfirmed(unconfirmed, familyId: familyId, failure: nil)",
                "unconfirmed = reissueUnconfirmed(unconfirmed, familyId: familyId, failure: error)",
                "if unconfirmed.contains(familyId)",
                "if reissueUnconfirmedUnits.contains(session.activeFamilyId)",
            ],
            "DataExportScreen.swift": [
                "syncBuildFailureMessage(error, \"archive\", canPrepare: editable, passphraseSet: passphrase != nil)",
                "try await repo.api.downloadArchive(family,stepUpToken:token,memberIds:members)",
                "syncBuildFailureMessage(error, \"backup\", canPrepare: editable, passphraseSet: false)",
            ],
            "JournalScreen.swift": [
                "!locked && !dayLocked && dayKnown && !sending && !landing && !moved && journalSaveEnabled(",
                "try snapshot.decoded(JournalEntryUpsert.self), idempotencyKey: snapshot.key",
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
