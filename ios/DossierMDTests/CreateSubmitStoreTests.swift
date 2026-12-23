import XCTest
@testable import DossierMD

/// Switching person KEEPS an unresolved create attempt — hidden while
/// another person is shown, restored with the SAME key on return — and only the session boundary
/// (sign-out, lock, account or family switch) erases it. Canonical in-flight rule (all three
/// clients): a send still on the wire when its attempt is hidden becomes UNKNOWN and its late
/// answer is ignored; only its Retry's answer settles it.
/// TWIN: Android CreateFormMemoryTest aPersonSwitchHidesAndReturnRestoresTheSameAttempt /
/// aHiddenSendsLateAnswerNeverSettlesTheRetry; web useFormWrite.test.tsx "a person switch hides an
/// unresolved attempt…" / "a hidden send's late answer cannot settle the restored attempt's Retry".
@MainActor
final class CreateSubmitStoreTests: XCTestCase {
    private func owner(_ subject: String, family: String = "family-1", epoch: Int? = 1,
                       user: String = "user-1", endpoint: String = "sleep-entries") -> WriteOwner {
        WriteOwner(epoch: epoch, userId: user, familyId: family, subjectId: subject, endpoint: endpoint)
    }
    private func snapshot(_ owner: WriteOwner) -> WriteSnapshot {
        WriteSnapshot(owner: owner, bodyJson: #"{"member_id":"\#(owner.subjectId)","night_of":"2026-10-16"}"#,
            key: "fixture-key-\(owner.subjectId)", capturedAtEpochMs: RetryClock.system.wallMs())
    }
    private let lost = FormWriteResult(outcome: nil, error: URLError(.networkConnectionLost))
    private let synced = FormWriteResult(outcome: .SYNCED, error: nil)

    /// Begins a send in [store] for [owner] and returns its frozen snapshot and attempt.
    private func begin(_ store: CreateSubmitStore, _ owner: WriteOwner, row: String = "") throws -> (WriteSnapshot, Int) {
        var write = store[owner, row: row]
        let frozen = try XCTUnwrap(write.begin(snapshot: snapshot(owner)))
        store[owner, row: row] = write
        return (frozen, write.attempt)
    }

