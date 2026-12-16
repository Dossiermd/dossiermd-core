import CryptoKit
import XCTest
@testable import DossierMD

/// A form-write owner's userId has ONE source — the
/// signed-in session's user (`DossierMDRepository.sessionUserId`) — never the vault scope, which is
/// absent at first and appears mid-session. Before this, an owner built with no vault scope carried
/// userId "" and, once the scope appeared, its Retry was refused (formWriteCurrent and the
/// repository's capture guard), a live send was hidden as UNKNOWN by an owner "change", and a new
/// Save re-keyed the create.
@MainActor final class FormWriteOwnerIdentityTests: XCTestCase {
    private var directory: URL!
    private var tokens: TokenStore!
    private var vault: OfflineVault!
    private var repo: DossierMDRepository!

    override func setUp() async throws {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        // No active scope yet: the vault scope appears later in each test.
        vault = OfflineVault(baseDir: directory) { key }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        repo.sessionUserId = "user-1"
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    override func tearDown() async throws {
        tokens?.clear()
        RepoStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        if let directory { try? FileManager.default.removeItem(at: directory) }
    }

    private func episodePosts() -> [String] {
        RepoStubURLProtocol.requests(pathSuffix: "/episodes", method: "POST").map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") ?? "" }
    }

    private func send(_ frozen: WriteSnapshot) async -> FormWriteResult {
        let repo = self.repo!
        return await runFormWrite(snapshot: frozen) { snapshot in
            try await repo.logEpisode(snapshot.owner.familyId, try snapshot.decoded(EpisodeCreate.self), idempotencyKey: snapshot.key)
        }
    }

    /// Empty vault scope → lost answer (UNKNOWN) → the vault scope appears → Retry really SENDS,
    /// with the same key.
    func testARetryAfterTheVaultScopeAppearsSendsWithTheSameKey() async throws {
        var lose = true
        RepoStubURLProtocol.respond { request in
            guard request.httpMethod == "POST", request.url?.path.hasSuffix("/episodes") == true else {
                return .init(status: 200, contentType: "application/json", body: "[]")
            }
            if lose { lose = false; return .init(status: 200, contentType: "application/json", body: "", error: URLError(.networkConnectionLost)) }
            return .init(status: 201, contentType: "application/json", body: #"{"id":"episode-1","idempotent_replay":true}"#)
        }
        // A host that passes no userId: the owner still carries the signed-in user, not "".
        let owner = formWriteOwner(repo, "family-1", "m", "episodes")
        XCTAssertEqual(owner.userId, "user-1")
        var submit = CreateSubmit()
        let body = EpisodeCreate(member_id: "m", started_at: "2026-10-16T08:00:00Z", kind: "migraine")
        let frozen = try XCTUnwrap(submit.begin(snapshot: try formWriteSnapshot(body, owner: owner, submit: submit)))
        let lost = await send(frozen)
        submit.end(outcome: lost.outcome, error: lost.error)
        XCTAssertEqual(submit.phase, .UNKNOWN)
        XCTAssertEqual(episodePosts().count, 1)

        vault.setActiveScope("user-1", "family-1")
        XCTAssertTrue(formWriteCurrent(frozen, repo: repo), "the scope appearing does not retire the attempt")
        let retried = try XCTUnwrap(submit.begin(snapshot: try XCTUnwrap(submit.snapshot)))
        XCTAssertEqual(retried.key, frozen.key)
        let result = await send(retried)
        XCTAssertNil(result.error, "the repository guard accepts the same signed-in user")
        // The Retry is a real send (directly or through the capture's sender), under the same key.
        for _ in 0..<250 where episodePosts().count < 2 { try await Task.sleep(nanoseconds: 20_000_000) }
        let keys = episodePosts()
        XCTAssertEqual(keys.count, 2)
        XCTAssertEqual(keys.first, keys.last, "Retry resends the same key")
    }

    /// A stable owner: the same host builds an identical owner before and after the vault scope
    /// appears, so `.retainsCreateSubmit(owner:)` sees no owner change (no hide of the live send) and
    /// `CreateSubmit.begin(snapshot:)` keeps the attempt and its key.
    func testTheOwnerIsStableWhenTheVaultScopeAppearsSoALiveSendIsNeverHidden() throws {
        let before = formWriteOwner(repo, "family-1", "m", "episodes")
        let store = CreateSubmitStore(observeSessionBoundary: false)
        var submit = store[before]
        let body = EpisodeCreate(member_id: "m", started_at: "2026-10-16T08:00:00Z", kind: "migraine")
        let frozen = try XCTUnwrap(submit.begin(snapshot: try formWriteSnapshot(body, owner: before, submit: submit)))
        store[before] = submit
        vault.setActiveScope("user-1", "family-1")
        let after = formWriteOwner(repo, "family-1", "m", "episodes")
        XCTAssertEqual(before, after, "no owner change, so the modifier never hides the live send")
        XCTAssertEqual(store.peek(after)?.saving, true, "the live send is still live")
        // A host that does pass the session's user builds the very same owner.
        XCTAssertEqual(formWriteOwner(repo, "family-1", "m", "episodes", userId: "user-1"), before)
        // A correction of a correctable attempt under the post-scope owner keeps the key.
        var held = try XCTUnwrap(store.peek(after))
        held.end(outcome: nil, error: ApiError.http(status: 422, body: #"{"detail":"Fixture refusal"}"#, contentType: "application/json"))
        let corrected = held.begin(snapshot: try formWriteSnapshot(body, owner: after, submit: held))
        XCTAssertEqual(corrected?.key, frozen.key, "the same owner never re-keys the create")
    }
}