    func testAPersonSwitchHidesAndReturnRestoresTheSameAttempt() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        let (frozen, attempt) = try begin(store, owner("a"))
        XCTAssertTrue(store.settle(frozen, attempt: attempt, lost))
        XCTAssertEqual(store[owner("a")].phase, .UNKNOWN)
        store.hideSubject(owner("a"))
        XCTAssertNil(store.peek(owner("b")), "another person never sees the attempt")
        XCTAssertFalse(store[owner("b")].editsLocked)
        let restored = try XCTUnwrap(store.peek(owner("a")), "hidden, not erased")
        XCTAssertEqual(restored.snapshot, frozen)
        XCTAssertEqual(restored.snapshot?.key, "fixture-key-a")
        XCTAssertEqual(restored.phase, .UNKNOWN)
        XCTAssertEqual(restored.error, KEYED_WRITE_UNKNOWN)
        XCTAssertTrue(restored.canRetry)
        XCTAssertTrue(restored.editsLocked)
        // Retry resends exactly the retained attempt.
        var retry = restored
        XCTAssertEqual(retry.begin(snapshot: try XCTUnwrap(restored.snapshot)), frozen)
    }

    func testASendInFlightAtTheSwitchBecomesUnknownAndItsLateAnswerIsIgnored() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        let (frozen, attempt) = try begin(store, owner("a"))
        XCTAssertTrue(store[owner("a")].saving)
        store.hideSubject(owner("a"))
        let hidden = try XCTUnwrap(store.peek(owner("a")))
        XCTAssertFalse(hidden.saving)
        XCTAssertEqual(hidden.phase, .UNKNOWN)
        XCTAssertEqual(hidden.error, KEYED_WRITE_UNKNOWN)
        XCTAssertTrue(hidden.canRetry)
        // The hidden send's late answer cannot settle the restored attempt: only its Retry does.
        XCTAssertFalse(store.settle(frozen, attempt: attempt, synced))
        XCTAssertEqual(store.peek(owner("a"))?.snapshot, frozen)
        XCTAssertEqual(store.peek(owner("a"))?.phase, .UNKNOWN)
    }

    /// Item 9: a per-begin generation, so the hidden send's late answer cannot settle the Retry
    /// that is now on the wire, while the Retry's own answer does.
    func testAHiddenSendsLateAnswerNeverSettlesTheRetry() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        let (frozen, first) = try begin(store, owner("a"))
        store.hideSubject(owner("a"))
        var retry = store[owner("a")]
        XCTAssertEqual(retry.begin(snapshot: frozen), frozen)
        store[owner("a")] = retry
        let second = retry.attempt
        XCTAssertNotEqual(first, second)
        XCTAssertFalse(store.settle(frozen, attempt: first, synced), "the hidden send's answer")
        XCTAssertTrue(store[owner("a")].saving, "the Retry is still the live send")
        XCTAssertTrue(store.settle(frozen, attempt: second, synced))
        XCTAssertNil(store[owner("a")].snapshot)
        XCTAssertEqual(store[owner("a")].phase, .CONFIRMED)
    }

    func testCreateSubmitSettleAnswersOnlyItsLiveSend() throws {
        var submit = CreateSubmit()
        let frozen = try XCTUnwrap(submit.begin(snapshot: snapshot(owner("a"))))
        let attempt = submit.attempt
        XCTAssertFalse(submit.settle(frozen: frozen, attempt: attempt + 1, result: synced))
        XCTAssertTrue(submit.saving)
        submit.parkForPersonSwitch()
        XCTAssertFalse(submit.settle(frozen: frozen, attempt: attempt, result: synced))
        XCTAssertEqual(submit.phase, .UNKNOWN)
    }

    /// Another generation or family never READS an attempt, and only an
    /// explicit user/family change ([adoptSession]) or the session boundary erases it.
    func testAnotherGenerationOrFamilyNeverSeesTheAttemptAndOnlyAdoptionErasesIt() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        store.adoptSession(userId: "user-1", familyId: "family-1")
        let (frozen, attempt) = try begin(store, owner("a"))
        store.settle(frozen, attempt: attempt, lost)
        for other in [owner("a", family: "family-2"), owner("a", epoch: 2)] {
            XCTAssertNil(store.peek(other), "another generation or family never sees the attempt")
            store[other] = CreateSubmit()
        }
        XCTAssertEqual(store.peek(owner("a"))?.snapshot, frozen, "a write in another scope erases nothing")
        store.adoptSession(userId: "user-1", familyId: "family-1")
        XCTAssertNotNil(store.peek(owner("a")), "the same user and family keep it")
        store.adoptSession(userId: "user-1", familyId: "family-2")
        XCTAssertNil(store.peek(owner("a")), "a family switch erases every attempt")
        let (again, next) = try begin(store, owner("a"))
        store.settle(again, attempt: next, lost)
        store.adoptSession(userId: "user-2", familyId: "family-2")
        XCTAssertNil(store.peek(owner("a")), "another signed-in user erases every attempt")
    }

    /// Hosts build the owner's userId from different sources — the
    /// vault scope (absent, or appearing mid-session) or the session's user. The userId never selects
    /// or erases an entry, so a lost attempt survives and its Retry keeps the key (no duplicate).
    func testMixedUserIdOwnersShareTheAttemptAndNeverEraseIt() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        let noVault = owner("a", user: ""), withVault = owner("a", user: "user-1")
        let (frozen, attempt) = try begin(store, noVault)
        XCTAssertTrue(store.settle(frozen, attempt: attempt, lost))
        // Another host (session user id) writes for another person: nothing is erased.
        store[owner("b", user: "user-1")] = CreateSubmit()
        XCTAssertEqual(store.peek(noVault)?.snapshot, frozen)
        // The vault scope appears mid-session: the same person's owner now carries the user id, and
        // still finds the lost attempt with its key (Retry, not a new create).
        let held = try XCTUnwrap(store.peek(withVault))
        XCTAssertEqual(held.snapshot?.key, frozen.key)
        XCTAssertEqual(held.phase, .UNKNOWN)
        XCTAssertTrue(held.canRetry)
        // Hiding by either form of the owner parks the same entry.
        store.hideSubject(withVault)
        XCTAssertEqual(store.peek(noVault)?.snapshot, frozen)
    }

    func testTheSessionBoundaryNotificationErasesHiddenAttempts() throws {
        let store = CreateSubmitStore()
        let (frozen, attempt) = try begin(store, owner("a"))
        store.settle(frozen, attempt: attempt, lost)
        store.hideSubject(owner("a"))
        NotificationCenter.default.post(name: TokenStore.sessionBoundaryChanged, object: nil)
        let drained = expectation(description: "main queue drained")
        DispatchQueue.main.async { drained.fulfill() }
        wait(for: [drained], timeout: 2)
        XCTAssertNil(store.peek(owner("a")))
    }

    /// A session boundary is posted while the token store's lock is held. An observer that made the
    /// poster wait for the main thread froze the app whenever the main thread wanted that lock.
    func testABoundaryPostedOffTheMainThreadNeverWaitsForIt() throws {
        let store = CreateSubmitStore(), memory = MeasurementEntryMemory.shared
        let (frozen, attempt) = try begin(store, owner("a"))
        store.settle(frozen, attempt: attempt, lost)
        memory.dayRows["row"] = [DayRowDraft(id: "r1", time: "08:00", value: "71")]
        let posted = DispatchSemaphore(value: 0)
        DispatchQueue.global().async {
            NotificationCenter.default.post(name: TokenStore.sessionBoundaryChanged, object: nil)
            posted.signal()
        }
        XCTAssertEqual(posted.wait(timeout: .now() + 5), .success, "the boundary waited for the main thread")
        let drained = expectation(description: "main queue drained")
        DispatchQueue.main.async { drained.fulfill() }
        wait(for: [drained], timeout: 2)
        XCTAssertNil(store.peek(owner("a")))
        XCTAssertTrue(memory.dayRows.isEmpty)
    }

    /// A catalogue parent's key is reused only for a byte-identical,
    /// unrefused body; an edited body (after a correction or a Park → Start new) mints a new key, so
    /// the server never replays the old item over the user's edit.
    /// TWIN: web lib/catalogParent.test.ts / Android CatalogParentKeyTest — same vectors.
    func testCatalogParentKeyIsReusedOnlyForAnIdenticalBody() {
        let body = SupplementCatalogCreate(kind: "medication", name: "Fictional medicine", default_dose: 10, default_unit: "mg")
        var n = 0
        let mint: () -> String = { n += 1; return "minted-\(n)" }
        XCTAssertEqual(nextCatalogParentKey(priorKey: nil, priorBody: nil as SupplementCatalogCreate?, priorRefused: false, body: body, mint: mint), "minted-1")
        XCTAssertEqual(nextCatalogParentKey(priorKey: "parent-1", priorBody: body, priorRefused: false, body: body, mint: mint), "parent-1")
        var edited = body; edited.name = "Edited medicine"
        XCTAssertNotEqual(nextCatalogParentKey(priorKey: "parent-1", priorBody: body, priorRefused: false, body: edited, mint: mint), "parent-1")
        var dose = body; dose.default_dose = 8
        XCTAssertNotEqual(nextCatalogParentKey(priorKey: "parent-1", priorBody: body, priorRefused: false, body: dose, mint: mint), "parent-1")
        XCTAssertNotEqual(nextCatalogParentKey(priorKey: "parent-1", priorBody: body, priorRefused: true, body: body, mint: mint), "parent-1",
                          "a definitive refusal mints a new key even for the same body")
        XCTAssertEqual(nextCatalogParentKey(priorKey: "parent-1", priorBody: body, priorRefused: false, priorConfirmed: true,
                                            priorEntryKey: "entry-1", body: edited, entryKey: "entry-1", mint: mint), "parent-1",
                       "a confirmed parent stays for the SAME entry attempt, even for an edited body (no second row)")
        XCTAssertNotEqual(nextCatalogParentKey(priorKey: "parent-1", priorBody: body, priorRefused: false, priorConfirmed: true,
                                               priorEntryKey: "entry-1", body: body, entryKey: "entry-2", mint: mint), "parent-1",
                          "a confirmed parent gets a new key for a new entry")
        XCTAssertNotEqual(nextCatalogParentKey(priorKey: "parent-1", priorBody: body, priorRefused: false, priorConfirmed: true,
                                               priorEntryKey: "entry-1", body: body, entryKey: nil, mint: mint), "parent-1")
        XCTAssertNotEqual(nextCatalogParentKey(priorKey: "parent-1", priorBody: body, priorRefused: true, priorConfirmed: true,
                                               priorEntryKey: "entry-1", body: body, entryKey: "entry-1", mint: mint), "parent-1",
                          "a refusal wins over a confirmation")
    }

    /// A key-only send (an edit or delete) hidden by a person switch is
    /// ignored — no stale error, and the host runs no after-answer side effect.
    func testAKeyOnlySendHiddenByASwitchIsIgnored() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        var write = store[owner("a"), row: "panel-1"]
        XCTAssertNotNil(write.begin())
        store[owner("a"), row: "panel-1"] = write
        let attempt = write.attempt
        store.hideSubject(owner("a"))
        XCTAssertFalse(store.settle(owner("a"), row: "panel-1", attempt: attempt, error: "Could not save results. Try again."))
        XCTAssertNil(store.peek(owner("a"), row: "panel-1"), "no stale error-only entry is written")
        // A live key-only send is still answered.
        var live = store[owner("a"), row: "panel-1"]
        XCTAssertNotNil(live.begin())
        store[owner("a"), row: "panel-1"] = live
        XCTAssertTrue(store.settle(owner("a"), row: "panel-1", attempt: live.attempt, error: nil))
        XCTAssertEqual(store.peek(owner("a"), row: "panel-1")?.saving, false)
    }

    func testAFormWithNoAttemptIsDroppedWhenHidden() {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        store[owner("a")] = CreateSubmit()
        store.hide(owner("a"))
        XCTAssertNil(store.peek(owner("a")))
        XCTAssertTrue(store.rows(owner("a")).isEmpty)
    }

    /// Each saved meal owns its attempt (its endpoint names the preset, its row the
    /// viewed day), as NutritionScreen binds it. A lost Oats log never swallows Soup — Soup sends
    /// under its own key — and showing Oats again restores Oats' attempt with its key for Retry.
    /// TWIN: web AddFoodDialog.test.tsx eachSavedMealOwnsItsAttemptAndAnotherMealIsNeverSwallowed /
    /// Android NutritionInlineRetryTest eachSavedMealOwnsItsAttemptSoARefusalNeverSwallowsAnotherMealsTap.
    func testEachSavedMealOwnsItsAttempt() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        let oats = owner("a", endpoint: "meal-presets/oats/log"), soup = owner("a", endpoint: "meal-presets/soup/log")
        let day = "2026-10-16"
        let log = MealPresetLog(member_id: "a", logged_on: day, meal: nil)
        var oatsWrite = store[oats, row: day]
        let oatsFrozen = try XCTUnwrap(oatsWrite.begin(snapshot: try formWriteSnapshot(log, owner: oats, submit: oatsWrite)))
        store[oats, row: day] = oatsWrite
        XCTAssertTrue(store.settle(oatsFrozen, row: day, attempt: oatsWrite.attempt, lost))
        XCTAssertTrue(store[oats, row: day].editsLocked, "Oats is locked on its unknown outcome")
        // Another meal is another intent: a fresh attempt with its own key, never Oats' snapshot.
        var soupWrite = store[soup, row: day]
        XCTAssertNil(soupWrite.snapshot)
        let soupFrozen = try XCTUnwrap(soupWrite.begin(snapshot: try formWriteSnapshot(log, owner: soup, submit: soupWrite)))
        store[soup, row: day] = soupWrite
        XCTAssertNotEqual(soupFrozen.key, oatsFrozen.key)
        XCTAssertTrue(store.settle(soupFrozen, row: day, attempt: soupWrite.attempt, synced))
        // Oats is still there, unchanged, and its Retry reuses its key and bytes.
        var retry = try XCTUnwrap(store.peek(oats, row: day))
        XCTAssertEqual(retry.snapshot, oatsFrozen)
        XCTAssertEqual(retry.begin(snapshot: oatsFrozen)?.key, oatsFrozen.key)
    }

    /// One regimen's earlier dose, one saved meal: a host hides every endpoint of the person left
    /// behind, while hiding one endpoint (its form leaving the screen) never touches another.
    func testHideTouchesItsEndpointAndASubjectSwitchTouchesEveryEndpoint() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        let oats = owner("a", endpoint: "meal-presets/oats/log"), soup = owner("a", endpoint: "meal-presets/soup/log")
        _ = try begin(store, oats, row: "2026-10-16")
        _ = try begin(store, soup, row: "2026-10-16")
        store.hide(oats)
        XCTAssertEqual(store.peek(oats, row: "2026-10-16")?.phase, .UNKNOWN)
        XCTAssertTrue(store.peek(soup, row: "2026-10-16")?.saving == true, "another meal is its own attempt")
        store.hideSubject(soup)
        XCTAssertEqual(store.peek(soup, row: "2026-10-16")?.phase, .UNKNOWN)
        XCTAssertNotEqual(store.peek(oats, row: "2026-10-16")?.snapshot?.key, nil)
        XCTAssertEqual(Set(store.rows(oats).keys), ["2026-10-16"])
    }
}
